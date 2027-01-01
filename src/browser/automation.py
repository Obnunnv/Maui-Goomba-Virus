"""
Browser automation for Relentless Image Persistence Automation.
"""
from __future__ import annotations
import asyncio
import json
import os
import shutil
import tempfile
import base64
from pathlib import Path
from typing import Optional, List, Dict, Any, Set
from dataclasses import dataclass, field
from urllib.parse import urlparse

from ..core.types import BrowserAutomation, ImageInfo, Platform
from ..utils.logging import get_logger
from ..platform_adapter import get_current_platform


logger = get_logger(__name__)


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
    tabs: List[BrowserTab] = field(default_factory=list)
    process_id: Optional[int] = None


class BrowserDetector:
    """Detect available browsers on the system."""
    
    BROWSERS = {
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
    def detect_browsers(cls) -> Dict[str, List[str]]:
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
    def get_default_browser(cls) -> Optional[str]:
        """Get the default browser."""
        detected = cls.detect_browsers()
        # Preference order
        preference = ['chrome', 'firefox', 'edge', 'brave', 'vivaldi', 'safari']
        for browser in preference:
            if browser in detected:
                return browser
        return list(detected.keys())[0] if detected else None


class CDPBrowserAutomation(BrowserAutomation):
    """Browser automation using Chrome DevTools Protocol."""
    
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self._browser: Optional[str] = None
        self._debug_port = 9222
        self._ws_url: Optional[str] = None
        self._initialized = False
        self._tabs: List[BrowserTab] = []
        self._session: Optional[BrowserSession] = None
    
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
        
        # Try to connect to existing browser or launch new one
        if self.config.get('reuse_sessions', True):
            await self._connect_existing()
        
        if not self._ws_url:
            await self._launch_browser()
        
        if self._ws_url:
            self._initialized = True
            logger.info(f"Browser automation initialized: {self._browser}")
            return True
        
        return False
    
    async def _connect_existing(self) -> None:
        """Try to connect to existing browser with debug port."""
        try:
            import aiohttp
            async with aiohttp.ClientSession() as session:
                async with session.get(f'http://localhost:{self._debug_port}/json/version') as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        self._ws_url = data.get('webSocketDebuggerUrl')
                        logger.debug(f"Connected to existing browser: {self._ws_url}")
        except Exception:
            pass
    
    async def _launch_browser(self) -> None:
        """Launch browser with debug port.

        Uses the platform-aware paths from BrowserDetector so this works on
        Windows (chrome.exe) and macOS (.app bundles) as well as Linux.
        """
        detected = BrowserDetector.detect_browsers()
        paths = detected.get(self._browser, [])

        # Windows .exe entries need PATH lookup; app-bundle/exe paths may not
        # be on PATH, so Path(path).exists() covers those.
        for path in paths:
            if not (shutil.which(path) or Path(path).exists()):
                continue
            try:
                # Launch with remote debugging
                args = [
                    path,
                    f'--remote-debugging-port={self._debug_port}',
                    '--no-first-run',
                    '--no-default-browser-check',
                    '--disable-extensions',
                    # Chrome 111+ rejects CDP WebSocket connections without this
                    '--remote-allow-origins=*',
                ]

                # Use a dedicated profile so we never touch the user's session
                if get_current_platform() == Platform.WINDOWS:
                    profile_dir = Path.home() / f'.relentless-browser-{self._browser}'
                else:
                    profile_dir = Path.home() / f'.config/relentless-browser-{self._browser}'
                profile_dir.mkdir(parents=True, exist_ok=True)
                args.append(f'--user-data-dir={profile_dir}')

                proc = await asyncio.create_subprocess_exec(
                    *args,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL
                )

                # Poll for the debug port instead of a fixed sleep
                for _ in range(20):
                    await asyncio.sleep(0.25)
                    await self._connect_existing()
                    if self._ws_url:
                        break

                if self._ws_url:
                    self._session = BrowserSession(
                        browser=self._browser,
                        profile=str(profile_dir),
                        process_id=proc.pid
                    )
                    return
            except Exception as e:
                logger.debug(f"Failed to launch {path}: {e}")
    
    async def cleanup(self) -> None:
        """Cleanup browser resources."""
        self._initialized = False
        self._ws_url = None
        self._tabs.clear()
    
    async def new_tab(self, url: str = "about:blank") -> bool:
        """Open a new tab."""
        if not self._ws_url:
            return False

        try:
            import aiohttp
            from urllib.parse import quote
            async with aiohttp.ClientSession() as session:
                # Chrome 111+ requires PUT (not POST) for /json/new, with the
                # URL passed as a query parameter.
                async with session.put(
                    f'http://localhost:{self._debug_port}/json/new?{quote(url, safe="")}'
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        tab_id = data.get('id')
                        if tab_id:
                            self._tabs.append(BrowserTab(id=tab_id, url=url, title=''))
                            return True
        except Exception as e:
            logger.debug(f"New tab failed: {e}")
        return False
    
    async def navigate(self, url: str) -> bool:
        """Navigate to a URL in the active tab."""
        if not self._ws_url or not self._tabs:
            return False
        
        # Use the first/active tab
        tab = self._tabs[0]
        
        try:
            import aiohttp
            async with aiohttp.ClientSession() as session:
                # Send navigation command via CDP
                msg = {
                    'id': 1,
                    'method': 'Page.navigate',
                    'params': {'url': url}
                }
                async with session.ws_connect(self._ws_url) as ws:
                    await ws.send_json(msg)
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            data = msg.json()
                            if data.get('id') == 1:
                                return 'error' not in data
        except Exception as e:
            logger.debug(f"Navigate failed: {e}")
        return False
    
    async def inject_image(self, image: ImageInfo, selector: Optional[str] = None) -> bool:
        """Inject an image into the current page."""
        if not self._ws_url or not self._tabs:
            return False
        
        try:
            import aiohttp
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(self._ws_url) as ws:
                    # Enable Runtime domain
                    await ws.send_json({'id': 1, 'method': 'Runtime.enable'})
                    
                    # Inject image via JavaScript
                    script = self._build_injection_script(image, selector)
                    await ws.send_json({
                        'id': 2,
                        'method': 'Runtime.evaluate',
                        'params': {
                            'expression': script,
                            'awaitPromise': True
                        }
                    })
                    
                    async for msg in ws:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            data = msg.json()
                            if data.get('id') == 2:
                                return 'error' not in data
        except Exception as e:
            logger.debug(f"Inject image failed: {e}")
        return False
    
    def _build_injection_script(self, image: ImageInfo, selector: Optional[str]) -> str:
        """Build JavaScript to inject image."""
        data_url = image.data_url or ""
        
        if selector:
            return f'''
            (() => {{
                const el = document.querySelector("{selector}");
                if (el) {{
                    if (el.tagName === 'IMG') {{
                        el.src = "{data_url}";
                    }} else {{
                        el.style.backgroundImage = `url("{data_url}")`;
                    }}
                    return true;
                }}
                return false;
            }})()
            '''
        else:
            return f'''
            (() => {{
                const img = document.createElement('img');
                img.src = "{data_url}";
                img.style.maxWidth = '100%';
                img.style.height = 'auto';
                document.body.appendChild(img);
                return true;
            }})()
            '''
    
    async def create_data_url_page(self, image: ImageInfo) -> bool:
        """Create a page displaying the image via data URL."""
        html_content = f'''<!DOCTYPE html>
<html>
<head>
    <title>Relentless Image</title>
    <style>
        body {{ margin: 0; padding: 20px; background: #1a1a1a; display: flex; justify-content: center; align-items: center; min-height: 100vh; }}
        img {{ max-width: 100%; max-height: 90vh; box-shadow: 0 4px 20px rgba(0,0,0,0.5); border-radius: 8px; }}
        h1 {{ color: #fff; font-family: sans-serif; text-align: center; margin-bottom: 20px; }}
    </style>
</head>
<body>
    <h1>Relentless Image Persistence</h1>
    <img src="{image.data_url}" alt="Persisted Image" />
</body>
</html>'''
        
        # Save to temp file and open
        try:
            with tempfile.NamedTemporaryFile(mode='w', suffix='.html', delete=False,
                                             encoding='utf-8') as f:
                f.write(html_content)
                temp_path = f.name

            # Path.as_uri() produces a correct file URL on every platform
            # (file:///C:/... on Windows; plain interpolation does not).
            return await self.navigate(Path(temp_path).resolve().as_uri())
        except Exception as e:
            logger.debug(f"Create data URL page failed: {e}")
            return False
    
    async def get_tabs(self) -> List[Dict[str, Any]]:
        """Get list of open tabs."""
        if not self._ws_url:
            return []
        
        try:
            import aiohttp
            async with aiohttp.ClientSession() as session:
                async with session.get(f'http://localhost:{self._debug_port}/json') as resp:
                    if resp.status == 200:
                        tabs = await resp.json()
                        return [{'id': t.get('id'), 'url': t.get('url'), 'title': t.get('title')} for t in tabs]
        except Exception as e:
            logger.debug(f"Get tabs failed: {e}")
        return []
    
    async def close_tab(self, tab_id: str) -> bool:
        """Close a specific tab."""
        if not self._ws_url:
            return False
        
        try:
            import aiohttp
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    f'http://localhost:{self._debug_port}/json/close/{tab_id}'
                ) as resp:
                    return resp.status == 200
        except Exception as e:
            logger.debug(f"Close tab failed: {e}")
        return False


class WebDriverBrowserAutomation(BrowserAutomation):
    """Browser automation using WebDriver (Selenium/Playwright)."""
    
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self._driver = None
        self._initialized = False
    
    async def initialize(self) -> bool:
        """Initialize WebDriver."""
        try:
            # Try Playwright first
            from playwright.async_api import async_playwright
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(headless=False)
            self._context = await self._browser.new_context()
            self._page = await self._context.new_page()
            self._initialized = True
            logger.info("Playwright browser automation initialized")
            return True
        except ImportError:
            pass
        except Exception as e:
            # Playwright installed but browser binaries missing, launch failed,
            # etc. must not crash the whole engine - fall through to Selenium.
            logger.debug(f"Playwright initialization failed: {e}")

        try:
            # Try Selenium
            from selenium import webdriver
            from selenium.webdriver.chrome.options import Options
            options = Options()
            options.add_argument('--remote-debugging-port=9222')
            self._driver = webdriver.Chrome(options=options)
            self._initialized = True
            logger.info("Selenium browser automation initialized")
            return True
        except ImportError:
            pass
        except Exception as e:
            # Missing/mismatched chromedriver etc.
            logger.debug(f"Selenium initialization failed: {e}")

        logger.warning("No WebDriver backend available (Playwright or Selenium)")
        return False
    
    async def cleanup(self) -> None:
        """Cleanup WebDriver."""
        if hasattr(self, '_page') and self._page:
            await self._page.close()
        if hasattr(self, '_context') and self._context:
            await self._context.close()
        if hasattr(self, '_browser') and self._browser:
            await self._browser.close()
        if hasattr(self, '_playwright') and self._playwright:
            await self._playwright.stop()
        if hasattr(self, '_driver') and self._driver:
            self._driver.quit()
        self._initialized = False
    
    async def new_tab(self, url: str = "about:blank") -> bool:
        """Open a new tab."""
        if not self._initialized:
            return False
        
        try:
            if hasattr(self, '_context'):
                page = await self._context.new_page()
                await page.goto(url)
                return True
            elif self._driver:
                self._driver.execute_script(f"window.open('{url}', '_blank');")
                return True
        except Exception as e:
            logger.debug(f"New tab failed: {e}")
        return False
    
    async def navigate(self, url: str) -> bool:
        """Navigate to a URL."""
        if not self._initialized:
            return False
        
        try:
            if hasattr(self, '_page'):
                await self._page.goto(url)
                return True
            elif self._driver:
                self._driver.get(url)
                return True
        except Exception as e:
            logger.debug(f"Navigate failed: {e}")
        return False
    
    async def inject_image(self, image: ImageInfo, selector: Optional[str] = None) -> bool:
        """Inject an image into the current page."""
        if not self._initialized:
            return False
        
        try:
            script = f'''
            (() => {{
                const img = document.createElement('img');
                img.src = "{image.data_url}";
                img.style.maxWidth = '100%';
                img.style.height = 'auto';
                document.body.appendChild(img);
                return true;
            }})()
            '''
            if hasattr(self, '_page'):
                await self._page.evaluate(script)
                return True
            elif self._driver:
                self._driver.execute_script(script)
                return True
        except Exception as e:
            logger.debug(f"Inject image failed: {e}")
        return False
    
    async def create_data_url_page(self, image: ImageInfo) -> bool:
        """Create a page displaying the image via data URL."""
        html_content = f'''<!DOCTYPE html>
<html>
<head>
    <title>Relentless Image</title>
    <style>
        body {{ margin: 0; padding: 20px; background: #1a1a1a; display: flex; justify-content: center; align-items: center; min-height: 100vh; }}
        img {{ max-width: 100%; max-height: 90vh; box-shadow: 0 4px 20px rgba(0,0,0,0.5); border-radius: 8px; }}
    </style>
</head>
<body>
    <img src="{image.data_url}" alt="Persisted Image" />
</body>
</html>'''
        
        import tempfile
        try:
            with tempfile.NamedTemporaryFile(mode='w', suffix='.html', delete=False,
                                             encoding='utf-8') as f:
                f.write(html_content)
                temp_path = f.name

            return await self.navigate(Path(temp_path).resolve().as_uri())
        except Exception as e:
            logger.debug(f"Create data URL page failed: {e}")
            return False
    
    async def get_tabs(self) -> List[Dict[str, Any]]:
        """Get list of open tabs."""
        tabs = []
        try:
            if hasattr(self, '_context'):
                for page in self._context.pages:
                    tabs.append({
                        'id': str(id(page)),
                        'url': page.url,
                        'title': await page.title()
                    })
            elif self._driver:
                tabs.append({
                    'id': 'main',
                    'url': self._driver.current_url,
                    'title': self._driver.title
                })
        except Exception as e:
            logger.debug(f"Get tabs failed: {e}")
        return tabs
    
    async def close_tab(self, tab_id: str) -> bool:
        """Close a specific tab."""
        try:
            if hasattr(self, '_context'):
                for page in self._context.pages:
                    if str(id(page)) == tab_id:
                        await page.close()
                        return True
        except Exception as e:
            logger.debug(f"Close tab failed: {e}")
        return False


class BrowserManager:
    """Manages browser automation backends."""
    
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self._automation: Optional[BrowserAutomation] = None
        self._cdp = CDPBrowserAutomation(config.get('browser', {}))
        self._webdriver = WebDriverBrowserAutomation(config.get('browser', {}))
    
    async def initialize(self) -> bool:
        """Initialize browser automation."""
        # Try CDP first (lighter weight)
        if await self._cdp.initialize():
            self._automation = self._cdp
            return True
        
        # Fall back to WebDriver
        if await self._webdriver.initialize():
            self._automation = self._webdriver
            return True
        
        logger.warning("No browser automation backend available")
        return False
    
    async def cleanup(self) -> None:
        """Cleanup all backends."""
        if self._automation:
            await self._automation.cleanup()
        await self._cdp.cleanup()
        await self._webdriver.cleanup()
    
    @property
    def automation(self) -> Optional[BrowserAutomation]:
        """Get the active automation backend."""
        return self._automation
    
    @property
    def is_initialized(self) -> bool:
        """Check if browser automation is initialized."""
        return self._automation is not None and self._automation._initialized


async def create_browser_manager(config: Dict[str, Any]) -> BrowserManager:
    """Factory function to create browser manager."""
    manager = BrowserManager(config)
    await manager.initialize()
    return manager