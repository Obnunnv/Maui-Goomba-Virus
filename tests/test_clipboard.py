"""
Tests for the clipboard manager.

Covers capability detection, data URL handling, platform dispatch,
contention retries, backend-hang detection, verification, monitoring
backoff and cleanup. All external commands are mocked.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
from unittest.mock import AsyncMock, patch

import pytest

from src.clipboard.manager import (
    ClipboardCapabilities,
    ClipboardManager,
)
from src.core.types import ImageInfo, Platform
from src.utils.subprocess import CommandTimeoutError


def make_image(mime: str = 'image/png', data: bytes = b'PNGDATA') -> ImageInfo:
    b64 = base64.b64encode(data).decode()
    return ImageInfo(
        path='/tmp/clip-test.png',
        format=mime.rsplit('/', maxsplit=1)[-1],
        size_bytes=len(data),
        width=1,
        height=1,
        mime_type=mime,
        data_url=f'data:{mime};base64,{b64}',
        checksum=hashlib.sha256(data).hexdigest(),
    )


@pytest.fixture
def manager():
    return ClipboardManager({'monitor': False})


class TestPlatformDetection:
    """platform.system() -> Platform mapping."""

    def test_windows_maps_to_windows_platform(self):
        """Regression: Platform('windows') raised ValueError (enum is 'win32'),
        silently disabling the clipboard on Windows."""
        from src.clipboard.manager import _SYSTEM_TO_PLATFORM
        assert _SYSTEM_TO_PLATFORM['windows'] == Platform.WINDOWS
        assert _SYSTEM_TO_PLATFORM['win32'] == Platform.WINDOWS

    def test_all_system_values_mapped(self):
        from src.clipboard.manager import _SYSTEM_TO_PLATFORM
        for system in ('linux', 'darwin', 'windows', 'win32'):
            assert system in _SYSTEM_TO_PLATFORM

    def test_unknown_system_maps_to_unknown(self):
        from src.clipboard.manager import _SYSTEM_TO_PLATFORM
        assert _SYSTEM_TO_PLATFORM.get('freebsd', Platform.UNKNOWN) == Platform.UNKNOWN

    def test_manager_init_uses_mapping(self):
        with patch('src.clipboard.manager.platform.system', return_value='Windows'):
            mgr = ClipboardManager({'monitor': False})
        assert mgr.platform == Platform.WINDOWS


class TestCapabilities:
    """Capability detection per platform."""

    @pytest.mark.asyncio
    async def test_linux_detection_xclip(self, manager):
        manager._platform = Platform.LINUX
        with patch('src.clipboard.manager.shutil.which') as mock_which:
            mock_which.side_effect = lambda tool: '/usr/bin/' + tool if tool == 'xclip' else None
            caps = await manager._detect_capabilities()
        assert caps.supports_images is True
        assert 'image/png' in caps.formats

    @pytest.mark.asyncio
    async def test_linux_detection_nothing(self, manager):
        manager._platform = Platform.LINUX
        with patch('src.clipboard.manager.shutil.which', return_value=None):
            caps = await manager._detect_capabilities()
        assert caps.supports_images is False

    @pytest.mark.asyncio
    async def test_macos_detection_requires_osascript(self, manager):
        manager._platform = Platform.MACOS
        with patch('src.clipboard.manager.shutil.which') as mock_which:
            mock_which.side_effect = lambda tool: '/usr/bin/osascript' if tool == 'osascript' else None
            caps = await manager._detect_capabilities()
        assert caps.supports_images is True

    @pytest.mark.asyncio
    async def test_macos_detection_missing_osascript(self, manager):
        manager._platform = Platform.MACOS
        with patch('src.clipboard.manager.shutil.which', return_value=None):
            caps = await manager._detect_capabilities()
        assert caps.supports_images is False

    @pytest.mark.asyncio
    async def test_unknown_platform(self):
        mgr = ClipboardManager({'monitor': False})
        mgr._platform = Platform.UNKNOWN
        caps = await mgr._detect_capabilities()
        assert caps.supports_images is False


class TestSetImage:
    """Setting images to the clipboard."""

    @pytest.mark.asyncio
    async def test_set_image_data_url_decoded(self, manager):
        manager._platform = Platform.LINUX
        payload = b'\x89PNG\r\n\x1a\n-fake'
        image = make_image(data=payload)

        with patch('src.clipboard.manager.shutil.which', side_effect=lambda t: f'/bin/{t}' if t == 'xclip' else None), \
             patch('src.clipboard.manager.run_cmd', new_callable=AsyncMock) as mock_run:
            mock_run.return_value = (0, b'', b'')
            ok = await manager.set_image(image)

        assert ok is True
        assert manager.last_content == payload
        # Verify the payload was passed to xclip stdin
        call = mock_run.call_args
        assert call.args[0][0] == 'xclip'
        assert call.kwargs.get('input_data') == payload

    @pytest.mark.asyncio
    async def test_set_image_no_data_url(self, manager):
        image = make_image()
        image.data_url = None
        assert await manager.set_image(image) is False

    @pytest.mark.asyncio
    async def test_set_image_malformed_base64(self, manager):
        image = make_image()
        image.data_url = 'data:image/png;base64,!!!not-base64!!!'
        assert await manager.set_image(image) is False

    @pytest.mark.asyncio
    async def test_set_image_bare_base64(self, manager):
        manager._platform = Platform.LINUX
        payload = b'RAWBYTES'
        image = make_image(data=payload)
        image.data_url = base64.b64encode(payload).decode()

        with patch('src.clipboard.manager.shutil.which', side_effect=lambda t: f'/bin/{t}' if t == 'xclip' else None), \
             patch('src.clipboard.manager.run_cmd', new_callable=AsyncMock, return_value=(0, b'', b'')):
            assert await manager.set_image(image) is True

    @pytest.mark.asyncio
    async def test_contention_retry_then_success(self, manager):
        """Transient failures (clipboard busy) are retried."""
        manager._platform = Platform.LINUX
        calls = {'n': 0}

        async def fake_run(args, input_data=None, timeout=30.0, capture_stdout=True):
            calls['n'] += 1
            if calls['n'] < 2:
                return (1, b'', b'busy')  # first attempt fails
            return (0, b'', b'')

        with patch('src.clipboard.manager.shutil.which', side_effect=lambda t: f'/bin/{t}' if t == 'xclip' else None), \
             patch('src.clipboard.manager.run_cmd', side_effect=fake_run), \
             patch('src.clipboard.manager.CONTENTION_RETRY_DELAY', 0.0):
            ok = await manager.set_image(make_image())

        assert ok is True
        assert calls['n'] == 2

    @pytest.mark.asyncio
    async def test_all_attempts_fail(self, manager):
        manager._platform = Platform.LINUX
        with patch('src.clipboard.manager.shutil.which', side_effect=lambda t: f'/bin/{t}' if t == 'xclip' else None), \
             patch('src.clipboard.manager.run_cmd', new_callable=AsyncMock, return_value=(1, b'', b'busy')), \
             patch('src.clipboard.manager.CONTENTION_RETRY_DELAY', 0.0):
            ok = await manager.set_image(make_image())
        assert ok is False

    @pytest.mark.asyncio
    async def test_backend_hang_not_retried(self, manager):
        """A hung backend (timeout) must not be retried - it would multiply the hang."""
        manager._platform = Platform.LINUX
        calls = {'n': 0}

        async def hang(args, input_data=None, timeout=30.0, capture_stdout=True):
            calls['n'] += 1
            raise CommandTimeoutError(args, timeout)

        with patch('src.clipboard.manager.shutil.which', side_effect=lambda t: f'/bin/{t}' if t == 'xclip' else None), \
             patch('src.clipboard.manager.run_cmd', side_effect=hang):
            ok = await manager.set_image(make_image())

        assert ok is False
        assert calls['n'] == 1  # exactly one attempt, no retry storm

    @pytest.mark.asyncio
    async def test_linux_falls_back_to_wlcopy(self, manager):
        manager._platform = Platform.LINUX
        seen = []

        async def fake_run(args, input_data=None, timeout=30.0, capture_stdout=True):
            seen.append(args[0])
            return (0 if args[0] == 'wl-copy' else 1, b'', b'')

        def which(tool):
            return f'/bin/{tool}' if tool in ('xclip', 'wl-copy') else None

        with patch('src.clipboard.manager.shutil.which', side_effect=which), \
             patch('src.clipboard.manager.run_cmd', side_effect=fake_run), \
             patch('src.clipboard.manager.CONTENTION_RETRY_DELAY', 0.0):
            ok = await manager.set_image(make_image())

        assert ok is True
        assert seen[0] == 'xclip'
        assert 'wl-copy' in seen

    @pytest.mark.asyncio
    async def test_no_tools_fails_fast(self, manager):
        manager._platform = Platform.LINUX
        with patch('src.clipboard.manager.shutil.which', return_value=None):
            assert await manager.set_image(make_image()) is False

    @pytest.mark.asyncio
    async def test_unknown_platform_set_fails(self, manager):
        manager._platform = Platform.UNKNOWN
        assert await manager.set_image(make_image()) is False


class TestGetImage:
    """Reading images from the clipboard."""

    @pytest.mark.asyncio
    async def test_get_image_linux_png_target(self, manager):
        manager._platform = Platform.LINUX

        async def fake_run(args, input_data=None, timeout=30.0, capture_stdout=True):
            if 'TARGETS' in args:
                return (0, b'image/png\nimage/jpeg\n', b'')
            return (0, b'PNG-BYTES', b'')

        with patch('src.clipboard.manager.shutil.which', side_effect=lambda t: f'/bin/{t}' if t == 'xclip' else None), \
             patch('src.clipboard.manager.run_cmd', side_effect=fake_run):
            data = await manager.get_image()

        assert data == b'PNG-BYTES'

    @pytest.mark.asyncio
    async def test_get_image_none_available(self, manager):
        manager._platform = Platform.LINUX
        with patch('src.clipboard.manager.shutil.which', return_value=None):
            assert await manager.get_image() is None

    @pytest.mark.asyncio
    async def test_macos_get_returns_raw_bytes(self, manager):
        manager._platform = Platform.MACOS
        png = b'\x89PNG\r\n\x1a\n' + bytes(range(50))

        with patch('src.clipboard.manager.run_cmd', new_callable=AsyncMock, return_value=(0, png, b'')):
            data = await manager.get_image()

        assert data == png

    @pytest.mark.asyncio
    async def test_macos_get_missing_value(self, manager):
        manager._platform = Platform.MACOS
        with patch('src.clipboard.manager.run_cmd', new_callable=AsyncMock,
                   return_value=(0, b'missing value', b'')):
            assert await manager.get_image() is None


class TestVerify:
    """Clipboard verification."""

    @pytest.mark.asyncio
    async def test_verify_disabled(self, manager):
        manager.config['verify_clipboard'] = False
        assert await manager.verify_clipboard('anything') is True

    @pytest.mark.asyncio
    async def test_verify_checksum_match(self, manager):
        payload = b'VERIFY-ME'
        checksum = hashlib.sha256(payload).hexdigest()

        with patch.object(manager, 'get_image', new_callable=AsyncMock, return_value=payload):
            assert await manager.verify_clipboard(checksum) is True

    @pytest.mark.asyncio
    async def test_verify_empty_clipboard(self, manager):
        with patch.object(manager, 'get_image', new_callable=AsyncMock, return_value=None):
            assert await manager.verify_clipboard('x') is False

    @pytest.mark.asyncio
    async def test_verify_mismatch_no_fallback(self, manager):
        """Without a previous write to compare against, mismatch is a failure."""
        with patch.object(manager, 'get_image', new_callable=AsyncMock, return_value=b'other'):
            assert await manager.verify_clipboard('deadbeef') is False


class TestMonitoring:
    """Clipboard monitoring lifecycle."""

    @pytest.mark.asyncio
    async def test_monitor_start_stop(self, manager):
        manager._capabilities = ClipboardCapabilities(supports_images=True)
        await manager.start_monitoring()
        assert manager._monitor_task is not None
        await asyncio.sleep(0)
        await manager.stop_monitoring()
        assert manager._monitor_task is None

    @pytest.mark.asyncio
    async def test_monitor_skipped_without_support(self, manager):
        manager._capabilities = ClipboardCapabilities(supports_images=False)
        await manager.start_monitoring()
        assert manager._monitor_task is None

    @pytest.mark.asyncio
    async def test_monitor_double_start_is_noop(self, manager):
        manager._capabilities = ClipboardCapabilities(supports_images=True)
        await manager.start_monitoring()
        task = manager._monitor_task
        await manager.start_monitoring()
        assert manager._monitor_task is task
        await manager.stop_monitoring()

    @pytest.mark.asyncio
    async def test_callbacks_invoke_on_change(self, manager):
        manager._capabilities = ClipboardCapabilities(supports_images=True)
        manager.config['check_interval'] = 0.01
        received = []

        async def callback(data, checksum):
            received.append((data, checksum))

        manager.add_callback(callback)

        with patch.object(manager, 'get_image', new_callable=AsyncMock, return_value=b'CLIP'):
            await manager.start_monitoring()
            for _ in range(100):
                if received:
                    break
                await asyncio.sleep(0.01)
            await manager.stop_monitoring()

        assert received and received[0][0] == b'CLIP'

    @pytest.mark.asyncio
    async def test_remove_callback(self, manager):
        async def cb(data, checksum):
            pass
        manager.add_callback(cb)
        manager.remove_callback(cb)
        assert cb not in manager._callbacks


class TestCleanup:
    """Cleanup behavior."""

    @pytest.mark.asyncio
    async def test_cleanup_stops_monitor(self, manager):
        manager._capabilities = ClipboardCapabilities(supports_images=True)
        await manager.start_monitoring()
        await manager.cleanup()
        assert manager._monitor_task is None

    @pytest.mark.asyncio
    async def test_cleanup_clears_when_configured(self, manager):
        manager.config['clear_on_stop'] = True
        with patch.object(manager, 'clear', new_callable=AsyncMock) as mock_clear:
            await manager.cleanup()
        mock_clear.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_clear_linux_uses_available_tools(self, manager):
        manager._platform = Platform.LINUX
        seen = []

        async def fake_run(args, input_data=None, timeout=30.0, capture_stdout=True):
            seen.append(args[0])
            return (0, b'', b'')

        with patch('src.clipboard.manager.shutil.which', side_effect=lambda t: f'/bin/{t}' if t == 'wl-copy' else None), \
             patch('src.clipboard.manager.run_cmd', side_effect=fake_run):
            assert await manager.clear() is True
        assert seen == ['wl-copy']
