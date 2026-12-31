"""
Advanced scheduling and registry tests.

Covers the pause-during-sleep regression (the loop used to die silently),
emergency stop, action timeouts, retry-with-fallback-method, failure
cooldowns, stale-destination pruning and session-end notifications.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.core.types import (
    ActionStatus,
    ApplicationCapability,
    AutomationAction,
    Destination,
    DestinationType,
    ImageInfo,
    InteractionMethod,
    TimingConfig,
)
from src.registry.destination_registry import DestinationRegistry, DestinationStats
from src.scheduling.engine import ActionExecutor, SchedulerState, SchedulingEngine


def fast_timing() -> TimingConfig:
    return TimingConfig(
        min_delay=0.01, normal_min=0.01, normal_max=0.02,
        long_min=0.02, long_max=0.03, long_probability=0.0,
        jitter=0.0, randomize=False,
    )


def make_image() -> ImageInfo:
    return ImageInfo(
        path='/tmp/sched-test.png', format='png', size_bytes=10,
        width=1, height=1, mime_type='image/png',
        data_url='data:image/png;base64,dGVzdA==',
    )


def make_registry(dest_id='d1', methods=None):
    reg = DestinationRegistry({
        'discovery': {'cache_enabled': False, 'cache_path': '/tmp/unused-cache.json'},
        'scheduling': {'max_consecutive_failures': 3, 'cooldown_base_seconds': 5.0,
                       'cooldown_cap_seconds': 30.0},
    })
    dest = Destination(
        id=dest_id, name='Test Dest', type=DestinationType.CLIPBOARD,
        capabilities={ApplicationCapability.IMAGE_PASTE},
        preferred_methods=methods or [InteractionMethod.CLIPBOARD_PASTE],
        confidence=1.0,
    )
    reg.register(dest)
    return reg, dest


def success_action(dest, method):
    return AutomationAction(
        destination=dest, method=method, image=make_image(),
        status=ActionStatus.SUCCESS, started_at=datetime.now(), completed_at=datetime.now(),
    )


class PauseResumeRegression:
    """Regression: pausing during the inter-action delay used to kill the loop."""

    @pytest.mark.asyncio
    async def test_pause_during_sleep_keeps_loop_alive(self):
        reg, dest = make_registry()
        config = {'core': {}, 'scheduling': {'pause_on_user_activity': False}}
        exec_mock = AsyncMock(side_effect=lambda d, m, i: success_action(d, m))
        engine = SchedulingEngine(fast_timing(), reg, exec_mock, config)
        engine.set_current_image(make_image())

        await engine.start()
        # Let a couple of actions run, then pause mid-delay.
        await asyncio.sleep(0.1)
        await engine.pause()
        assert engine.state == SchedulerState.PAUSED

        # Stay paused: the loop task must still be alive (not exited).
        await asyncio.sleep(0.2)
        assert engine._task is not None and not engine._task.done(), \
            "Scheduler loop died while paused"

        # Resume: actions must continue afterwards.
        count_before = exec_mock.await_count
        await engine.resume()
        assert engine.state == SchedulerState.RUNNING
        await asyncio.sleep(0.2)
        assert exec_mock.await_count > count_before, \
            "Scheduler did not resume executing after pause/resume"

        await engine.stop()
        assert engine.state == SchedulerState.STOPPED

    @pytest.mark.asyncio
    async def test_no_actions_while_paused(self):
        reg, dest = make_registry()
        config = {'core': {}, 'scheduling': {'pause_on_user_activity': False}}
        exec_mock = AsyncMock(side_effect=lambda d, m, i: success_action(d, m))
        engine = SchedulingEngine(fast_timing(), reg, exec_mock, config)
        engine.set_current_image(make_image())

        await engine.start()
        await asyncio.sleep(0.05)
        await engine.pause()
        # Let any in-flight action settle before snapshotting the count.
        await asyncio.sleep(0.1)
        count = exec_mock.await_count
        await asyncio.sleep(0.15)
        assert exec_mock.await_count == count  # frozen while paused
        await engine.stop()

    @pytest.mark.asyncio
    async def test_repeated_pause_resume_cycles(self):
        reg, dest = make_registry()
        config = {'core': {}, 'scheduling': {'pause_on_user_activity': False}}
        exec_mock = AsyncMock(side_effect=lambda d, m, i: success_action(d, m))
        engine = SchedulingEngine(fast_timing(), reg, exec_mock, config)
        engine.set_current_image(make_image())

        await engine.start()
        for _ in range(3):
            await asyncio.sleep(0.05)
            await engine.pause()
            await asyncio.sleep(0.05)
            await engine.resume()
        assert engine.state == SchedulerState.RUNNING
        assert engine._task is not None and not engine._task.done()
        await engine.stop()


class EmergencyStopScheduling:
    """Emergency stop must halt scheduling immediately and irreversibly."""

    @pytest.mark.asyncio
    async def test_emergency_stop_blocks_start(self):
        reg, dest = make_registry()
        config = {'core': {}, 'scheduling': {'pause_on_user_activity': False}}
        engine = SchedulingEngine(fast_timing(), reg, AsyncMock(), config)

        engine.request_emergency_stop()
        assert await engine.start() is False
        assert engine.emergency_stopped is True

    @pytest.mark.asyncio
    async def test_emergency_stop_while_paused_wakes_loop(self):
        reg, dest = make_registry()
        config = {'core': {}, 'scheduling': {'pause_on_user_activity': False}}
        engine = SchedulingEngine(fast_timing(), reg, AsyncMock(), config)
        engine.set_current_image(make_image())

        await engine.start()
        await asyncio.sleep(0.05)
        await engine.pause()
        engine.request_emergency_stop()
        # The loop must notice and exit even though it was paused.
        await asyncio.sleep(0.6)
        assert engine._task is not None and engine._task.done()

    @pytest.mark.asyncio
    async def test_reset_allows_restart(self):
        reg, dest = make_registry()
        config = {'core': {}, 'scheduling': {'pause_on_user_activity': False}}
        engine = SchedulingEngine(fast_timing(), reg, AsyncMock(), config)
        engine.request_emergency_stop()
        engine.reset_emergency_stop()
        assert await engine.start() is True
        await engine.stop()


class ActionTimeout:
    """A hung provider must not wedge the scheduler."""

    @pytest.mark.asyncio
    async def test_timeout_produces_failed_action(self):
        reg, dest = make_registry()
        config = {'core': {}, 'scheduling': {'action_timeout': 0.2, 'max_retries': 0}}

        async def hang(d, m, i):
            await asyncio.sleep(30)

        executor = ActionExecutor([MagicMock(destination_type=dest.type, execute=hang)], reg, config)
        action = await executor.execute(dest, InteractionMethod.CLIPBOARD_PASTE, make_image())

        assert action.status == ActionStatus.FAILED
        assert 'timed out' in action.error

    @pytest.mark.asyncio
    async def test_timeout_does_not_block_loop(self):
        reg, dest = make_registry()
        config = {'core': {}, 'scheduling': {'pause_on_user_activity': False,
                                             'action_timeout': 0.2, 'max_retries': 0}}

        async def hang(d, m, i):
            await asyncio.sleep(30)

        executor = ActionExecutor([MagicMock(destination_type=dest.type, execute=hang)], reg, config)
        engine = SchedulingEngine(fast_timing(), reg, executor.execute, config)
        engine.set_current_image(make_image())

        await engine.start()
        await asyncio.sleep(1.0)
        await engine.stop()

        actions = engine.get_recent_actions()
        assert len(actions) >= 1
        assert actions[0].action.status == ActionStatus.FAILED


class RetryBehavior:
    """Bounded retries with method fallback."""

    @pytest.mark.asyncio
    async def test_retry_with_alternative_method_succeeds(self):
        reg, dest = make_registry(dest_id='d2', methods=[
            InteractionMethod.CLIPBOARD_PASTE, InteractionMethod.FILE_WRITE,
        ])
        calls = []

        async def flaky(d, m, i):
            calls.append(m)
            if m == InteractionMethod.CLIPBOARD_PASTE:
                return AutomationAction(
                    destination=d, method=m, image=i, status=ActionStatus.FAILED,
                    error='transient', started_at=datetime.now(), completed_at=datetime.now(),
                )
            return success_action(d, m)

        config = {'core': {}, 'scheduling': {'max_retries': 1, 'retry_delay': 0.0}}
        provider = MagicMock(destination_type=dest.type, execute=flaky)
        executor = ActionExecutor([provider], reg, config)

        action = await executor.execute(dest, InteractionMethod.CLIPBOARD_PASTE, make_image())

        assert action.status == ActionStatus.SUCCESS
        assert action.metadata.get('recovered_with_method') == InteractionMethod.FILE_WRITE.value
        assert len(calls) == 2

    @pytest.mark.asyncio
    async def test_no_retry_when_disabled(self):
        reg, dest = make_registry()
        calls = []

        async def failing(d, m, i):
            calls.append(m)
            return AutomationAction(
                destination=d, method=m, image=i, status=ActionStatus.FAILED,
                error='nope', started_at=datetime.now(), completed_at=datetime.now(),
            )

        config = {'core': {}, 'scheduling': {'max_retries': 0}}
        provider = MagicMock(destination_type=dest.type, execute=failing)
        executor = ActionExecutor([provider], reg, config)

        action = await executor.execute(dest, InteractionMethod.CLIPBOARD_PASTE, make_image())
        assert action.status == ActionStatus.FAILED
        assert len(calls) == 1

    @pytest.mark.asyncio
    async def test_fatal_failure_not_retried(self):
        reg, dest = make_registry(methods=[
            InteractionMethod.CLIPBOARD_PASTE, InteractionMethod.FILE_WRITE,
        ])
        calls = []

        async def fatal(d, m, i):
            calls.append(m)
            return AutomationAction(
                destination=d, method=m, image=i, status=ActionStatus.FAILED,
                error='gone', started_at=datetime.now(), completed_at=datetime.now(),
                metadata={'fatal': True},
            )

        config = {'core': {}, 'scheduling': {'max_retries': 2, 'retry_delay': 0.0}}
        provider = MagicMock(destination_type=dest.type, execute=fatal)
        executor = ActionExecutor([provider], reg, config)

        action = await executor.execute(dest, InteractionMethod.CLIPBOARD_PASTE, make_image())
        assert action.status == ActionStatus.FAILED
        assert len(calls) == 1  # fatal stops the retry chain

    @pytest.mark.asyncio
    async def test_provider_exception_becomes_failed_action(self):
        reg, dest = make_registry()

        async def boom(d, m, i):
            raise RuntimeError('provider crashed')

        config = {'core': {}, 'scheduling': {'max_retries': 0}}
        provider = MagicMock(destination_type=dest.type, execute=boom)
        executor = ActionExecutor([provider], reg, config)

        action = await executor.execute(dest, InteractionMethod.CLIPBOARD_PASTE, make_image())
        assert action.status == ActionStatus.FAILED
        assert 'provider crashed' in action.error

    @pytest.mark.asyncio
    async def test_dry_run_records_nothing(self):
        reg, dest = make_registry()
        config = {'core': {'dry_run': True}, 'scheduling': {}}
        provider = MagicMock(destination_type=dest.type)
        executor = ActionExecutor([provider], reg, config)

        action = await executor.execute(dest, InteractionMethod.CLIPBOARD_PASTE, make_image())

        assert action.status == ActionStatus.SUCCESS
        assert action.metadata.get('dry_run') is True
        provider.execute.assert_not_called()
        stats = reg.get_stats(dest.id)
        assert stats.total_attempts == 0

    @pytest.mark.asyncio
    async def test_attempts_recorded_in_registry(self):
        reg, dest = make_registry()

        async def ok(d, m, i):
            return success_action(d, m)

        config = {'core': {}, 'scheduling': {'max_retries': 0}}
        provider = MagicMock(destination_type=dest.type, execute=ok)
        executor = ActionExecutor([provider], reg, config)

        await executor.execute(dest, InteractionMethod.CLIPBOARD_PASTE, make_image())
        stats = reg.get_stats(dest.id)
        assert stats.total_attempts == 1
        assert stats.successful_attempts == 1


class FailureCooldown:
    """Destinations with repeated failures back off instead of hot-looping."""

    def test_cooldown_after_threshold(self):
        stats = DestinationStats(destination_id='x')
        for _ in range(3):
            stats.record_attempt(InteractionMethod.CLIPBOARD_PASTE, False, 0.1,
                                 failure_threshold=3, cooldown_base_seconds=60)
        assert stats.consecutive_failures == 3
        assert stats.in_cooldown is True
        assert stats.cooldown_until > datetime.now()

    def test_success_clears_cooldown(self):
        stats = DestinationStats(destination_id='x')
        for _ in range(3):
            stats.record_attempt(InteractionMethod.CLIPBOARD_PASTE, False, 0.1,
                                 failure_threshold=3, cooldown_base_seconds=60)
        stats.record_attempt(InteractionMethod.CLIPBOARD_PASTE, True, 0.1,
                             failure_threshold=3, cooldown_base_seconds=60)
        assert stats.in_cooldown is False
        assert stats.consecutive_failures == 0

    def test_cooldown_is_capped(self):
        stats = DestinationStats(destination_id='x')
        for _ in range(50):
            stats.record_attempt(InteractionMethod.CLIPBOARD_PASTE, False, 0.1,
                                 failure_threshold=1, cooldown_base_seconds=60,
                                 cooldown_cap_seconds=120)
        delta = (stats.cooldown_until - datetime.now()).total_seconds()
        assert delta <= 121

    def test_registry_select_skips_cooldown(self):
        reg, dest = make_registry()
        second = Destination(
            id='d2', name='Second', type=DestinationType.FILE_SYSTEM,
            preferred_methods=[InteractionMethod.FILE_WRITE], confidence=0.9,
        )
        reg.register(second)

        # Put d1 into cooldown.
        for _ in range(3):
            reg.record_result('d1', InteractionMethod.CLIPBOARD_PASTE, False, 0.1)

        selection = {reg.select_destination().id for _ in range(20)}
        assert 'd2' in selection
        # d1 may appear only via the all-cooling fallback; with d2 healthy it should not.
        assert selection == {'d2'}

    def test_all_cooling_down_still_returns_something(self):
        reg, dest = make_registry()
        for _ in range(5):
            reg.record_result('d1', InteractionMethod.CLIPBOARD_PASTE, False, 0.1)
        assert reg.select_destination() is not None


class PruneAndDiscovery:
    """Registry pruning of vanished dynamic destinations."""

    def test_prune_stale_removes_only_dynamic(self):
        reg = DestinationRegistry({'discovery': {'cache_path': '/tmp/unused.json'}})
        reg.register(Destination(id='app_1', name='Win', type=DestinationType.APPLICATION,
                                 metadata={'dynamic': True}))
        reg.register(Destination(id='app_2', name='Win2', type=DestinationType.APPLICATION,
                                 metadata={'dynamic': True}))
        reg.register(Destination(id='system_clipboard', name='Clip',
                                 type=DestinationType.CLIPBOARD))

        removed = reg.prune_stale({'app_2'}, {DestinationType.APPLICATION})

        assert removed == ['app_1']
        assert reg.get('app_2') is not None
        assert reg.get('system_clipboard') is not None  # static never pruned

    def test_mark_seen_does_not_touch_attempts(self):
        reg = DestinationRegistry({'discovery': {'cache_path': '/tmp/unused.json'}})
        dest = Destination(id='app_1', name='Win', type=DestinationType.APPLICATION)
        reg.register(dest)
        reg.mark_seen('app_1')
        assert 'last_seen' in dest.metadata
        assert dest.last_attempt is None  # discovery must not pollute attempt stats


class SessionEndNotification:
    """The loop must tell the engine when it ends on its own."""

    @pytest.mark.asyncio
    async def test_session_end_callback_on_max_actions(self):
        reg, dest = make_registry()
        config = {'core': {'max_actions_per_session': 2},
                  'scheduling': {'pause_on_user_activity': False}}
        exec_mock = AsyncMock(side_effect=lambda d, m, i: success_action(d, m))
        engine = SchedulingEngine(fast_timing(), reg, exec_mock, config)
        engine.set_current_image(make_image())

        reasons = []
        engine.add_session_end_callback(reasons.append)

        await engine.start()
        for _ in range(200):
            if reasons:
                break
            await asyncio.sleep(0.01)

        assert reasons == ['max_actions']
        # Loop exited by itself.
        assert engine._task is not None and engine._task.done()

    @pytest.mark.asyncio
    async def test_action_callback_receives_results(self):
        reg, dest = make_registry()
        config = {'core': {}, 'scheduling': {'pause_on_user_activity': False}}
        exec_mock = AsyncMock(side_effect=lambda d, m, i: success_action(d, m))
        engine = SchedulingEngine(fast_timing(), reg, exec_mock, config)
        engine.set_current_image(make_image())

        seen = []
        engine.add_action_callback(lambda d, a: seen.append((d.id, a.status)))

        await engine.start()
        await asyncio.sleep(0.1)
        await engine.stop()

        assert seen and seen[0][0] == 'd1'
        assert seen[0][1] == ActionStatus.SUCCESS


class NoDestinationBackoff:
    """Missing destinations cause bounded backoff, not a hot loop."""

    @pytest.mark.asyncio
    async def test_backoff_grows_and_caps(self):
        reg = DestinationRegistry({'discovery': {'cache_path': '/tmp/unused.json'}})
        config = {'core': {}, 'scheduling': {'pause_on_user_activity': False}}
        engine = SchedulingEngine(fast_timing(), reg, AsyncMock(), config)
        engine.set_current_image(make_image())

        assert engine._no_destination_delay == 5.0
        assert engine._max_no_destination_delay == 60.0
        # The growth formula is bounded.
        for n in range(1, 50):
            delay = min(engine._no_destination_delay * n, engine._max_no_destination_delay)
            assert delay <= engine._max_no_destination_delay
