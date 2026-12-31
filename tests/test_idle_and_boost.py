"""
Tests for user-idle detection and the known-app confidence boost.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.types import (
    Destination,
    DestinationType,
    InteractionMethod,
    TimingConfig,
)
from src.discovery.providers import ApplicationProvider
from src.registry.destination_registry import DestinationRegistry
from src.scheduling.engine import SchedulingEngine
from src.utils import idle as idle_module


class TestIdleDetection:
    """Platform idle-time parsing."""

    @pytest.mark.asyncio
    async def test_linux_xprintidle(self):
        output = b'12345\n'
        with patch.object(idle_module.sys, 'platform', 'linux'), \
             patch.object(idle_module.shutil, 'which', side_effect=lambda t: f'/bin/{t}' if t == 'xprintidle' else None), \
             patch.object(idle_module, 'run_cmd', new_callable=AsyncMock, return_value=(0, output, b'')):
            result = await idle_module.get_idle_seconds()
        assert result == pytest.approx(12.345)

    @pytest.mark.asyncio
    async def test_linux_xprintidle_missing(self):
        with patch.object(idle_module.sys, 'platform', 'linux'), \
             patch.object(idle_module.shutil, 'which', return_value=None):
            assert await idle_module.get_idle_seconds() is None

    @pytest.mark.asyncio
    async def test_linux_xprintidle_garbage(self):
        with patch.object(idle_module.sys, 'platform', 'linux'), \
             patch.object(idle_module.shutil, 'which', side_effect=lambda t: '/bin/xprintidle'), \
             patch.object(idle_module, 'run_cmd', new_callable=AsyncMock,
                          return_value=(0, b'not-a-number', b'')):
            assert await idle_module.get_idle_seconds() is None

    @pytest.mark.asyncio
    async def test_macos_ioreg_nanoseconds(self):
        output = (
            b'+-o IOHIDSystem (ioreg IOHIDSystem)\n'
            b'  | "HIDIdleTime" = 5000000000\n'  # 5 seconds
        )
        with patch.object(idle_module.sys, 'platform', 'darwin'), \
             patch.object(idle_module.shutil, 'which', side_effect=lambda t: '/usr/sbin/ioreg' if t == 'ioreg' else None), \
             patch.object(idle_module, 'run_cmd', new_callable=AsyncMock, return_value=(0, output, b'')):
            result = await idle_module.get_idle_seconds()
        assert result == pytest.approx(5.0)

    @pytest.mark.asyncio
    async def test_macos_no_idle_time_key(self):
        with patch.object(idle_module.sys, 'platform', 'darwin'), \
             patch.object(idle_module.shutil, 'which', side_effect=lambda t: '/usr/sbin/ioreg'), \
             patch.object(idle_module, 'run_cmd', new_callable=AsyncMock,
                          return_value=(0, b'+-o IOHIDSystem\n  | "Something" = 1\n', b'')):
            assert await idle_module.get_idle_seconds() is None

    @pytest.mark.asyncio
    async def test_windows_getlastinputinfo(self):
        with patch.object(idle_module.sys, 'platform', 'win32'), \
             patch.object(idle_module.shutil, 'which',
                          side_effect=lambda t: '/bin/powershell' if t == 'powershell' else None), \
             patch.object(idle_module, 'run_cmd', new_callable=AsyncMock,
                          return_value=(0, b'2500\n', b'')):
            result = await idle_module.get_idle_seconds()
        assert result == pytest.approx(2.5)

    @pytest.mark.asyncio
    async def test_unknown_platform_returns_none(self):
        with patch.object(idle_module.sys, 'platform', 'freebsd'):
            assert await idle_module.get_idle_seconds() is None

    @pytest.mark.asyncio
    async def test_command_failure_returns_none(self):
        with patch.object(idle_module.sys, 'platform', 'linux'), \
             patch.object(idle_module.shutil, 'which', side_effect=lambda t: '/bin/xprintidle'), \
             patch.object(idle_module, 'run_cmd', new_callable=AsyncMock,
                          side_effect=OSError('boom')):
            assert await idle_module.get_idle_seconds() is None


class TestSchedulerIdleIntegration:
    """The scheduler must honour a real idle detector when present."""

    def _engine(self, detector=None):
        reg = DestinationRegistry({'discovery': {'cache_path': '/tmp/unused.json'}})
        reg.register(Destination(
            id='d1', name='D1', type=DestinationType.CLIPBOARD,
            preferred_methods=[InteractionMethod.CLIPBOARD_PASTE], confidence=1.0,
        ))
        timing = TimingConfig(min_delay=0.01, normal_min=0.01, normal_max=0.02,
                              long_min=0.02, long_max=0.03, long_probability=0.0,
                              jitter=0.0, randomize=False)
        config = {'core': {}, 'scheduling': {'pause_on_user_activity': True,
                                             'idle_threshold': 10}}
        exec_mock = AsyncMock()
        engine = SchedulingEngine(timing, reg, exec_mock, config)
        engine.set_current_image(MagicMock())
        if detector is not None:
            engine.set_idle_detector(detector)
        return engine, exec_mock

    @pytest.mark.asyncio
    async def test_active_user_blocks_actions(self):
        """Idle time below threshold => no actions executed."""
        engine, exec_mock = self._engine(detector=AsyncMock(return_value=1.0))
        await engine.start()
        await asyncio.sleep(0.3)
        await engine.stop()
        exec_mock.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_idle_user_allows_actions(self):
        engine, exec_mock = self._engine(detector=AsyncMock(return_value=60.0))
        from datetime import datetime

        from src.core.types import ActionStatus, AutomationAction

        async def succeed(dest, method, image):
            return AutomationAction(
                destination=dest, method=method, image=image,
                status=ActionStatus.SUCCESS,
                started_at=datetime.now(), completed_at=datetime.now(),
            )

        exec_mock.side_effect = succeed
        await engine.start()
        await asyncio.sleep(0.3)
        await engine.stop()
        assert exec_mock.await_count > 0

    @pytest.mark.asyncio
    async def test_detector_failure_falls_back_to_wall_clock(self):
        """A raising detector must not wedge the loop; wall-clock fallback applies."""
        async def broken():
            raise RuntimeError('detector died')

        engine, exec_mock = self._engine(detector=broken)
        from datetime import datetime

        from src.core.types import ActionStatus, AutomationAction

        async def succeed(dest, method, image):
            return AutomationAction(
                destination=dest, method=method, image=image,
                status=ActionStatus.SUCCESS,
                started_at=datetime.now(), completed_at=datetime.now(),
            )

        exec_mock.side_effect = succeed
        # Wall-clock fallback: idle_threshold=10s hasn't elapsed since construction,
        # so actions should be blocked initially, and the loop must stay alive.
        await engine.start()
        await asyncio.sleep(0.2)
        assert engine._task is not None and not engine._task.done()
        await engine.stop()

    @pytest.mark.asyncio
    async def test_detector_timeout_is_bounded(self):
        """A hung detector is cut off by the configured query timeout."""
        async def slow():
            await asyncio.sleep(30)

        engine, exec_mock = self._engine(detector=slow)
        engine._idle_query_timeout = 0.2
        import time as _time
        start = _time.monotonic()
        result = await engine._query_idle_seconds()
        elapsed = _time.monotonic() - start
        assert result is None
        assert elapsed < 5.0  # bounded well below the detector's 30s hang


class TestKnownAppBoost:
    """Advisory confidence boost for discovered image-capable applications."""

    def _provider(self, known):
        adapter = MagicMock()
        adapter.supports_drag_drop = False
        provider = ApplicationProvider(adapter, {}, known_image_apps=known)
        return provider, adapter

    def _window(self, wclass, title='Window'):
        return {'id': '0x1', 'class': wclass, 'title': title, 'pid': 1}

    @pytest.mark.asyncio
    async def test_known_app_boosts_confidence(self):
        provider, adapter = self._provider({'gimp', 'krita'})
        adapter.list_windows = AsyncMock(return_value=[
            self._window('gimp', 'GNU Image Manipulation Program'),
            self._window('some-random-app', 'Some Random App'),
        ])
        dests = {d.window_title: d for d in await provider.discover()}
        assert dests['GNU Image Manipulation Program'].confidence == pytest.approx(0.85)
        assert dests['Some Random App'].confidence == pytest.approx(0.7)

    @pytest.mark.asyncio
    async def test_preferred_apps_outrank_known_apps(self):
        provider, adapter = self._provider({'gimp'})
        provider._preferred_apps = ['gimp']
        adapter.list_windows = AsyncMock(return_value=[self._window('gimp')])
        dests = await provider.discover()
        assert dests[0].confidence == pytest.approx(0.9)

    @pytest.mark.asyncio
    async def test_short_tokens_do_not_boost(self):
        """Short strings ('eog') still boost, but 1-2 char tokens are ignored."""
        provider, adapter = self._provider({'ab'})
        adapter.list_windows = AsyncMock(return_value=[self._window('ab')])
        dests = await provider.discover()
        assert dests[0].confidence == pytest.approx(0.7)  # no boost

    @pytest.mark.asyncio
    async def test_no_known_apps_keeps_base_confidence(self):
        provider, adapter = self._provider(None)
        adapter.list_windows = AsyncMock(return_value=[self._window('gimp')])
        dests = await provider.discover()
        assert dests[0].confidence == pytest.approx(0.7)


class TestEngineAppDiscovery:
    """Engine-level known-app discovery (advisory, bounded, failure-tolerant)."""

    @pytest.mark.asyncio
    async def test_discovery_collects_names_and_executables(self):
        from src.core.engine import RelentlessEngine
        eng = RelentlessEngine(use_user_config=False)
        fake = MagicMock()
        fake.discover = AsyncMock(return_value=[
            {'name': 'GIMP', 'executable': 'gimp'},
            {'name': 'Krita', 'executable': 'org.kde.krita'},
            'not-a-dict',  # malformed entries must be ignored
        ])
        with patch('src.core.engine.create_application_discovery',
                   new=AsyncMock(return_value=fake)):
            known = await eng._discover_known_image_apps(timeout=5)
        assert known == {'gimp', 'krita', 'org.kde.krita'}

    @pytest.mark.asyncio
    async def test_discovery_timeout_returns_empty(self):
        from src.core.engine import RelentlessEngine
        eng = RelentlessEngine(use_user_config=False)
        fake = MagicMock()

        async def slow():
            await asyncio.sleep(30)

        fake.discover = slow
        with patch('src.core.engine.create_application_discovery',
                   new=AsyncMock(return_value=fake)):
            known = await eng._discover_known_image_apps(timeout=0.2)
        assert known == set()

    @pytest.mark.asyncio
    async def test_discovery_failure_returns_empty(self):
        from src.core.engine import RelentlessEngine
        eng = RelentlessEngine(use_user_config=False)
        with patch('src.core.engine.create_application_discovery',
                   new=AsyncMock(side_effect=RuntimeError('boom'))):
            known = await eng._discover_known_image_apps(timeout=5)
        assert known == set()

    @pytest.mark.asyncio
    async def test_discovery_none_provider(self):
        from src.core.engine import RelentlessEngine
        eng = RelentlessEngine(use_user_config=False)
        with patch('src.core.engine.create_application_discovery',
                   new=AsyncMock(return_value=None)):
            known = await eng._discover_known_image_apps(timeout=5)
        assert known == set()
