"""
Tests for browser automation.

Covers detection, CDP HTTP/WS behavior (PUT/GET fallbacks, page-target
connection), temp-file hygiene, launched-process termination and the
WebDriver fallback path. All network and process calls are mocked.
"""
from __future__ import annotations

import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.browser.automation import (
    BrowserDetector,
    BrowserManager,
    CDPBrowserAutomation,
    WebDriverBrowserAutomation,
)
from src.core.types import ImageInfo


def make_image() -> ImageInfo:
    return ImageInfo(
        path='/tmp/browser-test.png',
        format='png',
        size_bytes=100,
        width=2,
        height=2,
        mime_type='image/png',
        data_url='data:image/png;base64,aGVsbG8=',
    )


class TestBrowserDetector:
    """Browser detection."""

    def test_detect_filters_to_existing(self):
        with patch.object(BrowserDetector, 'BROWSERS', {
            'chrome': {'linux': ['definitely-not-installed-xyz']},
            'firefox': {'linux': ['definitely-not-installed-abc']},
        }), patch('src.browser.automation.get_current_platform') as mock_platform:
            mock_platform.return_value = MagicMock(value='linux')
            with patch('src.browser.automation.shutil.which', return_value=None), \
                     patch('src.browser.automation.Path.exists', return_value=False):
                detected = BrowserDetector.detect_browsers()
        assert detected == {}

    def test_detect_finds_browser(self):
        with patch.object(BrowserDetector, 'BROWSERS', {
            'chrome': {'linux': ['google-chrome']},
        }):
            with patch('src.browser.automation.get_current_platform') as mock_platform:
                mock_platform.return_value = MagicMock(value='linux')
                with patch('src.browser.automation.shutil.which', return_value='/usr/bin/google-chrome'):
                    detected = BrowserDetector.detect_browsers()
        assert 'chrome' in detected

    def test_default_browser_preference(self):
        detected_map = {'firefox': ['firefox'], 'chrome': ['google-chrome']}
        with patch.object(BrowserDetector, 'detect_browsers', return_value=detected_map):
            assert BrowserDetector.get_default_browser() == 'chrome'

    def test_no_browsers(self):
        with patch.object(BrowserDetector, 'detect_browsers', return_value={}):
            assert BrowserDetector.get_default_browser() is None


class TestCDPInitialize:
    """CDP backend initialization."""

    @pytest.mark.asyncio
    async def test_skips_non_chromium(self):
        """Firefox/Safari do not speak CDP; the backend must decline quickly."""
        cdp = CDPBrowserAutomation({'preferred': 'firefox'})
        with patch.object(BrowserDetector, 'detect_browsers',
                          return_value={'firefox': ['/usr/bin/firefox']}), \
             patch.object(BrowserDetector, 'get_default_browser', return_value='firefox'):
            assert await cdp.initialize() is False

    @pytest.mark.asyncio
    async def test_no_browser_found(self):
        cdp = CDPBrowserAutomation({})
        with patch.object(BrowserDetector, 'detect_browsers', return_value={}), \
             patch.object(BrowserDetector, 'get_default_browser', return_value=None):
            assert await cdp.initialize() is False

    @pytest.mark.asyncio
    async def test_connect_existing_success(self):
        cdp = CDPBrowserAutomation({'reuse_sessions': True})
        cdp._browser = 'chrome'

        with patch.object(cdp, '_http_json', new_callable=AsyncMock,
                          return_value={'webSocketDebuggerUrl': 'ws://localhost:9222/x'}):
            await cdp._connect_existing()

        assert cdp._ws_url == 'ws://localhost:9222/x'

    @pytest.mark.asyncio
    async def test_connect_existing_failure_is_silent(self):
        cdp = CDPBrowserAutomation({})
        with patch.object(cdp, '_http_json', new_callable=AsyncMock, return_value=None):
            await cdp._connect_existing()
        assert cdp._ws_url is None

    @pytest.mark.asyncio
    async def test_http_json_swallows_network_errors(self):
        """A refused debug port must not raise; _http_json returns None."""
        cdp = CDPBrowserAutomation({})
        fake_aiohttp = MagicMock()
        fake_aiohttp.ClientSession.side_effect = ConnectionError('refused')
        with patch.dict(sys.modules, {'aiohttp': fake_aiohttp}):
            result = await cdp._http_json('GET', '/json/version')
        assert result is None


class TestCDPTabOperations:
    """Tab lifecycle over the CDP HTTP API."""

    @pytest.fixture
    def cdp(self):
        cdp = CDPBrowserAutomation({})
        cdp._ws_url = 'ws://localhost:9222/browser'
        cdp._initialized = True
        return cdp

    @pytest.mark.asyncio
    async def test_new_tab_put_then_get_fallback(self, cdp):
        """Modern Chromium requires PUT; older versions accept GET."""
        calls = []

        async def fake_http(method, path, **kwargs):
            calls.append(method)
            if method == 'PUT':
                return None  # old-style server rejects PUT payload handling
            if method == 'GET' and path.startswith('/json/new'):
                return {'id': 'TAB1', 'url': 'about:blank'}
            return None

        with patch.object(cdp, '_http_json', side_effect=fake_http):
            assert await cdp.new_tab('about:blank') is True

        assert calls == ['PUT', 'GET']
        assert cdp._tabs[0].id == 'TAB1'

    @pytest.mark.asyncio
    async def test_new_tab_put_success(self, cdp):
        async def fake_http(method, path, **kwargs):
            return {'id': 'TAB2'}

        with patch.object(cdp, '_http_json', side_effect=fake_http):
            assert await cdp.new_tab() is True

    @pytest.mark.asyncio
    async def test_new_tab_without_connection(self, cdp):
        cdp._ws_url = None
        assert await cdp.new_tab() is False

    @pytest.mark.asyncio
    async def test_get_tabs_filters_pages(self, cdp):
        async def fake_http(method, path, **kwargs):
            return [
                {'id': '1', 'type': 'page', 'url': 'http://x/', 'title': 'X'},
                {'id': '2', 'type': 'service_worker', 'url': 'sw.js', 'title': ''},
            ]

        with patch.object(cdp, '_http_json', side_effect=fake_http):
            tabs = await cdp.get_tabs()

        assert len(tabs) == 1
        assert tabs[0]['id'] == '1'

    @pytest.mark.asyncio
    async def test_close_tab_uses_target_close(self, cdp):
        with patch.object(cdp, '_ws_send', new_callable=AsyncMock,
                          return_value={'id': 1, 'result': {}}) as mock_send:
            assert await cdp.close_tab('TAB9') is True
        sent = mock_send.call_args.args[1]
        assert sent[0]['method'] == 'Target.closeTarget'
        assert sent[0]['params']['targetId'] == 'TAB9'

    @pytest.mark.asyncio
    async def test_close_tab_failure(self, cdp):
        with patch.object(cdp, '_ws_send', new_callable=AsyncMock,
                          return_value={'id': 1, 'error': {'message': 'nope'}}):
            assert await cdp.close_tab('TAB9') is False


class TestCDPPageCommands:
    """Page navigation and image injection use page targets, not the browser endpoint."""

    @pytest.fixture
    def cdp(self):
        cdp = CDPBrowserAutomation({})
        cdp._ws_url = 'ws://localhost:9222/browser'
        cdp._initialized = True
        return cdp

    @pytest.mark.asyncio
    async def test_navigate_uses_page_target_ws(self, cdp):
        targets = [{'id': 'p1', 'type': 'page', 'webSocketDebuggerUrl': 'ws://localhost:9222/page/p1'}]

        with patch.object(cdp, '_page_targets', new_callable=AsyncMock, return_value=targets), \
             patch.object(cdp, '_ws_send', new_callable=AsyncMock,
                          return_value={'id': 1, 'result': {}}) as mock_send:
            assert await cdp.navigate('file:///tmp/x.html') is True

        # The WS call must target the PAGE url, not the browser endpoint.
        assert mock_send.call_args.args[0] == 'ws://localhost:9222/page/p1'
        assert mock_send.call_args.args[1][0]['method'] == 'Page.navigate'

    @pytest.mark.asyncio
    async def test_navigate_no_targets(self, cdp):
        with patch.object(cdp, '_page_targets', new_callable=AsyncMock, return_value=[]):
            assert await cdp.navigate('file:///tmp/x.html') is False

    @pytest.mark.asyncio
    async def test_navigate_prefers_tracked_active_target(self, cdp):
        """After new_tab(), page commands must target that exact tab, not targets[-1]."""
        targets = [
            {'id': 'old1', 'type': 'page', 'webSocketDebuggerUrl': 'ws://x/old1'},
            {'id': 'new1', 'type': 'page', 'webSocketDebuggerUrl': 'ws://x/new1'},
        ]
        cdp._active_target_id = 'new1'

        with patch.object(cdp, '_page_targets', new_callable=AsyncMock, return_value=targets), \
             patch.object(cdp, '_ws_send', new_callable=AsyncMock,
                          return_value={'id': 1, 'result': {}}) as mock_send:
            assert await cdp.navigate('file:///tmp/x.html') is True

        assert mock_send.call_args.args[0] == 'ws://x/new1'

    @pytest.mark.asyncio
    async def test_navigate_falls_back_when_tracked_tab_gone(self, cdp):
        targets = [
            {'id': 'old1', 'type': 'page', 'webSocketDebuggerUrl': 'ws://x/old1'},
        ]
        cdp._active_target_id = 'closed-tab'

        with patch.object(cdp, '_page_targets', new_callable=AsyncMock, return_value=targets), \
             patch.object(cdp, '_ws_send', new_callable=AsyncMock,
                          return_value={'id': 1, 'result': {}}) as mock_send:
            assert await cdp.navigate('file:///tmp/x.html') is True

        assert mock_send.call_args.args[0] == 'ws://x/old1'
        assert cdp._active_target_id is None  # forgotten after vanishing

    @pytest.mark.asyncio
    async def test_new_tab_records_active_target(self, cdp):
        async def fake_http(method, path, **kwargs):
            return {'id': 'TABX'}

        with patch.object(cdp, '_http_json', side_effect=fake_http):
            assert await cdp.new_tab('about:blank') is True
        assert cdp._active_target_id == 'TABX'

    @pytest.mark.asyncio
    async def test_close_tab_clears_active_tracking(self, cdp):
        cdp._active_target_id = 'TABX'
        with patch.object(cdp, '_ws_send', new_callable=AsyncMock,
                          return_value={'id': 1, 'result': {}}):
            assert await cdp.close_tab('TABX') is True
        assert cdp._active_target_id is None

    @pytest.mark.asyncio
    async def test_inject_image_payload_escaped(self, cdp):
        """Data URLs with quotes must be embedded as JSON strings, not raw."""
        image = make_image()
        image.data_url = 'data:image/png;base64,aa"bb\\cc'

        script = cdp._build_injection_script(image, None)
        # The payload must appear JSON-escaped inside the script.
        assert 'aa\\"bb' in script
        assert 'data:image/png;base64,aa"bb' not in script

    @pytest.mark.asyncio
    async def test_inject_image_reports_js_false(self, cdp):
        targets = [{'id': 'p1', 'type': 'page', 'webSocketDebuggerUrl': 'ws://x/page'}]

        async def fake_ws(ws_url, messages, wait_for_id=None):
            return {'id': wait_for_id, 'result': {'result': {'value': False}}}

        with patch.object(cdp, '_page_targets', new_callable=AsyncMock, return_value=targets), \
             patch.object(cdp, '_ws_send', side_effect=fake_ws):
            assert await cdp.inject_image(make_image()) is False


class TestCDPTempFiles:
    """HTML pages live in a session dir removed on cleanup."""

    @pytest.mark.asyncio
    async def test_create_page_writes_session_file(self, tmp_path):
        cdp = CDPBrowserAutomation({})
        cdp._ws_url = 'ws://x/browser'
        cdp._initialized = True
        cdp._html_dir = tmp_path

        with patch.object(cdp, 'navigate', new_callable=AsyncMock, return_value=True) as mock_nav:
            assert await cdp.create_data_url_page(make_image()) is True

        mock_nav.assert_awaited_once()
        url = mock_nav.call_args.args[0]
        assert url.startswith('file://')
        written = list(tmp_path.glob('*.html'))
        assert len(written) == 1
        assert 'Relentless Image Persistence' in written[0].read_text()

    @pytest.mark.asyncio
    async def test_cleanup_removes_html_dir(self, tmp_path):
        cdp = CDPBrowserAutomation({})
        cdp._html_dir = tmp_path
        (tmp_path / 'page.html').write_text('<html></html>')

        await cdp.cleanup()

        assert not tmp_path.exists()
        assert cdp._initialized is False

    @pytest.mark.asyncio
    async def test_cleanup_terminates_launched_browser(self):
        cdp = CDPBrowserAutomation({})
        proc = MagicMock()
        proc.returncode = None
        proc.terminate = MagicMock()
        proc.kill = MagicMock()
        proc.wait = AsyncMock(returncode=0)
        cdp._launched_proc = proc

        await cdp.cleanup()

        proc.terminate.assert_called_once()
        assert cdp._launched_proc is None

    @pytest.mark.asyncio
    async def test_cleanup_kills_whole_process_group(self):
        """Chromium daemonizes: the tracked child can exit while the real
        tree reparents. Cleanup must signal the entire process group."""
        import signal as signal_mod
        cdp = CDPBrowserAutomation({})
        proc = MagicMock()
        proc.returncode = 0  # direct child already exited (daemonized)
        cdp._launched_proc = proc
        cdp._launched_pgid = 424242

        killpg_calls = []

        def fake_killpg(pgid, sig):
            killpg_calls.append((pgid, sig))
            if sig == signal_mod.SIGKILL:
                raise ProcessLookupError  # group gone after the kill

        with patch('src.browser.automation.os.killpg', side_effect=fake_killpg), \
             patch('src.browser.automation._POSIX', True), \
             patch('src.browser.automation.asyncio.sleep', new_callable=AsyncMock):
            await cdp.cleanup()

        # SIGTERM sent, group checked, SIGKILL sent - even though the
        # tracked child was already dead.
        assert (424242, signal_mod.SIGTERM) in killpg_calls
        assert (424242, signal_mod.SIGKILL) in killpg_calls
        assert cdp._launched_proc is None
        assert cdp._launched_pgid is None

    @pytest.mark.asyncio
    async def test_cleanup_stops_early_when_group_dead(self):
        import signal as signal_mod
        cdp = CDPBrowserAutomation({})
        proc = MagicMock()
        proc.returncode = 0
        cdp._launched_proc = proc
        cdp._launched_pgid = 424243

        killpg_calls = []

        def fake_killpg(pgid, sig):
            killpg_calls.append((pgid, sig))
            if sig == 0:
                raise ProcessLookupError  # group already gone after TERM

        with patch('src.browser.automation.os.killpg', side_effect=fake_killpg), \
             patch('src.browser.automation._POSIX', True), \
             patch('src.browser.automation.asyncio.sleep', new_callable=AsyncMock):
            await cdp.cleanup()

        assert killpg_calls == [(424243, signal_mod.SIGTERM), (424243, 0)]

    @pytest.mark.asyncio
    async def test_launch_skipped_when_port_already_serving(self):
        """Never launch a duplicate browser that would hand off to an
        existing instance (tracked child exits, real browser untracked)."""
        cdp = CDPBrowserAutomation({'headless': True, 'reuse_sessions': False})
        cdp._browser = 'chromium'

        async def fake_connect():
            cdp._ws_url = 'ws://localhost:9222/existing'

        exec_mock = AsyncMock()
        with patch.object(cdp, '_connect_existing', side_effect=fake_connect), \
             patch('src.browser.automation.asyncio.create_subprocess_exec', exec_mock):
            await cdp._launch_browser()

        exec_mock.assert_not_awaited()  # nothing launched

    @pytest.mark.asyncio
    async def test_launch_reuses_existing_when_configured(self):
        cdp = CDPBrowserAutomation({'reuse_sessions': True})
        cdp._browser = 'chromium'

        async def fake_connect():
            cdp._ws_url = 'ws://localhost:9222/existing'

        exec_mock = AsyncMock()
        with patch.object(cdp, '_connect_existing', side_effect=fake_connect), \
             patch('src.browser.automation.asyncio.create_subprocess_exec', exec_mock):
            await cdp._launch_browser()

        exec_mock.assert_not_awaited()
        assert cdp._ws_url == 'ws://localhost:9222/existing'

    @pytest.mark.asyncio
    async def test_cleanup_does_not_touch_unlaunched(self):
        cdp = CDPBrowserAutomation({})
        cdp._launched_proc = None
        await cdp.cleanup()  # must not raise
        assert cdp._launched_proc is None

    @pytest.mark.asyncio
    async def test_headless_flag_added_when_configured(self):
        """browser.headless=true must pass --headless=new to Chromium."""
        cdp = CDPBrowserAutomation({'headless': True})
        cdp._browser = 'chromium'
        captured_args = {}

        async def fake_exec(*args, **kwargs):
            captured_args['args'] = list(args)
            proc = MagicMock()
            proc.pid = 4242
            proc.returncode = None
            proc.terminate = MagicMock()
            proc.wait = AsyncMock()
            return proc

        async def no_connect():
            cdp._ws_url = None

        with patch('src.browser.automation.asyncio.create_subprocess_exec', side_effect=fake_exec), \
             patch.object(cdp, '_connect_existing', side_effect=no_connect), \
             patch('src.browser.automation.shutil.which',
                   side_effect=lambda t: f'/bin/{t}' if t == 'chromium' else None), \
             patch('src.browser.automation.Path.mkdir'), \
             patch('src.browser.automation.os.killpg'), \
             patch('asyncio.sleep', new_callable=AsyncMock):
            await cdp._launch_browser()

        assert '--headless=new' in captured_args['args']

    @pytest.mark.asyncio
    async def test_headless_absent_by_default(self):
        cdp = CDPBrowserAutomation({})
        cdp._browser = 'chromium'
        captured_args = {}

        async def fake_exec(*args, **kwargs):
            captured_args['args'] = list(args)
            proc = MagicMock()
            proc.pid = 1
            proc.returncode = None
            proc.terminate = MagicMock()
            proc.wait = AsyncMock()
            return proc

        async def no_connect():
            cdp._ws_url = None

        with patch('src.browser.automation.asyncio.create_subprocess_exec', side_effect=fake_exec), \
             patch.object(cdp, '_connect_existing', side_effect=no_connect), \
             patch('src.browser.automation.shutil.which',
                   side_effect=lambda t: f'/bin/{t}' if t == 'chromium' else None), \
             patch('src.browser.automation.Path.mkdir'), \
             patch('src.browser.automation.os.killpg'), \
             patch('asyncio.sleep', new_callable=AsyncMock):
            await cdp._launch_browser()

        assert '--headless=new' not in captured_args['args']


class TestWebDriverBackend:
    """WebDriver (Playwright/Selenium) fallback behavior."""

    @pytest.mark.asyncio
    async def test_no_backend_available(self):
        wd = WebDriverBrowserAutomation({})
        # A None entry in sys.modules makes `import x` raise ImportError.
        with patch.dict(sys.modules, {'playwright': None, 'selenium': None,
                                      'playwright.async_api': None,
                                      'selenium.webdriver': None,
                                      'selenium.webdriver.chrome': None,
                                      'selenium.webdriver.chrome.options': None}):
            assert await wd.initialize() is False
        assert wd._initialized is False

    @pytest.mark.asyncio
    async def test_operations_without_init(self):
        wd = WebDriverBrowserAutomation({})
        assert await wd.new_tab() is False
        assert await wd.navigate('http://x') is False
        assert await wd.inject_image(make_image()) is False
        assert await wd.get_tabs() == []
        assert await wd.close_tab('x') is False

    @pytest.mark.asyncio
    async def test_cleanup_is_safe_when_uninitialized(self):
        wd = WebDriverBrowserAutomation({})
        await wd.cleanup()  # must not raise
        assert wd._initialized is False


class TestBrowserManager:
    """Backend selection and cleanup."""

    @pytest.mark.asyncio
    async def test_cdp_preferred_over_webdriver(self):
        manager = BrowserManager({'browser': {'enabled': True}})
        with patch.object(manager._cdp, 'initialize', new_callable=AsyncMock, return_value=True):
            assert await manager.initialize() is True
        assert manager._automation is manager._cdp
        assert manager.is_initialized is True

    @pytest.mark.asyncio
    async def test_webdriver_fallback(self):
        manager = BrowserManager({'browser': {'enabled': True}})
        with patch.object(manager._cdp, 'initialize', new_callable=AsyncMock, return_value=False), \
             patch.object(manager._webdriver, 'initialize', new_callable=AsyncMock, return_value=True):
            assert await manager.initialize() is True
        assert manager._automation is manager._webdriver

    @pytest.mark.asyncio
    async def test_disabled_by_config(self):
        manager = BrowserManager({'browser': {'enabled': False}})
        with patch.object(manager._cdp, 'initialize', new_callable=AsyncMock) as mock_cdp:
            assert await manager.initialize() is False
        mock_cdp.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_backend(self):
        manager = BrowserManager({'browser': {'enabled': True}})
        with patch.object(manager._cdp, 'initialize', new_callable=AsyncMock, return_value=False), \
             patch.object(manager._webdriver, 'initialize', new_callable=AsyncMock, return_value=False):
            assert await manager.initialize() is False
        assert manager.is_initialized is False

    @pytest.mark.asyncio
    async def test_cleanup_survives_backend_errors(self):
        manager = BrowserManager({'browser': {'enabled': True}})
        manager._automation = manager._cdp
        with patch.object(manager._cdp, 'cleanup', new_callable=AsyncMock,
                          side_effect=RuntimeError('boom')), \
             patch.object(manager._webdriver, 'cleanup', new_callable=AsyncMock):
            await manager.cleanup()  # must not raise
        assert manager._automation is None
