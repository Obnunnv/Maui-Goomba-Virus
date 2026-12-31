"""
Tests for the orchestration engine.

Covers initialization failures, override application, start/stop
semantics, emergency stop (including refusal to restart and shutdown
before start), session-stat synchronization, and cleanup robustness.
"""
from __future__ import annotations

import asyncio
import os
import signal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import src.config.manager as config_manager_module
from src.core.engine import RelentlessEngine
from src.core.types import (
    ActionStatus,
    AutomationAction,
    Destination,
    DestinationType,
    InteractionMethod,
)


@pytest.fixture(autouse=True)
def reset_global_config():
    """Ensure each test gets a fresh global config manager."""
    config_manager_module.reset_config_manager()
    yield
    config_manager_module.reset_config_manager()


@pytest.fixture
def image_file(tmp_path):
    """A real PNG (the image manager validates with Pillow)."""
    path = tmp_path / 'engine-test.png'
    from PIL import Image
    Image.new('RGB', (4, 4), (10, 200, 30)).save(path, 'PNG')
    return path


def make_config(tmp_path, image_file, **overrides):
    import yaml
    config = {
        'core': {
            'min_delay': 0.01, 'normal_delay_min': 0.01, 'normal_delay_max': 0.02,
            'long_delay_min': 0.02, 'long_delay_max': 0.03, 'long_delay_probability': 0.0,
            'max_actions_per_session': 0, 'dry_run': True, 'log_level': 'ERROR',
            'persist_logs': False, 'log_dir': str(tmp_path / 'logs'),
        },
        'image': {'source_path': str(image_file), 'copy_on_startup': False},
        'destinations': {
            'clipboard': True, 'applications': True, 'browser': False,
            'file_system': True, 'notifications': False, 'widgets': False,
        },
        'discovery': {'scan_interval': 0, 'cache_enabled': False,
                      'cache_path': str(tmp_path / 'cache.json')},
        'clipboard': {'monitor': False},
        'scheduling': {'pause_on_user_activity': False, 'randomize': False, 'jitter': 0.0},
    }
    # Apply test-specific overrides (shallow, top-level sections)
    for section, values in overrides.items():
        config.setdefault(section, {}).update(values)
    path = tmp_path / 'config.yaml'
    path.write_text(yaml.dump(config))
    return path


def mock_adapter():
    adapter = MagicMock()
    adapter.list_windows = AsyncMock(return_value=[])
    adapter.cleanup = AsyncMock()
    adapter.initialize = AsyncMock(return_value=True)
    return adapter


class TestInitialization:
    """Engine initialization."""

    @pytest.mark.asyncio
    async def test_initialize_success(self, tmp_path, image_file):
        config_path = make_config(tmp_path, image_file)
        engine = RelentlessEngine(config_path, use_user_config=False)
        with patch('src.core.engine.create_platform_adapter',
                   new_callable=AsyncMock, return_value=mock_adapter()), \
             patch('src.core.engine.create_browser_manager',
                   new_callable=AsyncMock, return_value=MagicMock(is_initialized=False)), \
             patch('src.core.engine.ClipboardManager') as mock_clip:
            mock_clip.return_value.initialize = AsyncMock(return_value=True)
            mock_clip.return_value.set_image = AsyncMock(return_value=True)
            mock_clip.return_value.capabilities = MagicMock(supports_images=True)
            assert await engine.initialize() is True

        assert engine.get_state().current_image is not None
        assert engine._registry is not None
        assert engine._scheduler is not None

    @pytest.mark.asyncio
    async def test_missing_image_fails(self, tmp_path):
        config_path = make_config(tmp_path, tmp_path / 'nonexistent.png')
        engine = RelentlessEngine(config_path, use_user_config=False)
        with patch('src.core.engine.create_platform_adapter',
                   new_callable=AsyncMock, return_value=mock_adapter()):
            assert await engine.initialize() is False
        assert engine.get_state().error

    @pytest.mark.asyncio
    async def test_invalid_config_fails(self, tmp_path, image_file):
        import yaml
        config_path = tmp_path / 'bad.yaml'
        config_path.write_text(yaml.dump({
            'core': {'min_delay': -5},  # invalid
            'image': {'source_path': str(image_file)},
        }))
        engine = RelentlessEngine(config_path, use_user_config=False)
        assert await engine.initialize() is False
        assert 'min_delay' in (engine.get_state().error or '')


class TestOverrides:
    """CLI-style overrides."""

    @pytest.mark.asyncio
    async def test_overrides_applied_before_initialize(self, tmp_path, image_file):
        config_path = make_config(tmp_path, image_file)
        engine = RelentlessEngine(config_path, use_user_config=False)
        engine.apply_overrides({'core': {'dry_run': True, 'max_actions_per_session': 7}})

        with patch('src.core.engine.create_platform_adapter',
                   new_callable=AsyncMock, return_value=mock_adapter()), \
             patch('src.core.engine.create_browser_manager',
                   new_callable=AsyncMock, return_value=MagicMock(is_initialized=False)), \
             patch('src.core.engine.ClipboardManager') as mock_clip:
            mock_clip.return_value.initialize = AsyncMock(return_value=True)
            mock_clip.return_value.capabilities = MagicMock(supports_images=True)
            assert await engine.initialize() is True

        # The scheduler must have been built with the overridden value.
        assert engine._scheduler._max_actions == 7

    @pytest.mark.asyncio
    async def test_overrides_merge_deeply(self, tmp_path, image_file):
        config_path = make_config(tmp_path, image_file)
        engine = RelentlessEngine(config_path, use_user_config=False)
        engine.apply_overrides({'core': {'dry_run': True}})
        engine.apply_overrides({'core': {'min_delay': 9.0}})
        assert engine._overrides['core']['dry_run'] is True
        assert engine._overrides['core']['min_delay'] == 9.0


class TestStartStop:
    """Start/stop lifecycle."""

    @pytest.fixture
    async def engine(self, tmp_path, image_file):
        config_path = make_config(tmp_path, image_file)
        eng = RelentlessEngine(config_path, use_user_config=False)
        with patch('src.core.engine.create_platform_adapter',
                   new_callable=AsyncMock, return_value=mock_adapter()), \
             patch('src.core.engine.create_browser_manager',
                   new_callable=AsyncMock, return_value=MagicMock(is_initialized=False)), \
             patch('src.core.engine.ClipboardManager') as mock_clip:
            mock_clip.return_value.initialize = AsyncMock(return_value=True)
            mock_clip.return_value.set_image = AsyncMock(return_value=True)
            mock_clip.return_value.capabilities = MagicMock(supports_images=True)
            assert await eng.initialize() is True
        return eng

    @pytest.mark.asyncio
    async def test_start_stop(self, engine):
        assert await engine.start() is True
        assert engine.get_state().running is True
        await engine.stop()
        assert engine.get_state().running is False

    @pytest.mark.asyncio
    async def test_stop_before_start_releases_waiters(self, engine):
        """Emergency stop before start must not leave wait_for_shutdown hanging."""
        waiter = asyncio.ensure_future(engine.wait_for_shutdown())
        await asyncio.sleep(0)
        await engine.stop()  # not running: should still set the shutdown event
        await asyncio.wait_for(waiter, timeout=1.0)

    @pytest.mark.asyncio
    async def test_double_stop_is_safe(self, engine):
        await engine.start()
        await engine.stop()
        await engine.stop()  # must not raise

    @pytest.mark.asyncio
    async def test_pause_resume(self, engine):
        await engine.start()
        await engine.pause()
        assert engine.get_state().paused is True
        await engine.resume()
        assert engine.get_state().paused is False
        await engine.stop()

    @pytest.mark.asyncio
    async def test_callbacks_fire(self, engine):
        events = []
        engine.register_callback('started', lambda e: events.append('started'))
        engine.register_callback('stopped', lambda e: events.append('stopped'))
        await engine.start()
        await engine.stop()
        assert events == ['started', 'stopped']

    @pytest.mark.asyncio
    async def test_async_callbacks_fire(self, engine):
        events = []

        async def cb(e):
            events.append('async')

        engine.register_callback('started', cb)
        await engine.start()
        await engine.stop()
        assert events == ['async']

    @pytest.mark.asyncio
    async def test_callback_exception_does_not_break_stop(self, engine):
        def bad_callback(e):
            raise RuntimeError('callback boom')

        engine.register_callback('stopped', bad_callback)
        await engine.start()
        await engine.stop()  # must not raise
        assert engine.get_state().running is False


class TestEmergencyStop:
    """Emergency stop semantics: immediate, irreversible without reset."""

    @pytest.fixture
    async def engine(self, tmp_path, image_file):
        config_path = make_config(tmp_path, image_file)
        eng = RelentlessEngine(config_path, use_user_config=False)
        with patch('src.core.engine.create_platform_adapter',
                   new_callable=AsyncMock, return_value=mock_adapter()), \
             patch('src.core.engine.create_browser_manager',
                   new_callable=AsyncMock, return_value=MagicMock(is_initialized=False)), \
             patch('src.core.engine.ClipboardManager') as mock_clip:
            mock_clip.return_value.initialize = AsyncMock(return_value=True)
            mock_clip.return_value.set_image = AsyncMock(return_value=True)
            mock_clip.return_value.capabilities = MagicMock(supports_images=True)
            assert await eng.initialize() is True
        return eng

    @pytest.mark.asyncio
    async def test_emergency_stop_blocks_restart(self, engine):
        await engine.start()
        await engine.emergency_stop()

        assert engine.get_state().emergency_stopped is True
        # Restart must be refused.
        assert await engine.start() is False
        assert engine.get_state().running is False

    @pytest.mark.asyncio
    async def test_emergency_stop_before_start(self, engine):
        waiter = asyncio.ensure_future(engine.wait_for_shutdown())
        await engine.emergency_stop()
        await asyncio.wait_for(waiter, timeout=1.0)
        assert await engine.start() is False

    @pytest.mark.asyncio
    async def test_reset_allows_restart(self, engine):
        await engine.emergency_stop()
        engine.reset_emergency_stop()
        assert engine.get_state().emergency_stopped is False
        assert await engine.start() is True
        await engine.stop()

    @pytest.mark.asyncio
    async def test_emergency_stop_signals_scheduler(self, engine):
        await engine.start()
        await engine.emergency_stop()
        assert engine._scheduler.emergency_stopped is True


class TestSessionStats:
    """Session statistics synchronization."""

    @pytest.mark.asyncio
    async def test_action_callback_updates_stats(self, engine_with_registry):
        eng, dest = engine_with_registry
        action = AutomationAction(
            destination=dest, method=InteractionMethod.FILE_WRITE,
            status=ActionStatus.SUCCESS,
        )
        eng._state.session_stats = None
        from src.core.types import SessionStats
        eng._state.session_stats = SessionStats()

        eng._on_action_completed(dest, action)

        stats = eng._state.session_stats
        assert stats.total_actions == 1
        assert stats.successful_actions == 1
        assert dest.id in stats.destinations_used

    @pytest.mark.asyncio
    async def test_failed_action_records_error(self, engine_with_registry):
        eng, dest = engine_with_registry
        from src.core.types import SessionStats
        eng._state.session_stats = SessionStats()

        action = AutomationAction(
            destination=dest, method=InteractionMethod.FILE_WRITE,
            status=ActionStatus.FAILED, error='boom',
        )
        eng._on_action_completed(dest, action)

        assert eng._state.session_stats.failed_actions == 1
        assert any('boom' in e for e in eng._state.session_stats.errors)

    @pytest.mark.asyncio
    async def test_scheduler_session_end_stops_engine(self, tmp_path, image_file):
        config_path = make_config(tmp_path, image_file, core={'max_actions_per_session': 1})
        eng = RelentlessEngine(config_path, use_user_config=False)
        with patch('src.core.engine.create_platform_adapter',
                   new_callable=AsyncMock, return_value=mock_adapter()), \
             patch('src.core.engine.create_browser_manager',
                   new_callable=AsyncMock, return_value=MagicMock(is_initialized=False)), \
             patch('src.core.engine.ClipboardManager') as mock_clip:
            mock_clip.return_value.initialize = AsyncMock(return_value=True)
            mock_clip.return_value.set_image = AsyncMock(return_value=True)
            mock_clip.return_value.capabilities = MagicMock(supports_images=True)
            assert await eng.initialize() is True

        # Wire the same callbacks the engine wires during initialize.
        assert eng._scheduler is not None

        await eng.start()
        # Wait for the session to end on its own (max actions reached).
        try:
            await asyncio.wait_for(eng.wait_for_shutdown(), timeout=15)
        except asyncio.TimeoutError:
            pytest.fail("Engine did not stop after max actions were reached")
        assert eng.get_state().running is False
        await eng.cleanup()


@pytest.fixture
async def engine_with_registry(tmp_path, image_file):
    config_path = make_config(tmp_path, image_file)
    eng = RelentlessEngine(config_path, use_user_config=False)
    with patch('src.core.engine.create_platform_adapter',
               new_callable=AsyncMock, return_value=mock_adapter()), \
         patch('src.core.engine.create_browser_manager',
               new_callable=AsyncMock, return_value=MagicMock(is_initialized=False)), \
         patch('src.core.engine.ClipboardManager') as mock_clip:
        mock_clip.return_value.initialize = AsyncMock(return_value=True)
        mock_clip.return_value.set_image = AsyncMock(return_value=True)
        mock_clip.return_value.capabilities = MagicMock(supports_images=True)
        assert await eng.initialize() is True
    dest = Destination(id='d1', name='D1', type=DestinationType.FILE_SYSTEM)
    return eng, dest


class TestDestinationManagement:
    """Exclusion / enable / disable APIs."""

    @pytest.mark.asyncio
    async def test_exclude_by_name(self, engine_with_registry):
        eng, _ = engine_with_registry
        eng._registry.register(Destination(id='app_1', name='Slack Workspace'))
        eng._registry.register(Destination(id='app_2', name='Text Editor'))

        matched = eng.exclude_destination_by_name('slack')
        assert matched == ['app_1']
        assert eng._registry.get('app_1').excluded is True
        assert eng._registry.get('app_2').excluded is False

    @pytest.mark.asyncio
    async def test_exclude_by_id(self, engine_with_registry):
        eng, _ = engine_with_registry
        eng._registry.register(Destination(id='fs_pictures', name='Pictures'))
        assert eng.exclude_destination('fs_pictures', 'test') is True
        assert eng.exclude_destination('missing', 'test') is False


class TestCleanup:
    """Cleanup robustness."""

    @pytest.mark.asyncio
    async def test_cleanup_survives_component_errors(self, tmp_path, image_file):
        config_path = make_config(tmp_path, image_file)
        eng = RelentlessEngine(config_path, use_user_config=False)

        adapter = mock_adapter()
        adapter.cleanup = AsyncMock(side_effect=RuntimeError('adapter boom'))
        browser = MagicMock()
        browser.cleanup = AsyncMock(side_effect=RuntimeError('browser boom'))
        clipboard = MagicMock()
        clipboard.initialize = AsyncMock(return_value=True)
        clipboard.set_image = AsyncMock(return_value=True)
        clipboard.capabilities = MagicMock(supports_images=True)
        clipboard.cleanup = AsyncMock(side_effect=RuntimeError('clipboard boom'))

        with patch('src.core.engine.create_platform_adapter',
                   new_callable=AsyncMock, return_value=adapter), \
             patch('src.core.engine.create_browser_manager',
                   new_callable=AsyncMock, return_value=browser), \
             patch('src.core.engine.ClipboardManager', return_value=clipboard):
            assert await eng.initialize() is True

        await eng.cleanup()  # must not raise
        assert eng.get_state().running is False

    @pytest.mark.asyncio
    async def test_cleanup_without_initialize(self):
        eng = RelentlessEngine(Path('/nonexistent/config.yaml'), use_user_config=False)
        await eng.cleanup()  # must not raise


class TestSignalShutdown:
    """SIGINT/SIGTERM must shut the engine down (interrupted runs)."""

    @pytest.fixture
    async def running_engine(self, tmp_path, image_file):
        config_path = make_config(tmp_path, image_file)
        eng = RelentlessEngine(config_path, use_user_config=False)
        with patch('src.core.engine.create_platform_adapter',
                   new_callable=AsyncMock, return_value=mock_adapter()), \
             patch('src.core.engine.create_browser_manager',
                   new_callable=AsyncMock, return_value=MagicMock(is_initialized=False)), \
             patch('src.core.engine.create_application_discovery',
                   new_callable=AsyncMock, return_value=None), \
             patch('src.core.engine.ClipboardManager') as mock_clip:
            mock_clip.return_value.initialize = AsyncMock(return_value=True)
            mock_clip.return_value.set_image = AsyncMock(return_value=True)
            mock_clip.return_value.capabilities = MagicMock(supports_images=True)
            assert await eng.initialize() is True
        await eng.start()
        return eng

    @pytest.mark.asyncio
    @pytest.mark.skipif(not hasattr(signal, 'SIGTERM'), reason='SIGTERM unavailable')
    async def test_sigterm_triggers_graceful_stop(self, running_engine):
        os.kill(os.getpid(), signal.SIGTERM)
        try:
            await asyncio.wait_for(running_engine.wait_for_shutdown(), timeout=5)
        except asyncio.TimeoutError:
            pytest.fail("SIGTERM did not trigger engine shutdown")
        assert running_engine.get_state().running is False
        await running_engine.cleanup()

    @pytest.mark.asyncio
    async def test_sigint_triggers_graceful_stop(self, running_engine):
        os.kill(os.getpid(), signal.SIGINT)
        try:
            await asyncio.wait_for(running_engine.wait_for_shutdown(), timeout=5)
        except asyncio.TimeoutError:
            pytest.fail("SIGINT did not trigger engine shutdown")
        assert running_engine.get_state().running is False
        await running_engine.cleanup()


class TestDiscoveryCrashIsolation:
    """A crashing provider must not take down discovery or the engine."""

    @pytest.mark.asyncio
    async def test_provider_exception_is_contained(self, tmp_path):
        from src.registry.destination_registry import DestinationDiscovery, DestinationRegistry

        class GoodProvider:
            destination_type = DestinationType.FILE_SYSTEM

            async def discover(self):
                return [Destination(id='good', name='Good', type=DestinationType.FILE_SYSTEM)]

        class BadProvider:
            destination_type = DestinationType.APPLICATION

            async def discover(self):
                raise RuntimeError('window enumeration exploded')

        registry = DestinationRegistry({'discovery': {'cache_path': str(tmp_path / 'c.json')}})
        discovery = DestinationDiscovery([BadProvider(), GoodProvider()], registry, {})

        count = await discovery.discover_all()

        assert count == 1
        assert registry.get('good') is not None

    @pytest.mark.asyncio
    async def test_provider_timeout_is_contained(self, tmp_path):
        from src.registry.destination_registry import DestinationDiscovery, DestinationRegistry

        class SlowProvider:
            destination_type = DestinationType.BROWSER

            async def discover(self):
                await asyncio.sleep(30)

        registry = DestinationRegistry({'discovery': {'cache_path': str(tmp_path / 'c.json')}})
        discovery = DestinationDiscovery(
            [SlowProvider()], registry, {'discovery': {'scan_timeout': 0.2}}
        )

        count = await discovery.discover_all()
        assert count == 0


class TestRecentActions:
    """Recent action reporting."""

    @pytest.mark.asyncio
    async def test_recent_actions_shape(self, engine_with_registry):
        eng, dest = engine_with_registry
        from datetime import datetime

        from src.scheduling.engine import ScheduledAction

        scheduled = ScheduledAction(
            destination=dest,
            method=InteractionMethod.FILE_WRITE,
            image=MagicMock(),
            scheduled_at=datetime.now(),
            action=AutomationAction(
                destination=dest, method=InteractionMethod.FILE_WRITE,
                status=ActionStatus.SUCCESS,
            ),
        )
        eng._scheduler._add_to_history(scheduled)

        actions = eng.get_recent_actions(5)
        assert len(actions) == 1
        assert actions[0]['status'] == 'success'
        assert actions[0]['destination'] == 'D1'

    @pytest.mark.asyncio
    async def test_recent_actions_none_destination(self, engine_with_registry):
        eng, _ = engine_with_registry
        from datetime import datetime

        from src.scheduling.engine import ScheduledAction

        scheduled = ScheduledAction(
            destination=None,  # type: ignore[arg-type]
            method=InteractionMethod.CUSTOM,
            image=MagicMock(),
            scheduled_at=datetime.now(),
        )
        eng._scheduler._add_to_history(scheduled)
        actions = eng.get_recent_actions(5)
        assert actions[0]['destination'] == 'unknown'
        assert actions[0]['status'] == 'unknown'
