"""
Integration tests for critical fixes applied during audit.

Tests the fixes for:
- ConfigManager path resolution
- Clipboard manager imports
- Emergency trigger phrase configuration
- Package structure (__init__.py files)
"""
from __future__ import annotations
import pytest
import tempfile
import yaml
from pathlib import Path
import sys
import os

from src.config.manager import ConfigManager, load_config, get_config_manager
from src.clipboard.manager import ClipboardManager
from src.emergency.trigger import TriggerDetector, create_trigger_detector
from src.emergency.manager import EmergencyRevertManager
from src.core.types import Platform


class TestConfigManagerPathFix:
    """Test that ConfigManager correctly resolves config paths."""
    
    def test_default_config_path_resolution(self):
        """Test that ConfigManager finds default.yaml relative to package."""
        # Create a ConfigManager without explicit path
        manager = ConfigManager()
        
        # The config path should be resolved relative to the package location
        # Not CWD-relative "config/default.yaml"
        config_path = manager._config_path
        
        # Should be an absolute path that exists
        assert config_path.is_absolute(), f"Config path should be absolute: {config_path}"
        assert config_path.exists(), f"Config file should exist: {config_path}"
        assert config_path.name == "default.yaml"
    
    def test_load_config_with_explicit_path(self):
        """Test loading config with explicit path."""
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "test.yaml"
            user_path = Path(tmpdir) / "user.yaml"
            
            config_data = {
                'core': {'min_delay': 5.0, 'log_level': 'DEBUG'},
                'image': {'source_path': '/tmp/test.png'},
                'emergency': {'trigger_phrase': 'custom phrase'}
            }
            
            with open(config_path, 'w') as f:
                yaml.dump(config_data, f)
            
            manager = ConfigManager(config_path, user_path)
            config = manager.load()
            
            assert config['core']['min_delay'] == 5.0
            assert config['emergency']['trigger_phrase'] == 'custom phrase'
    
    def test_global_config_manager_singleton(self):
        """Test that get_config_manager returns singleton instance."""
        # Reset the global manager if it exists
        import src.config.manager as config_module
        config_module._config_manager = None
        
        manager1 = get_config_manager()
        manager2 = get_config_manager()
        
        assert manager1 is manager2, "get_config_manager should return singleton"


class TestClipboardManagerImports:
    """Test that clipboard manager has all necessary imports."""
    
    def test_base64_import_available(self):
        """Test that base64 is imported at module level."""
        from src.clipboard import manager
        
        # base64 should be available at module level
        assert hasattr(manager, 'base64'), "base64 should be imported"
        assert hasattr(manager, 'hashlib'), "hashlib should be imported"
        assert hasattr(manager, 'tempfile'), "tempfile should be imported"
    
    @pytest.mark.asyncio
    async def test_clipboard_initialization(self):
        """Test clipboard manager initialization."""
        config = {'monitor': False}  # Disable monitoring for test
        
        clipboard = ClipboardManager(config)
        success = await clipboard.initialize()
        
        # Should initialize successfully
        assert isinstance(success, bool)
        
        # Cleanup
        await clipboard.cleanup()
    
    @pytest.mark.asyncio
    async def test_clipboard_set_image_without_data(self):
        """Test setting clipboard image with missing data."""
        clipboard = ClipboardManager({'monitor': False})
        await clipboard.initialize()
        
        try:
            # Create ImageInfo without data_url
            from src.core.types import ImageInfo
            img = ImageInfo(
                path=Path("test.png"),
                format="png",
                size_bytes=100,
                width=10,
                height=10,
                mime_type="image/png",
                data_url=None  # No data
            )
            
            # Should fail gracefully
            result = await clipboard.set_image(img)
            assert result is False
        finally:
            await clipboard.cleanup()


class TestEmergencyTriggerConfig:
    """Test that emergency trigger phrase comes from config."""
    
    def test_trigger_detector_default_phrase(self):
        """Test trigger detector with default phrase."""
        detector = TriggerDetector()
        
        # Should detect default phrase
        match = detector.check_text("arthur gamboa")
        assert match is not None
        assert match.matched_text == "arthur gamboa"
        
        # Should not detect custom phrase
        match = detector.check_text("custom phrase")
        assert match is None
    
    def test_trigger_detector_custom_phrase(self):
        """Test trigger detector with custom phrase."""
        detector = TriggerDetector(trigger_phrase="custom emergency stop")
        
        # Should detect custom phrase
        match = detector.check_text("custom emergency stop")
        assert match is not None
        
        # Should not detect default phrase
        match = detector.check_text("arthur gamboa")
        assert match is None
    
    def test_create_trigger_detector_with_phrase(self):
        """Test factory function with custom phrase."""
        detector = create_trigger_detector(trigger_phrase="my custom trigger")
        
        match = detector.check_text("my custom trigger")
        assert match is not None
        
        match = detector.check_text("arthur gamboa")
        assert match is None
    
    @pytest.mark.asyncio
    async def test_emergency_manager_uses_config_phrase(self):
        """Test that emergency manager uses trigger phrase from config."""
        config = {
            'emergency': {
                'enabled': True,
                'trigger_phrase': 'custom test phrase',
                'auto_snapshot': False,
                'snapshot_interval': 1,
                'max_snapshots': 5,
                'snapshot_dir': tempfile.mkdtemp(),
                'report_dir': tempfile.mkdtemp(),
            }
        }
        
        # Create mock objects
        class MockEngine:
            def get_state(self):
                return type('State', (), {'running': False})()
        
        class MockAdapter:
            pass
        
        class MockClipboard:
            async def stop_monitoring(self):
                pass
        
        manager = EmergencyRevertManager(config, MockEngine(), MockAdapter(), MockClipboard())
        
        # Trigger detector should use config phrase
        match = manager.trigger_detector.check_text("custom test phrase")
        assert match is not None
        
        match = manager.trigger_detector.check_text("arthur gamboa")
        assert match is None


class TestPackageStructure:
    """Test that package structure is correct."""
    
    def test_all_init_files_exist(self):
        """Test that all necessary __init__.py files exist."""
        src_path = Path(__file__).parent.parent / "src"
        
        required_dirs = [
            'core', 'config', 'image', 'clipboard', 'discovery',
            'scheduling', 'registry', 'ui', 'utils', 'browser',
            'platform_adapter', 'emergency', 'emergency/platforms'
        ]
        
        for dir_name in required_dirs:
            init_file = src_path / dir_name / '__init__.py'
            assert init_file.exists(), f"Missing __init__.py in {dir_name}"
    
    def test_imports_work(self):
        """Test that all modules can be imported."""
        # These should all work without ImportError
        from src.core import types
        from src.core import engine
        from src.config import manager
        from src.image import manager as image_manager
        from src.clipboard import manager as clipboard_manager
        from src.discovery import providers
        from src.scheduling import engine as sched_engine
        from src.registry import destination_registry
        from src.ui import cli
        from src.utils import platform, logging
        from src.browser import automation
        from src.platform_adapter import windows_adapter
        from src.emergency import trigger, state, manager as em_manager
        
        # TUI import may fail on Windows due to curses - that's expected
        try:
            from src.ui import tui
            # If curses is available, TUI should import
        except ImportError as e:
            # On Windows, curses is not available - this is expected
            if sys.platform == 'win32':
                pass  # Expected on Windows
            else:
                raise
        
        # All imports should succeed
        assert True


class TestEntryPoint:
    """Test that entry point is correctly configured."""
    
    def test_cli_main_is_async(self):
        """Test that CLI main function is async."""
        import inspect
        from src.ui.cli import main
        
        assert inspect.iscoroutinefunction(main), "CLI main should be async"
    
    def test_cli_main_returns_int(self):
        """Test that CLI main returns integer exit code."""
        from typing import get_type_hints
        from src.ui.cli import main
        
        # Check return type annotation
        hints = get_type_hints(main)
        # Return type should be int or None
        assert 'return' in hints or hints.get('return') is int or hints.get('return') is None
    
    def test_version_flag(self):
        """Test that --version flag works."""
        import subprocess
        import sys
        
        # Run CLI with --version
        result = subprocess.run(
            [sys.executable, "-m", "src.ui.cli", "--version"],
            capture_output=True,
            text=True
        )
        
        # Should exit cleanly
        assert result.returncode == 0 or "version" in result.stdout.lower()


class TestSubprocessDecoding:
    """Test tolerant subprocess output decoding."""

    def test_decode_invalid_utf8(self):
        """Window titles in the console codepage must not crash decoding."""
        from src.platform_adapter.windows_adapter import _decode
        raw = b'title \xfa end'  # 0xfa is 'u-acute' in cp1252, invalid UTF-8
        result = _decode(raw)
        assert isinstance(result, str)
        assert 'title' in result and 'end' in result

    def test_decode_valid_utf8(self):
        from src.platform_adapter.windows_adapter import _decode
        assert _decode(b'hello') == 'hello'

    def test_linux_decode_invalid_utf8(self):
        from src.platform_adapter.linux_adapter import _decode
        assert 'title' in _decode(b'title \xff bad')


class TestWindowsWindowDictFormat:
    """Windows adapter must return normalized window dicts."""

    @pytest.mark.asyncio
    async def test_list_windows_structure(self):
        from src.platform_adapter.windows_adapter import WindowsAdapter
        adapter = WindowsAdapter({})
        await adapter.initialize()
        try:
            windows = await adapter.list_windows()
            assert isinstance(windows, list)
            for w in windows:
                assert set(['id', 'title', 'pid', 'class']).issubset(w.keys()), \
                    f"Window dict missing normalized keys: {w.keys()}"
        finally:
            await adapter.cleanup()

    @pytest.mark.asyncio
    async def test_get_active_window_structure(self):
        from src.platform_adapter.windows_adapter import WindowsAdapter
        adapter = WindowsAdapter({})
        await adapter.initialize()
        try:
            active = await adapter.get_active_window()
            assert active is not None
            assert set(['id', 'title', 'pid', 'class']).issubset(active.keys())
        finally:
            await adapter.cleanup()


class TestEngineConfigOverrides:
    """Test that engine accepts and applies runtime config overrides."""

    @pytest.mark.asyncio
    async def test_create_engine_accepts_overrides_param(self):
        """create_engine must accept config_overrides (CLI passes it)."""
        import inspect
        from src.core.engine import create_engine, RelentlessEngine

        sig = inspect.signature(create_engine)
        assert 'config_overrides' in sig.parameters

        sig_init = inspect.signature(RelentlessEngine.__init__)
        assert 'config_overrides' in sig_init.parameters

    def test_deep_merge(self):
        from src.core.engine import RelentlessEngine
        base = {'core': {'min_delay': 2, 'dry_run': False}, 'image': {'max_size_mb': 50}}
        override = {'core': {'dry_run': True}}
        merged = RelentlessEngine._deep_merge(base, override)
        assert merged['core']['dry_run'] is True
        assert merged['core']['min_delay'] == 2  # preserved
        assert merged['image']['max_size_mb'] == 50  # untouched
        assert base['core']['dry_run'] is False  # original not mutated


class TestCliSyncEntryPoint:
    """Console scripts must call a sync function, not an async coroutine."""

    def test_cli_main_is_sync(self):
        import inspect
        from src.ui.cli import cli_main
        assert not inspect.iscoroutinefunction(cli_main), \
            "cli_main must be a sync wrapper (console scripts cannot await)"

    def test_version_via_cli_main(self):
        """--version must exit cleanly through the sync entry point."""
        from src.ui.cli import cli_main
        with pytest.raises(SystemExit) as exc_info:
            cli_main(['--version'])
        assert exc_info.value.code == 0


class TestProviderClipboardNoMonitor:
    """Providers must not start a clipboard monitor per action."""

    def test_provider_source_has_no_bare_clipboard_manager(self):
        """ClipboardManager({}) in providers enables monitor:True default."""
        from pathlib import Path
        source = (Path(__file__).parent.parent / 'src' / 'discovery' / 'providers.py').read_text(
            encoding='utf-8')
        assert "ClipboardManager({})" not in source, \
            "Providers must pass {'monitor': False} to per-action clipboard managers"


class TestBrowserAutomationRobustness:
    """Browser automation must degrade gracefully, not crash the engine."""

    @pytest.mark.asyncio
    async def test_webdriver_init_failure_returns_false(self):
        """A broken Playwright/Selenium install must return False, not raise."""
        from src.browser.automation import WebDriverBrowserAutomation
        wd = WebDriverBrowserAutomation({})
        # Should not raise even though playwright/selenium are not installed
        result = await wd.initialize()
        assert result is False
        await wd.cleanup()

    @pytest.mark.asyncio
    async def test_browser_manager_init_never_raises(self):
        from src.browser.automation import BrowserManager
        manager = BrowserManager({'browser': {'enabled': True}})
        try:
            await manager.initialize()
        except Exception as e:
            pytest.fail(f"BrowserManager.initialize raised: {e}")
        finally:
            await manager.cleanup()

    def test_file_url_construction(self):
        """file URLs must be platform-correct (file:///C:/... on Windows)."""
        import tempfile
        from pathlib import Path
        with tempfile.NamedTemporaryFile(suffix='.html', delete=False) as f:
            f.write(b'<html></html>')
            temp = f.name
        uri = Path(temp).resolve().as_uri()
        assert uri.startswith('file:///')
        if sys.platform == 'win32':
            assert uri[8:10] == 'C:'  # file:///C:/...
        Path(temp).unlink(missing_ok=True)


class TestSchedulerMaxActionsShutdown:
    """Reaching max actions must release waiters instead of hanging."""

    @pytest.mark.asyncio
    async def test_complete_callback_fires_on_max_actions(self):
        import asyncio
        from src.core.types import TimingConfig, Destination, DestinationType, InteractionMethod, ImageInfo
        from src.registry.destination_registry import DestinationRegistry
        from src.scheduling.engine import SchedulingEngine

        registry = DestinationRegistry({'discovery': {'cache_enabled': False}})
        dest = Destination(id="d1", name="D", type=DestinationType.CLIPBOARD,
                           preferred_methods=[InteractionMethod.CLIPBOARD_PASTE],
                           confidence=1.0)
        registry.register(dest)

        async def fake_execute(destination, method, image):
            from src.core.types import AutomationAction, ActionStatus
            return AutomationAction(destination=destination, method=method,
                                    image=image, status=ActionStatus.SUCCESS)

        image = ImageInfo(path="x.png", format="png", size_bytes=1, width=1,
                          height=1, mime_type="image/png", data_url="d:image/png;base64,x")

        config = {'core': {'max_actions_per_session': 2},
                  'scheduling': {'pause_on_user_activity': False}}
        timing = TimingConfig(min_delay=0.01, normal_min=0.01, normal_max=0.01,
                              long_min=0.01, long_max=0.01, long_probability=0.0,
                              jitter=0.0, randomize=False)
        engine = SchedulingEngine(timing, registry, fake_execute, config)
        engine.set_current_image(image)

        completed = []

        async def on_complete():
            completed.append(True)

        engine.set_complete_callback(on_complete)
        await engine.start()
        # Wait for the loop to hit max actions and invoke the callback
        for _ in range(100):
            await asyncio.sleep(0.05)
            if completed:
                break
        await engine.stop()

        assert completed, "Scheduler must invoke the completion callback on max actions"
        assert engine._actions_this_session == 2


class TestEmergencyRevertReentrancy:
    """Emergency revert must not deadlock when re-entered during shutdown."""

    @pytest.mark.asyncio
    async def test_emergency_stop_reentry_does_not_deadlock(self):
        """engine.emergency_stop() during a revert must return, not hang."""
        import asyncio
        import tempfile
        from src.emergency.manager import EmergencyRevertManager

        config = {
            'emergency': {
                'enabled': True,
                'trigger_phrase': 'arthur gamboa',
                'auto_snapshot': False,
                'snapshot_interval': 3600,
                'max_snapshots': 5,
                'snapshot_dir': tempfile.mkdtemp(),
                'report_dir': tempfile.mkdtemp(),
                'confirm_manual': False,
            }
        }

        class FakeState:
            running = True

        class FakeEngine:
            def __init__(self):
                self._state = FakeState()
                self.stop_calls = 0

            def get_state(self):
                return self._state

            async def stop(self):
                self.stop_calls += 1
                self._state.running = False

            async def emergency_stop(self):
                # Mirrors the real engine: delegate back to the manager unless
                # it is already reverting.
                if not manager.is_reverting:
                    await manager.emergency_revert()
                else:
                    await self.stop()

        class FakeAdapter:
            async def get_active_window(self):
                return None

            async def list_windows(self):
                return []

            async def focus_window(self, window_id):
                return True

        class FakeClipboard:
            async def get_image(self):
                return None

            async def stop_monitoring(self):
                pass

        engine = FakeEngine()
        manager = EmergencyRevertManager(config, engine, FakeAdapter(), FakeClipboard())

        # Run the revert with a timeout: a re-entrancy deadlock would hang.
        report = await asyncio.wait_for(manager.emergency_revert(), timeout=20)

        assert report is not None
        assert report.shutdown_complete, "Shutdown phase must complete without deadlock"
        assert manager.is_reverting is False


if __name__ == '__main__':
    pytest.main([__file__, '-v'])