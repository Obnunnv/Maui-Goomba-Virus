"""
Tests for TUI infrastructure.

The curses interface itself is not unit-tested (it requires a terminal),
but the EngineHost thread/loop mechanics it depends on are: coroutines
must be schedulable on the dedicated engine loop from the UI thread,
and shutdown must not hang.
"""
from __future__ import annotations

import asyncio
import threading

import pytest

from src.ui.tui import EngineHost, _run_loop_forever


class TestEngineHost:
    """EngineHost event-loop-thread management."""

    def test_loop_thread_starts_and_stops(self):
        host = EngineHost()

        # Start without an engine by monkeypatching RelentlessEngine creation.
        with pytest.MonkeyPatch.context() as mp:
            class FakeEngine:
                def __init__(self, *args, **kwargs):
                    pass

                def apply_overrides(self, overrides):
                    pass

                async def initialize(self):
                    return True

                def get_state(self):
                    return None

            mp.setattr('src.ui.tui.RelentlessEngine', FakeEngine)
            assert host.start(use_user_config=False) is True

        assert host._loop is not None
        assert host._thread is not None
        assert host._thread.is_alive()

        host.stop_loop()
        assert host._loop is None or not host._loop.is_running()

    def test_submit_executes_on_engine_loop(self):
        host = EngineHost()
        with pytest.MonkeyPatch.context() as mp:
            class FakeEngine:
                def __init__(self, *args, **kwargs):
                    pass

                def apply_overrides(self, overrides):
                    pass

                async def initialize(self):
                    return True

            mp.setattr('src.ui.tui.RelentlessEngine', FakeEngine)
            host.start(use_user_config=False)

        try:
            loop = host._loop
            assert loop is not None

            async def worker():
                await asyncio.sleep(0)
                return 'done'

            result = host.submit(worker, timeout=5)
            assert result == 'done'

            # Confirm the coroutine ran on the engine loop, not the caller's.
            async def which_loop():
                return asyncio.get_running_loop() is loop

            assert host.submit(which_loop, timeout=5) is True
        finally:
            host.stop_loop()

    def test_submit_raises_when_loop_stopped(self):
        host = EngineHost()
        with pytest.raises(RuntimeError):
            host.submit(lambda: asyncio.sleep(0), timeout=1)

    def test_submit_nowait_is_safe_when_stopped(self):
        host = EngineHost()
        # Must not raise.
        host.submit_nowait(lambda: asyncio.sleep(0))

    def test_initialization_failure_returns_false(self):
        host = EngineHost()
        with pytest.MonkeyPatch.context() as mp:
            class FailingEngine:
                def __init__(self, *args, **kwargs):
                    pass

                def apply_overrides(self, overrides):
                    pass

                async def initialize(self):
                    return False

                def get_state(self):
                    class S:
                        error = 'nope'
                    return S()

            mp.setattr('src.ui.tui.RelentlessEngine', FailingEngine)
            assert host.start(use_user_config=False) is False
        assert host.engine is None

    def test_double_stop_is_safe(self):
        host = EngineHost()
        host.stop_loop()  # never started
        host.stop_loop()  # twice

    def test_run_loop_forever_closes_cleanly(self):
        loop = asyncio.new_event_loop()
        thread = threading.Thread(target=_run_loop_forever, args=(loop,), daemon=True)
        thread.start()
        assert loop.is_running()
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert loop.is_closed()
