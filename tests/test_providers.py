"""
Tests for destination providers.

Covers clipboard sharing, application window exclusion/inference,
file-system dedupe + retention, wallpaper backend detection and command
construction, notification staging, and provider factory gating.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.types import (
    ActionStatus,
    ApplicationCapability,
    Destination,
    DestinationType,
    ImageInfo,
    InteractionMethod,
    Platform,
)
from src.discovery.providers import (
    ApplicationProvider,
    ClipboardProvider,
    FileSystemProvider,
    NotificationProvider,
    WallpaperProvider,
    create_providers,
)


@pytest.fixture
def image(tmp_path):
    path = tmp_path / 'src.png'
    path.write_bytes(b'\x89PNG\r\n\x1a\n-fake-image-data')
    return ImageInfo(
        path=path,
        format='png',
        size_bytes=path.stat().st_size,
        width=2,
        height=2,
        mime_type='image/png',
        data_url='data:image/png;base64,aGVsbG8=',
        checksum='abc123checksum',
    )


@pytest.fixture
def adapter():
    ad = MagicMock()
    ad.list_windows = AsyncMock(return_value=[])
    ad.focus_window = AsyncMock(return_value=True)
    ad.paste = AsyncMock(return_value=True)
    ad.show_notification = AsyncMock(return_value=True)
    ad.open_file = AsyncMock(return_value=True)
    ad.supports_drag_drop = False
    return ad


def make_window(wid='0x1', title='GIMP Image Window', wclass='gimp'):
    return {'id': wid, 'title': title, 'class': wclass, 'pid': 42, 'desktop': 0}


class TestClipboardProvider:
    """Clipboard provider behavior."""

    @pytest.mark.asyncio
    async def test_uses_shared_manager(self, image):
        shared = MagicMock()
        shared.capabilities = MagicMock(supports_images=True)
        shared.set_image = AsyncMock(return_value=True)

        provider = ClipboardProvider(shared)
        dest = (await provider.discover())[0]
        action = await provider.execute(dest, image, InteractionMethod.CLIPBOARD_PASTE)

        assert action.status == ActionStatus.SUCCESS
        shared.set_image.assert_awaited_once_with(image)

    @pytest.mark.asyncio
    async def test_failure_is_fatal(self, image):
        """Clipboard backend failure should not be retried with other methods."""
        shared = MagicMock()
        shared.capabilities = MagicMock(supports_images=False)
        shared.set_image = AsyncMock(return_value=False)

        provider = ClipboardProvider(shared)
        dest = (await provider.discover())[0]
        action = await provider.execute(dest, image, InteractionMethod.CLIPBOARD_PASTE)

        assert action.status == ActionStatus.FAILED
        assert action.metadata.get('fatal') is True

    @pytest.mark.asyncio
    async def test_discover_confidence_reflects_availability(self):
        shared = MagicMock()
        shared.capabilities = MagicMock(supports_images=False)
        provider = ClipboardProvider(shared)
        dest = (await provider.discover())[0]
        assert dest.confidence < 0.5


class TestApplicationProvider:
    """Application window targeting."""

    @pytest.mark.asyncio
    async def test_infers_editor_capabilities(self, adapter):
        adapter.list_windows = AsyncMock(return_value=[make_window(title='code - project')])
        provider = ApplicationProvider(adapter, {})
        dests = await provider.discover()
        assert len(dests) == 1
        assert ApplicationCapability.IMAGE_PASTE in dests[0].capabilities
        assert InteractionMethod.CLIPBOARD_PASTE in dests[0].preferred_methods

    @pytest.mark.asyncio
    async def test_excluded_apps_skipped(self, adapter):
        adapter.list_windows = AsyncMock(return_value=[make_window(title='Slack - General')])
        config = {'discovery': {'excluded_apps': ['slack']}}
        provider = ApplicationProvider(adapter, config)
        assert await provider.discover() == []

    @pytest.mark.asyncio
    async def test_excluded_window_titles_skipped(self, adapter):
        adapter.list_windows = AsyncMock(return_value=[
            make_window(title='Secret Document'),
            make_window(wid='0x2', title='Public Window'),
        ])
        config = {'discovery': {'excluded_windows': ['secret']}}
        provider = ApplicationProvider(adapter, config)
        dests = await provider.discover()
        assert len(dests) == 1
        assert dests[0].window_title == 'Public Window'

    @pytest.mark.asyncio
    async def test_protected_processes_never_targeted(self, adapter):
        adapter.list_windows = AsyncMock(return_value=[make_window(wclass='Xorg', title='Xorg')])
        config = {'safety': {'protected_processes': ['xorg']}}
        provider = ApplicationProvider(adapter, config)
        assert await provider.discover() == []

    @pytest.mark.asyncio
    async def test_preferred_apps_boost_confidence(self, adapter):
        adapter.list_windows = AsyncMock(return_value=[
            make_window(title='mysterious window abc'),
            make_window(wid='0x2', title='obsidian - notes'),
        ])
        config = {'discovery': {'preferred_apps': ['obsidian'], 'min_confidence': 0.0}}
        provider = ApplicationProvider(adapter, config)
        dests = {d.window_title: d for d in await provider.discover()}
        assert dests['obsidian - notes'].confidence > dests['mysterious window abc'].confidence

    @pytest.mark.asyncio
    async def test_min_confidence_filters(self, adapter):
        adapter.list_windows = AsyncMock(return_value=[make_window(title='some window')])
        config = {'discovery': {'min_confidence': 0.95}}
        provider = ApplicationProvider(adapter, config)
        assert await provider.discover() == []

    @pytest.mark.asyncio
    async def test_drag_drop_not_offered_without_adapter_support(self, adapter):
        adapter.supports_drag_drop = False
        adapter.list_windows = AsyncMock(return_value=[
            make_window(wclass='firefox', title='Mozilla Firefox')
        ])
        provider = ApplicationProvider(adapter, {})
        dests = await provider.discover()
        assert InteractionMethod.DRAG_AND_DROP not in dests[0].preferred_methods

    @pytest.mark.asyncio
    async def test_dead_window_is_fatal_failure(self, adapter, image):
        """Acting on a closed window must fail fast and mark it fatal for pruning."""
        adapter.list_windows = AsyncMock(return_value=[])  # window gone
        provider = ApplicationProvider(adapter, {})
        dest = Destination(
            id='app_0xdead',
            name='Gone',
            type=DestinationType.APPLICATION,
            window_id='0xdead',
            preferred_methods=[InteractionMethod.CLIPBOARD_PASTE],
        )
        action = await provider.execute(dest, image, InteractionMethod.CLIPBOARD_PASTE)
        assert action.status == ActionStatus.FAILED
        assert action.metadata.get('fatal') is True
        assert 'no longer exists' in action.error

    @pytest.mark.asyncio
    async def test_paste_uses_shared_clipboard(self, adapter, image):
        adapter.list_windows = AsyncMock(return_value=[make_window(wid='0x7')])
        shared = MagicMock()
        shared.set_image = AsyncMock(return_value=True)
        provider = ApplicationProvider(adapter, {}, clipboard_manager=shared)

        dest = Destination(
            id='app_0x7',
            name='Win',
            type=DestinationType.APPLICATION,
            window_id='0x7',
            preferred_methods=[InteractionMethod.CLIPBOARD_PASTE],
        )
        action = await provider.execute(dest, image, InteractionMethod.CLIPBOARD_PASTE)

        assert action.status == ActionStatus.SUCCESS
        shared.set_image.assert_awaited_once()
        adapter.focus_window.assert_awaited()
        adapter.paste.assert_awaited()

    @pytest.mark.asyncio
    async def test_file_write_opens_with_default_app(self, adapter, image):
        adapter.list_windows = AsyncMock(return_value=[make_window(wid='0x8')])
        provider = ApplicationProvider(adapter, {})

        dest = Destination(
            id='app_0x8',
            name='Win',
            type=DestinationType.APPLICATION,
            window_id='0x8',
            preferred_methods=[InteractionMethod.FILE_WRITE],
        )
        with patch('src.discovery.providers.asyncio.sleep', new_callable=AsyncMock):
            action = await provider.execute(dest, image, InteractionMethod.FILE_WRITE)

        assert action.status == ActionStatus.SUCCESS
        adapter.open_file.assert_awaited_once_with(
            adapter.open_file.call_args.args[0], ''
        )

    @pytest.mark.asyncio
    async def test_file_write_uses_preferred_viewer(self, adapter, image):
        adapter.list_windows = AsyncMock(return_value=[make_window(wid='0x9')])
        provider = ApplicationProvider(adapter, {'image': {'preferred_viewer': 'gimp'}})

        dest = Destination(
            id='app_0x9',
            name='Win',
            type=DestinationType.APPLICATION,
            window_id='0x9',
            preferred_methods=[InteractionMethod.FILE_WRITE],
        )
        with patch('src.discovery.providers.asyncio.sleep', new_callable=AsyncMock):
            action = await provider.execute(dest, image, InteractionMethod.FILE_WRITE)

        assert action.status == ActionStatus.SUCCESS
        adapter.open_file.assert_awaited_once()
        assert adapter.open_file.call_args.args[1] == 'gimp'

    @pytest.mark.asyncio
    async def test_file_write_legacy_adapter_signature(self, adapter, image):
        """Adapters whose open_file takes only a path must still work."""
        async def legacy_open(path):  # single-argument async signature
            return True

        adapter.open_file = legacy_open
        adapter.list_windows = AsyncMock(return_value=[make_window(wid='0xa')])
        provider = ApplicationProvider(adapter, {})

        dest = Destination(
            id='app_0xa',
            name='Win',
            type=DestinationType.APPLICATION,
            window_id='0xa',
            preferred_methods=[InteractionMethod.FILE_WRITE],
        )
        with patch('src.discovery.providers.asyncio.sleep', new_callable=AsyncMock):
            action = await provider.execute(dest, image, InteractionMethod.FILE_WRITE)

        assert action.status == ActionStatus.SUCCESS

    @pytest.mark.asyncio
    async def test_destinations_marked_dynamic(self, adapter):
        adapter.list_windows = AsyncMock(return_value=[make_window()])
        provider = ApplicationProvider(adapter, {})
        dests = await provider.discover()
        assert dests[0].metadata.get('dynamic') is True


class TestFileSystemProvider:
    """File system persistence with dedupe and retention."""

    @pytest.fixture
    def fs_provider(self, tmp_path):
        config = {
            'file_system': {
                'output_dir': str(tmp_path / 'out'),
                'skip_duplicates': True,
                'max_files': 3,
            }
        }
        return FileSystemProvider(config), tmp_path

    @pytest.mark.asyncio
    async def test_first_write_succeeds(self, fs_provider, image):
        provider, tmp_path = fs_provider
        dest = (await provider.discover())[0]
        action = await provider.execute(dest, image, InteractionMethod.FILE_WRITE)
        assert action.status == ActionStatus.SUCCESS
        assert Path(action.metadata['output_file']).exists()

    @pytest.mark.asyncio
    async def test_duplicate_skipped(self, fs_provider, image):
        provider, tmp_path = fs_provider
        dest = (await provider.discover())[0]
        first = await provider.execute(dest, image, InteractionMethod.FILE_WRITE)
        second = await provider.execute(dest, image, InteractionMethod.FILE_WRITE)
        assert first.status == ActionStatus.SUCCESS
        assert second.status == ActionStatus.SKIPPED
        files = list((tmp_path / 'out').glob('relentless_*'))
        assert len(files) == 1

    @pytest.mark.asyncio
    async def test_changed_image_written_again(self, fs_provider, image, tmp_path):
        provider, _ = fs_provider
        dest = (await provider.discover())[0]
        await provider.execute(dest, image, InteractionMethod.FILE_WRITE)

        image.checksum = 'different-checksum'
        action = await provider.execute(dest, image, InteractionMethod.FILE_WRITE)
        assert action.status == ActionStatus.SUCCESS

    @pytest.mark.asyncio
    async def test_dedupe_disabled(self, tmp_path, image):
        config = {'file_system': {'output_dir': str(tmp_path / 'out'), 'skip_duplicates': False}}
        provider = FileSystemProvider(config)
        dest = (await provider.discover())[0]
        a1 = await provider.execute(dest, image, InteractionMethod.FILE_WRITE)
        a2 = await provider.execute(dest, image, InteractionMethod.FILE_WRITE)
        assert a1.status == ActionStatus.SUCCESS
        assert a2.status == ActionStatus.SUCCESS

    @pytest.mark.asyncio
    async def test_retention_removes_oldest_generated_only(self, fs_provider, image, tmp_path):
        provider, _ = fs_provider
        out = tmp_path / 'out'
        out.mkdir(parents=True, exist_ok=True)

        # Pre-existing user file that must NEVER be deleted.
        user_file = out / 'important-photo.png'
        user_file.write_bytes(b'user data')

        dest = (await provider.discover())[0]
        dest.metadata['path'] = str(out)

        # Create 5 older generated files (beyond max_files=3).
        for i in range(5):
            old = out / f'relentless_{1000 + i}_aaa{i}.png'
            old.write_bytes(b'old')
            import os
            os.utime(old, (1000000 + i, 1000000 + i))

        action = await provider.execute(dest, image, InteractionMethod.FILE_WRITE)
        assert action.status == ActionStatus.SUCCESS

        generated = sorted(p.name for p in out.glob('relentless_*'))
        assert len(generated) == 3  # retention capped at max_files
        assert user_file.exists()  # user data preserved

    @pytest.mark.asyncio
    async def test_desktop_not_created_when_missing(self, tmp_path, image):
        """Discovery must not create stray Desktop/Pictures directories."""
        config = {'file_system': {'output_dir': str(tmp_path / 'out')}}
        provider = FileSystemProvider(config)
        with patch('src.discovery.providers.Path.home', return_value=tmp_path / 'fakehome'):
            dests = await provider.discover()
        ids = {d.id for d in dests}
        assert 'fs_output_dir' in ids
        assert 'fs_desktop' not in ids
        assert not (tmp_path / 'fakehome' / 'Desktop').exists()

    @pytest.mark.asyncio
    async def test_filename_collision_handling(self, fs_provider, image, tmp_path):
        provider, _ = fs_provider
        out = tmp_path / 'out'
        out.mkdir(parents=True, exist_ok=True)
        dest = (await provider.discover())[0]
        dest.metadata['path'] = str(out)

        # Freeze the timestamp so we can pre-create the exact colliding name.
        with patch('src.discovery.providers.time.time', return_value=1700000000.123):
            timestamp = 1700000000123
            colliding = out / f"relentless_{timestamp}_abc123ch.png"
            colliding.write_bytes(b'existing')

            action = await provider.execute(dest, image, InteractionMethod.FILE_WRITE)

        assert action.status == ActionStatus.SUCCESS
        assert action.metadata['output_file'] != str(colliding)
        assert Path(action.metadata['output_file']).read_bytes() == image.path.read_bytes()
        assert colliding.read_bytes() == b'existing'  # untouched


class TestWallpaperProvider:
    """Wallpaper destination backend detection and commands."""

    @pytest.mark.asyncio
    async def test_no_backend_no_destination(self, adapter):
        provider = WallpaperProvider(adapter, {})
        with patch('src.discovery.providers.get_current_platform', return_value=Platform.UNKNOWN):
            assert await provider.discover() == []

    @pytest.mark.asyncio
    async def test_linux_gsettings_backend(self, adapter):
        provider = WallpaperProvider(adapter, {})
        with patch('src.discovery.providers.get_current_platform', return_value=Platform.LINUX), \
             patch('src.discovery.providers.shutil.which',
                   side_effect=lambda t: f'/bin/{t}' if t in ('gsettings', 'gdbus') else None), \
             patch.dict('os.environ', {'XDG_CURRENT_DESKTOP': 'GNOME'}, clear=False):
            assert provider.detect_backend() == 'gsettings'
            dests = await provider.discover()
        assert len(dests) == 1
        assert dests[0].id == 'desktop_wallpaper'
        assert dests[0].type == DestinationType.WIDGET
        assert InteractionMethod.SET_WALLPAPER in dests[0].preferred_methods

    @pytest.mark.asyncio
    async def test_xfce_uses_xfconf_not_gsettings(self, adapter):
        """Regression: XFCE does not read the GNOME background schema."""
        provider = WallpaperProvider(adapter, {})
        with patch('src.discovery.providers.get_current_platform', return_value=Platform.LINUX), \
             patch('src.discovery.providers.shutil.which',
                   side_effect=lambda t: f'/bin/{t}' if t in ('gsettings', 'xfconf-query') else None), \
             patch.dict('os.environ', {'XDG_CURRENT_DESKTOP': 'XFCE'}, clear=False):
            assert provider.detect_backend() == 'xfconf'

    @pytest.mark.asyncio
    async def test_xfce_without_xfconf_falls_back(self, adapter):
        provider = WallpaperProvider(adapter, {})
        with patch('src.discovery.providers.get_current_platform', return_value=Platform.LINUX), \
             patch('src.discovery.providers.shutil.which',
                   side_effect=lambda t: f'/bin/{t}' if t in ('gsettings', 'feh') else None), \
             patch.dict('os.environ', {'XDG_CURRENT_DESKTOP': 'XFCE'}, clear=False):
            assert provider.detect_backend() == 'feh'

    @pytest.mark.asyncio
    async def test_gsettings_value_not_quoted(self, adapter, tmp_path, image):
        """Regression: the URI was passed with literal quotes, corrupting the value."""
        provider = WallpaperProvider(adapter, {'wallpaper': {'path': str(tmp_path)}})
        with patch('src.discovery.providers.get_current_platform', return_value=Platform.LINUX), \
             patch('src.discovery.providers.run_cmd', new_callable=AsyncMock,
                   return_value=(0, b'', b'')) as mock_run:
            ok = await provider._set_wallpaper_linux('gsettings', tmp_path / 'wallpaper.png')
        assert ok is True
        for call in mock_run.call_args_list:
            args = call.args[0]
            if 'set' in args:
                value = args[-1]
                assert not value.startswith("'"), f"value must not be quoted: {value}"
                assert value.startswith('file://')

    @pytest.mark.asyncio
    async def test_linux_feh_fallback(self, adapter):
        provider = WallpaperProvider(adapter, {})
        with patch('src.discovery.providers.get_current_platform', return_value=Platform.LINUX), \
             patch('src.discovery.providers.shutil.which',
                   side_effect=lambda t: '/bin/feh' if t == 'feh' else None), \
             patch.dict('os.environ', {'XDG_CURRENT_DESKTOP': 'i3'}, clear=False):
            assert provider.detect_backend() == 'feh'

    @pytest.mark.asyncio
    async def test_macos_backend(self, adapter):
        provider = WallpaperProvider(adapter, {})
        with patch('src.discovery.providers.get_current_platform', return_value=Platform.MACOS), \
             patch('src.discovery.providers.shutil.which',
                   side_effect=lambda t: '/usr/bin/osascript' if t == 'osascript' else None):
            assert provider.detect_backend() == 'osascript'

    @pytest.mark.asyncio
    async def test_windows_backend(self, adapter):
        provider = WallpaperProvider(adapter, {})
        with patch('src.discovery.providers.get_current_platform', return_value=Platform.WINDOWS), \
             patch('src.discovery.providers.shutil.which',
                   side_effect=lambda t: '/bin/powershell' if t == 'powershell' else None):
            assert provider.detect_backend() == 'powershell'

    @pytest.mark.asyncio
    async def test_execute_stages_and_sets(self, adapter, tmp_path, image):
        provider = WallpaperProvider(adapter, {'wallpaper': {'path': str(tmp_path / 'wp')}})
        provider._backend = 'feh'
        provider._detected = True

        with patch('src.discovery.providers.get_current_platform', return_value=Platform.LINUX), \
             patch('src.discovery.providers.run_cmd', new_callable=AsyncMock, return_value=(0, b'', b'')) as mock_run:
            dest = Destination(
                id='desktop_wallpaper', name='Wallpaper', type=DestinationType.WIDGET,
                preferred_methods=[InteractionMethod.SET_WALLPAPER],
            )
            action = await provider.execute(dest, image, InteractionMethod.SET_WALLPAPER)

        assert action.status == ActionStatus.SUCCESS
        staged = tmp_path / 'wp' / 'wallpaper.png'
        assert staged.exists()
        cmd = mock_run.call_args.args[0]
        assert cmd[0] == 'feh'
        assert '--bg-scale' in cmd

    @pytest.mark.asyncio
    async def test_execute_without_backend_is_fatal(self, adapter, image):
        provider = WallpaperProvider(adapter, {})
        provider._backend = None
        provider._detected = True
        dest = Destination(
            id='desktop_wallpaper', name='Wallpaper', type=DestinationType.WIDGET,
            preferred_methods=[InteractionMethod.SET_WALLPAPER],
        )
        action = await provider.execute(dest, image, InteractionMethod.SET_WALLPAPER)
        assert action.status == ActionStatus.FAILED
        assert action.metadata.get('fatal') is True

    @pytest.mark.asyncio
    async def test_macos_script_escapes_path(self, adapter, tmp_path, image):
        provider = WallpaperProvider(adapter, {'wallpaper': {'path': str(tmp_path)}})
        with patch('src.discovery.providers.get_current_platform', return_value=Platform.MACOS), \
             patch('src.discovery.providers.run_cmd', new_callable=AsyncMock, return_value=(0, b'', b'')) as mock_run:
            ok = await provider._set_wallpaper_macos(tmp_path / 'we"ird.png')
        assert ok is True
        script = mock_run.call_args.args[0][2]
        assert '\\"' in script  # quote escaped for AppleScript


class TestNotificationProvider:
    """Notification staging and cleanup."""

    @pytest.mark.asyncio
    async def test_execute_stages_and_removes_temp(self, adapter, image):
        provider = NotificationProvider(adapter, {})
        dest = Destination(
            id='desktop_notification', name='Notif', type=DestinationType.NOTIFICATION,
            preferred_methods=[InteractionMethod.CUSTOM],
        )
        action = await provider.execute(dest, image, InteractionMethod.CUSTOM)
        assert action.status == ActionStatus.SUCCESS
        adapter.show_notification.assert_awaited_once()
        # The staged temp file passed to the adapter must be cleaned up.
        staged_path = adapter.show_notification.call_args.args[2]
        assert not staged_path.exists()

    @pytest.mark.asyncio
    async def test_backend_failure_reported(self, adapter, image):
        adapter.show_notification = AsyncMock(return_value=False)
        provider = NotificationProvider(adapter, {})
        dest = Destination(
            id='desktop_notification', name='Notif', type=DestinationType.NOTIFICATION,
            preferred_methods=[InteractionMethod.CUSTOM],
        )
        action = await provider.execute(dest, image, InteractionMethod.CUSTOM)
        assert action.status == ActionStatus.FAILED


class TestProviderFactory:
    """create_providers gating and wiring."""

    def _browser_manager(self, initialized):
        bm = MagicMock()
        bm.is_initialized = initialized
        return bm

    def test_all_enabled(self, adapter):
        config = {'destinations': {
            'clipboard': True, 'applications': True, 'browser': True,
            'file_system': True, 'notifications': True, 'widgets': True,
        }}
        providers = create_providers(adapter, self._browser_manager(True), config,
                                     clipboard_manager=MagicMock())
        types = {p.destination_type for p in providers}
        assert types == {
            DestinationType.CLIPBOARD, DestinationType.APPLICATION,
            DestinationType.BROWSER, DestinationType.FILE_SYSTEM,
            DestinationType.NOTIFICATION, DestinationType.WIDGET,
        }

    def test_disabled_categories_excluded(self, adapter):
        config = {'destinations': {
            'clipboard': False, 'applications': False, 'browser': False,
            'file_system': False, 'notifications': False, 'widgets': False,
        }}
        providers = create_providers(adapter, self._browser_manager(True), config)
        assert providers == []

    def test_browser_requires_initialized_manager(self, adapter):
        config = {'destinations': {'browser': True, 'clipboard': False,
                                   'applications': False, 'file_system': False,
                                   'notifications': False, 'widgets': False}}
        providers = create_providers(adapter, self._browser_manager(False), config)
        assert providers == []

    def test_none_browser_manager_safe(self, adapter):
        config = {'destinations': {'browser': True, 'clipboard': False,
                                   'applications': False, 'file_system': False,
                                   'notifications': False, 'widgets': False}}
        providers = create_providers(adapter, None, config)
        assert providers == []

    def test_widgets_default_off(self, adapter):
        config = {'destinations': {'clipboard': False, 'applications': False,
                                   'browser': False, 'file_system': False,
                                   'notifications': False}}
        providers = create_providers(adapter, self._browser_manager(False), config)
        assert all(p.destination_type != DestinationType.WIDGET for p in providers)
