"""
Browser automation for Relentless Image Persistence Automation.

Two backends are supported:
- CDPBrowserAutomation: talks to Chromium-based browsers over the Chrome
  DevTools Protocol (HTTP + WebSocket). Lightweight, reuses a running
  browser when a debug port is available.
- WebDriverBrowserAutomation: Playwright (preferred) or Selenium fallback.

Design notes:
- All HTTP calls have timeouts so a wedged browser cannot hang the engine.
- HTML pages are written into a per-session temp directory that is removed
  on cleanup(); files are never deleted while a page may still be loading.
- A browser process we launched ourselves is terminated on cleanup(); a
  pre-existing browser the user had open is never touched.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from ..core.types import BrowserAutomation, ImageInfo
from ..platform_adapter import get_current_platform
from ..utils.logging import get_logger

logger = get_logger(__name__)

# Chromium browsers may daemonize: the direct child can exit right after
# spawning the real browser tree (which then reparents to init). Killing the
# tracked PID alone leaks the whole tree, so browsers are launched in their
# own process group and the group is signalled on cleanup. Orphaned children
# keep the group id even after reparenting, so killpg reaches them all.
_POSIX = sys.platform != 'win32'

# Browsers that speak the Chromium DevTools Protocol.
CHROMIUM_BROWSERS = {'chrome', 'chromium', 'edge', 'brave', 'vivaldi', 'opera', 'whale'}

# HTTP timeout for CDP REST endpoints (seconds).
CDP_HTTP_TIMEOUT = 5.0
# WebSocket operations timeout (seconds).
CDP_WS_TIMEOUT = 10.0


@dataclass
class BrowserTab:
    """Represents a browser tab."""
    id: str
    url: str
    title: str
    active: bool = False


@dataclass
class BrowserSession:
    """Represents a browser session."""
    browser: str
    profile: str
    tabs: list[BrowserTab] = field(default_factory=list)
    process_id: int | None = None


class BrowserDetector:
    """Detect available browsers on the system."""

    BROWSERS: ClassVar[dict[str, dict[str, list[str]]]] = {
        'chrome': {
            'linux': ['google-chrome', 'chromium', 'chromium-browser'],
            'darwin': ['/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'],
            'win32': ['chrome.exe'],
        },
        'firefox': {
            'linux': ['firefox', 'firefox-developer-edition'],
            'darwin': ['/Applications/Firefox.app/Contents/MacOS/firefox'],
            'win32': ['firefox.exe'],
        },
        'edge': {
            'linux': ['microsoft-edge', 'edge'],
            'darwin': ['/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge'],
            'win32': ['msedge.exe'],
        },
        'safari': {
            'darwin': ['/Applications/Safari.app/Contents/MacOS/Safari'],
            # Note: Safari does not support CDP. It will fall back to WebDriver
            # (Playwright/Selenium) which has limited/experimental Safari support.
        },
        'brave': {
            'linux': ['brave-browser', 'brave'],
            'darwin': ['/Applications/Brave Browser.app/Contents/MacOS/Brave Browser'],
            'win32': ['brave.exe'],
        },
        'vivaldi': {
            'linux': ['vivaldi', 'vivaldi-stable'],
            'darwin': ['/Applications/Vivaldi.app/Contents/MacOS/Vivaldi'],
            'win32': ['vivaldi.exe'],
        },
    }

    @classmethod
    def detect_browsers(cls) -> dict[str, list[str]]:
        """Detect available browsers."""
        current_platform = get_current_platform().value
        detected = {}

        for browser, paths in cls.BROWSERS.items():
            platform_paths = paths.get(current_platform, [])
            found = []
            for path in platform_paths:
                if shutil.which(path) or Path(path).exists():
                    found.append(path)
            if found:
                detected[browser] = found

        return detected

    @classmethod
    def get_default_browser(cls) -> str | None:
        """Get the default browser."""
        detected = cls.detect_browsers()
        # Preference order
        preference = ['chrome', 'firefox', 'edge', 'brave', 'vivaldi', 'safari']
        for browser in preference:
            if browser in detected:
                return browser
        return next(iter(detected.keys())) if detected else None


class CDPBrowserAutomation(BrowserAutomation):
    """Browser automation using Chrome DevTools Protocol."""

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self._browser: str | None = None
        self._debug_port = int(config.get('debug_port', 9222))
        self._ws_url: str | None = None
        self._initialized = False
        self._tabs: list[BrowserTab] = []
        self._session: BrowserSession | None = None
        self._launched_proc: asyncio.subprocess.Process | None = None
        self._launched_pgid: int | None = None
        self._html_dir: Path | None = None
        self._msg_id = 0
        self._active_target_id: str | None = None

    # -- lifecycle ---------------------------------------------------------

    async def initialize(self) -> bool:
        """Initialize browser automation."""
        # Detect browser
        preferred = self.config.get('preferred', 'auto')
        detected = BrowserDetector.detect_browsers()

        if preferred != 'auto' and preferred in detected:
            self._browser = preferred
        else:
            self._browser = BrowserDetector.get_default_browser()

        if not self._browser:
            logger.warning("No supported browser found")
            return False

        # The CDP backend only works with Chromium-based browsers.
        if self._browser not in CHROMIUM_BROWSERS:
            logger.debug(f"{self._browser} does not speak CDP; skipping CDP backend")
            return False

        # Try to connect to existing browser or launch new one
        if self.config.get('reuse_sessions', True):
            await self._connect_existing()

        if not self._ws_url:
            await self._launch_browser()

        if self._ws_url:
            self._initialized = True
            self._html_dir = Path(tempfile.mkdtemp(prefix='relentless-browser-'))
            logger.info(f"Browser automation initialized: {self._browser}")
            return True

        return False

    async def _connect_existing(self) -> None:
        """Try to connect to an existing browser with a debug port."""
        data = await self._http_json('GET', '/json/version')
        if isinstance(data, dict):
            ws_url = data.get('webSocketDebuggerUrl')
            if ws_url:
                self._ws_url = ws_url
                logger.debug(f"Connected to existing browser: {ws_url}")

    async def _launch_browser(self) -> None:
        """Launch a Chromium browser with the remote debugging port."""
        browser_paths = {
            'chrome': ['google-chrome', 'chromium', 'chromium-browser',
                       '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'],
            'chromium': ['chromium', 'chromium-browser'],
            'edge': ['microsoft-edge', 'edge',
                     '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge'],
            'brave': ['brave-browser', 'brave',
                      '/Applications/Brave Browser.app/Contents/MacOS/Brave Browser'],
            'vivaldi': ['vivaldi', 'vivaldi-stable',
                        '/Applications/Vivaldi.app/Contents/MacOS/Vivaldi'],
        }

        # If something already serves the debug port, do NOT launch a
        # duplicate: Chromium would hand off the request to the running
        # instance and our child would exit, leaving us tracking a dead PID
        # while controlling a browser we did not start.
        await self._connect_existing()
        if self._ws_url:
            if self.config.get('reuse_sessions', True):
                logger.debug("Debug port already serving; reusing existing browser")
                return
            logger.warning(
                f"Debug port {self._debug_port} already serving but reuse_sessions "
                "is disabled; not launching a duplicate browser"
            )
            return

        paths = browser_paths.get(self._browser or '', [])
        for path in paths:
            if not (shutil.which(path) or Path(path).exists()):
                continue
            try:
                args = [
                    path,
                    f'--remote-debugging-port={self._debug_port}',
                    '--no-first-run',
                    '--no-default-browser-check',
                    '--disable-extensions',
                ]

                # Headless mode is useful on display-less hosts and for
                # verification; the default (visible window) matches the
                # tool's desktop-persistence purpose.
                if self.config.get('headless', False):
                    args.append('--headless=new')

                # Use a dedicated profile so we never touch the user's browser data.
                profile_dir = Path.home() / f'.config/relentless-browser-{self._browser}'
                profile_dir.mkdir(parents=True, exist_ok=True)
                args.append(f'--user-data-dir={profile_dir}')

                popen_kwargs: dict[str, Any] = {}
                if _POSIX:
                    # Own process group so the whole tree can be signalled
                    # later, even if the direct child exits and the real
                    # browser reparents to init.
                    popen_kwargs['start_new_session'] = True

                proc = await asyncio.create_subprocess_exec(
                    *args,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                    **popen_kwargs,
                )
                self._launched_proc = proc
                self._launched_pgid = proc.pid if _POSIX else None

                # Wait (bounded) for the debug port to come up.
                for _ in range(20):
                    await asyncio.sleep(0.25)
                    await self._connect_existing()
                    if self._ws_url:
                        break

                if self._ws_url:
                    self._session = BrowserSession(
                        browser=self._browser or 'chromium',
                        profile=str(profile_dir),
                        process_id=proc.pid
                    )
                    return

                # This binary did not give us a debug port; do not leave it running.
                await self._terminate_launched()
            except Exception as e:
                logger.debug(f"Failed to launch {path}: {e}")
                await self._terminate_launched()

    async def _terminate_launched(self) -> None:
        """Terminate a browser tree we launched (never a user's browser).

        On POSIX the browser was started in its own process group, so the
        whole group is signalled: this reaches renderer/zygote/crashpad
        children even after the direct child exited and the tree reparented
        to init (Chromium's daemonization behavior).
        """
        proc = self._launched_proc
        pgid = self._launched_pgid
        self._launched_proc = None
        self._launched_pgid = None
        if proc is None:
            return

        if pgid is not None and _POSIX:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(pgid, sig)
                except (ProcessLookupError, PermissionError, OSError):
                    break  # group already gone
                if sig == signal.SIGTERM:
                    # Give the browser a chance to exit cleanly.
                    try:
                        await asyncio.sleep(0.5)
                    except asyncio.CancelledError:
                        raise
                    # Check whether anything in the group still lives.
                    if not self._group_alive(pgid):
                        return
            return

        # Fallback (Windows or missing pgid): signal the direct child only.
        if proc.returncode is not None:
            return
        try:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                proc.kill()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
        except (ProcessLookupError, OSError):
            pass

    @staticmethod
    def _group_alive(pgid: int) -> bool:
        """True if any process still exists in the given process group."""
        try:
            os.killpg(pgid, 0)  # signal 0 = existence check
            return True
        except (ProcessLookupError, PermissionError, OSError):
            return False

    async def cleanup(self) -> None:
        """Cleanup browser resources."""
        self._initialized = False
        self._ws_url = None
        self._tabs.clear()

        # Remove session HTML files we created.
        if self._html_dir:
            try:
                shutil.rmtree(self._html_dir, ignore_errors=True)
            except OSError:
                pass
            self._html_dir = None

        # Only kill a browser we launched ourselves.
        await self._terminate_launched()

    # -- CDP helpers ---------------------------------------------------------

    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    async def _http_json(self, method: str, path: str, **kwargs) -> Any | None:
        """Perform a CDP HTTP REST call with a timeout."""
        try:
            import aiohttp
            timeout = aiohttp.ClientTimeout(total=CDP_HTTP_TIMEOUT)
            async with aiohttp.ClientSession(timeout=timeout) as session, \
                    session.request(method, f'http://localhost:{self._debug_port}{path}', **kwargs) as resp:
                if resp.status == 200:
                    return await resp.json()
                logger.debug(f"CDP HTTP {method} {path} -> {resp.status}")
        except Exception as e:
            logger.debug(f"CDP HTTP {method} {path} failed: {e}")
        return None

    async def _page_targets(self) -> list[dict[str, Any]]:
        """List page targets from /json/list."""
        data = await self._http_json('GET', '/json/list')
        if not isinstance(data, list):
            return []
        return [t for t in data if t.get('type') == 'page' and t.get('webSocketDebuggerUrl')]

    async def _ws_send(self, ws_url: str, messages: list[dict[str, Any]],
                      wait_for_id: int | None = None) -> dict[str, Any] | None:
        """Send CDP messages over a WebSocket and optionally await one response id."""
        try:
            import aiohttp
            timeout = aiohttp.ClientTimeout(total=CDP_WS_TIMEOUT)
            async with aiohttp.ClientSession(timeout=timeout) as session, \
                    session.ws_connect(ws_url) as ws:
                for out_msg in messages:
                    await ws.send_json(out_msg)
                if wait_for_id is None:
                    return {}
                async for in_msg in ws:
                    if in_msg.type == aiohttp.WSMsgType.TEXT:
                        try:
                            data = in_msg.json()
                        except (json.JSONDecodeError, ValueError):
                            continue
                        if data.get('id') == wait_for_id:
                            return data
                    elif in_msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                        break
        except Exception as e:
            logger.debug(f"CDP websocket call failed: {e}")
        return None

    async def _with_active_page(self, func) -> bool:
        """Run ``func(ws_url)`` against the active page target.

        Prefers the target created by the most recent ``new_tab()`` (tracked
        by id); falls back to the last listed page target.
        """
        targets = await self._page_targets()
        if not targets:
            logger.debug("No page targets available")
            return False

        target = None
        if self._active_target_id:
            target = next(
                (t for t in targets if t.get('id') == self._active_target_id), None
            )
            if target is None:
                # The tracked tab was closed; forget it.
                self._active_target_id = None
        if target is None:
            target = targets[-1]

        ws_url = target['webSocketDebuggerUrl']
        try:
            result = func(ws_url)
            if asyncio.iscoroutine(result):
                return await result
            return bool(result)
        except Exception as e:
            logger.debug(f"Page target operation failed: {e}")
            return False

    # -- BrowserAutomation interface -----------------------------------------

    async def new_tab(self, url: str = "about:blank") -> bool:
        """Open a new tab.

        Modern Chromium requires PUT for /json/new; older versions accept
        GET. Both are attempted.
        """
        if not self._ws_url:
            return False

        data = await self._http_json('PUT', f'/json/new?url={url}')
        if data is None:
            data = await self._http_json('GET', f'/json/new?url={url}')
        if isinstance(data, dict) and data.get('id'):
            self._tabs.append(BrowserTab(id=data['id'], url=url, title=''))
            # Track the created tab so page commands target it precisely.
            self._active_target_id = data['id']
            return True
        return False

    async def navigate(self, url: str) -> bool:
        """Navigate the most recent page tab to a URL."""
        if not self._ws_url:
            return False

        async def do_nav(ws_url: str) -> bool:
            msg_id = self._next_id()
            response = await self._ws_send(
                ws_url,
                [{'id': msg_id, 'method': 'Page.navigate', 'params': {'url': url}}],
                wait_for_id=msg_id,
            )
            return response is not None and 'error' not in response

        return await self._with_active_page(do_nav)

    async def inject_image(self, image: ImageInfo, selector: str | None = None) -> bool:
        """Inject an image into the current page."""
        if not self._ws_url:
            return False

        script = self._build_injection_script(image, selector)

        async def do_inject(ws_url: str) -> bool:
            enable_id = self._next_id()
            eval_id = self._next_id()
            response = await self._ws_send(
                ws_url,
                [
                    {'id': enable_id, 'method': 'Runtime.enable'},
                    {'id': eval_id, 'method': 'Runtime.evaluate',
                     'params': {'expression': script, 'awaitPromise': True, 'returnByValue': True}},
                ],
                wait_for_id=eval_id,
            )
            if response is None or 'error' in response:
                return False
            result = response.get('result', {}).get('result', {})
            # The script returns true/false; treat explicit false as failure.
            return result.get('value', True) is not False

        return await self._with_active_page(do_inject)

    def _build_injection_script(self, image: ImageInfo, selector: str | None) -> str:
        """Build JavaScript to inject image (payload passed via JSON string literal)."""
        # json.dumps produces a safely-escaped JS string literal.
        data_url_json = json.dumps(image.data_url or "")
        selector_json = json.dumps(selector or "")

        if selector:
            return f'''
            (() => {{
                const selector = {selector_json};
                const dataUrl = {data_url_json};
                const el = document.querySelector(selector);
                if (el) {{
                    if (el.tagName === 'IMG') {{
                        el.src = dataUrl;
                    }} else {{
                        el.style.backgroundImage = `url("${{dataUrl}}")`;
                    }}
                    return true;
                }}
                return false;
            }})()
            '''
        return f'''
        (() => {{
            const dataUrl = {data_url_json};
            const img = document.createElement('img');
            img.src = dataUrl;
            img.style.maxWidth = '100%';
            img.style.height = 'auto';
            document.body.appendChild(img);
            return true;
        }})()
        '''

    def _html_page(self, image: ImageInfo, title: str = 'Relentless Image') -> str:
        """Build a standalone HTML page displaying the image."""
        # Escape the data URL for safe HTML attribute embedding.
        data_url = (image.data_url or '').replace('"', '&quot;').replace('<', '&lt;')
        return f'''<!DOCTYPE html>
<html>
<head>
    <title>{title}</title>
    <style>
        body {{ margin: 0; padding: 20px; background: #1a1a1a; display: flex; flex-direction: column;
               justify-content: center; align-items: center; min-height: 100vh; font-family: sans-serif; }}
        img {{ max-width: 100%; max-height: 85vh; box-shadow: 0 4px 20px rgba(0,0,0,0.5); border-radius: 8px; }}
        h1 {{ color: #fff; text-align: center; margin-bottom: 20px; }}
        .info {{ color: #888; margin-top: 16px; font-size: 0.9em; }}
    </style>
</head>
<body>
    <h1>Relentless Image Persistence</h1>
    <img src="{data_url}" alt="Persisted Image" />
    <div class="info">{image.path.name} &bull; {image.width}&times;{image.height} &bull; {image.size_bytes:,} bytes</div>
</body>
</html>'''

    async def create_data_url_page(self, image: ImageInfo) -> bool:
        """Create a page displaying the image.

        Writes the HTML into the session temp directory (removed on
        cleanup) and navigates there. The file is never deleted while the
        page may still be loading.
        """
        if not self._ws_url:
            return False
        try:
            html_content = self._html_page(image)
            if self._html_dir is None:
                self._html_dir = Path(tempfile.mkdtemp(prefix='relentless-browser-'))
            file_path = self._html_dir / f"image_{self._next_id()}.html"
            file_path.write_text(html_content, encoding='utf-8')
            return await self.navigate(file_path.as_uri())
        except OSError as e:
            logger.debug(f"Create data URL page failed: {e}")
            return False

    async def get_tabs(self) -> list[dict[str, Any]]:
        """Get list of open tabs."""
        if not self._ws_url:
            return []

        data = await self._http_json('GET', '/json/list')
        if not isinstance(data, list):
            return []
        return [
            {'id': t.get('id'), 'url': t.get('url'), 'title': t.get('title')}
            for t in data if t.get('type') == 'page'
        ]

    async def close_tab(self, tab_id: str) -> bool:
        """Close a specific tab via Target.closeTarget on the browser endpoint."""
        if not self._ws_url:
            return False
        msg_id = self._next_id()
        response = await self._ws_send(
            self._ws_url,
            [{'id': msg_id, 'method': 'Target.closeTarget', 'params': {'targetId': tab_id}}],
            wait_for_id=msg_id,
        )
        closed = response is not None and 'error' not in response
        if closed and self._active_target_id == tab_id:
            self._active_target_id = None
        return closed


class WebDriverBrowserAutomation(BrowserAutomation):
    """Browser automation using WebDriver (Playwright preferred, Selenium fallback)."""

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self._driver: Any = None
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._initialized = False
        self._backend: str | None = None  # 'playwright' or 'selenium'
        self._html_dir: Path | None = None

    async def initialize(self) -> bool:
        """Initialize WebDriver."""
        headless = bool(self.config.get('headless', False))

        # Try Playwright first
        try:
            from playwright.async_api import async_playwright
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(headless=headless)
            self._context = await self._browser.new_context()
            self._page = await self._context.new_page()
            self._initialized = True
            self._backend = 'playwright'
            self._html_dir = Path(tempfile.mkdtemp(prefix='relentless-wd-'))
            logger.info("Playwright browser automation initialized")
            return True
        except ImportError:
            logger.debug("Playwright not installed")
        except Exception as e:
            logger.debug(f"Playwright initialization failed: {e}")
            await self._stop_playwright()

        # Fall back to Selenium (runs in a thread to avoid blocking the loop).
        try:
            def _start_selenium():
                from selenium import webdriver
                from selenium.webdriver.chrome.options import Options
                options = Options()
                if headless:
                    options.add_argument('--headless=new')
                return webdriver.Chrome(options=options)

            self._driver = await asyncio.to_thread(_start_selenium)
            self._initialized = True
            self._backend = 'selenium'
            self._html_dir = Path(tempfile.mkdtemp(prefix='relentless-wd-'))
            logger.info("Selenium browser automation initialized")
            return True
        except ImportError:
            logger.debug("Selenium not installed")
        except Exception as e:
            logger.debug(f"Selenium initialization failed: {e}")

        logger.warning("No WebDriver backend available (install playwright or selenium)")
        return False

    async def _stop_playwright(self) -> None:
        """Stop playwright resources, ignoring errors."""
        for closer in (
            lambda: self._page and self._page.close(),
            lambda: self._context and self._context.close(),
            lambda: self._browser and self._browser.close(),
        ):
            try:
                result = closer()
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                pass
        if self._playwright:
            try:
                await self._playwright.stop()
            except Exception:
                pass
        self._page = self._context = self._browser = self._playwright = None

    async def cleanup(self) -> None:
        """Cleanup WebDriver."""
        if self._backend == 'playwright':
            await self._stop_playwright()
        elif self._backend == 'selenium' and self._driver:
            try:
                await asyncio.to_thread(self._driver.quit)
            except Exception as e:
                logger.debug(f"Selenium quit failed: {e}")
            self._driver = None

        if self._html_dir:
            shutil.rmtree(self._html_dir, ignore_errors=True)
            self._html_dir = None

        self._initialized = False
        self._backend = None

    async def new_tab(self, url: str = "about:blank") -> bool:
        """Open a new tab."""
        if not self._initialized:
            return False

        try:
            if self._backend == 'playwright' and self._context:
                page = await self._context.new_page()
                await page.goto(url)
                return True
            if self._backend == 'selenium' and self._driver:
                await asyncio.to_thread(
                    self._driver.execute_script, f"window.open('{url}', '_blank');"
                )
                return True
        except Exception as e:
            logger.debug(f"New tab failed: {e}")
        return False

    async def navigate(self, url: str) -> bool:
        """Navigate to a URL."""
        if not self._initialized:
            return False

        try:
            if self._backend == 'playwright' and self._page:
                await self._page.goto(url)
                return True
            if self._backend == 'selenium' and self._driver:
                await asyncio.to_thread(self._driver.get, url)
                return True
        except Exception as e:
            logger.debug(f"Navigate failed: {e}")
        return False

    async def inject_image(self, image: ImageInfo, selector: str | None = None) -> bool:
        """Inject an image into the current page."""
        if not self._initialized:
            return False

        data_url_json = json.dumps(image.data_url or "")
        script = f'''
        (() => {{
            const dataUrl = {data_url_json};
            const img = document.createElement('img');
            img.src = dataUrl;
            img.style.maxWidth = '100%';
            img.style.height = 'auto';
            document.body.appendChild(img);
            return true;
        }})()
        '''
        try:
            if self._backend == 'playwright' and self._page:
                await self._page.evaluate(script)
                return True
            if self._backend == 'selenium' and self._driver:
                await asyncio.to_thread(self._driver.execute_script, script)
                return True
        except Exception as e:
            logger.debug(f"Inject image failed: {e}")
        return False

    async def create_data_url_page(self, image: ImageInfo) -> bool:
        """Create a page displaying the image."""
        if not self._initialized:
            return False
        try:
            html_content = f'''<!DOCTYPE html>
<html>
<head>
    <title>Relentless Image</title>
    <style>
        body {{ margin: 0; padding: 20px; background: #1a1a1a; display: flex; justify-content: center;
               align-items: center; min-height: 100vh; }}
        img {{ max-width: 100%; max-height: 90vh; box-shadow: 0 4px 20px rgba(0,0,0,0.5); border-radius: 8px; }}
    </style>
</head>
<body>
    <img src="{(image.data_url or '').replace('"', '&quot;')}" alt="Persisted Image" />
</body>
</html>'''
            if self._html_dir is None:
                self._html_dir = Path(tempfile.mkdtemp(prefix='relentless-wd-'))
            file_path = self._html_dir / f"image_{os.getpid()}_{id(image)}.html"
            file_path.write_text(html_content, encoding='utf-8')
            return await self.navigate(file_path.as_uri())
        except Exception as e:
            logger.debug(f"Create data URL page failed: {e}")
            return False

    async def get_tabs(self) -> list[dict[str, Any]]:
        """Get list of open tabs."""
        tabs: list[dict[str, Any]] = []
        try:
            if self._backend == 'playwright' and self._context:
                for page in self._context.pages:
                    tabs.append({
                        'id': str(id(page)),
                        'url': page.url,
                        'title': await page.title()
                    })
            elif self._backend == 'selenium' and self._driver:
                tabs.append({
                    'id': 'main',
                    'url': await asyncio.to_thread(lambda: self._driver.current_url),
                    'title': await asyncio.to_thread(lambda: self._driver.title)
                })
        except Exception as e:
            logger.debug(f"Get tabs failed: {e}")
        return tabs

    async def close_tab(self, tab_id: str) -> bool:
        """Close a specific tab."""
        try:
            if self._backend == 'playwright' and self._context:
                for page in self._context.pages:
                    if str(id(page)) == tab_id:
                        await page.close()
                        return True
        except Exception as e:
            logger.debug(f"Close tab failed: {e}")
        return False


class BrowserManager:
    """Manages browser automation backends."""

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self._automation: BrowserAutomation | None = None
        self._is_initialized = False
        browser_config = config.get('browser', {}) or {}
        self._cdp = CDPBrowserAutomation(browser_config)
        self._webdriver = WebDriverBrowserAutomation(browser_config)

    async def initialize(self) -> bool:
        """Initialize browser automation."""
        if not (self.config.get('browser', {}) or {}).get('enabled', True):
            logger.debug("Browser automation disabled by config")
            return False

        # Try CDP first (lighter weight)
        if await self._cdp.initialize():
            self._automation = self._cdp
            self._is_initialized = True
            return True

        # Fall back to WebDriver
        if await self._webdriver.initialize():
            self._automation = self._webdriver
            self._is_initialized = True
            return True

        logger.warning("No browser automation backend available")
        return False

    async def cleanup(self) -> None:
        """Cleanup all backends."""
        errors = 0
        for backend in (self._automation, self._cdp, self._webdriver):
            if backend is None:
                continue
            try:
                await backend.cleanup()
            except Exception as e:
                errors += 1
                logger.debug(f"Browser backend cleanup error: {e}")
        if errors:
            logger.warning(f"Browser cleanup encountered {errors} error(s)")
        self._automation = None
        self._is_initialized = False

    @property
    def automation(self) -> BrowserAutomation | None:
        """Get the active automation backend."""
        return self._automation

    @property
    def is_initialized(self) -> bool:
        """Check if browser automation is initialized."""
        return self._is_initialized and self._automation is not None


async def create_browser_manager(config: dict[str, Any]) -> BrowserManager:
    """Factory function to create browser manager."""
    manager = BrowserManager(config)
    await manager.initialize()
    return manager
