"""
Scheduling engine for Relentless Image Persistence Automation.
"""
from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any

from ..core.types import (
    ActionStatus,
    AutomationAction,
    Destination,
    ImageInfo,
    InteractionMethod,
    TimingConfig,
)
from ..registry.destination_registry import DestinationRegistry
from ..utils.logging import get_logger

logger = get_logger(__name__)


class SchedulerState(Enum):
    """Scheduler state."""
    STOPPED = "stopped"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPING = "stopping"


@dataclass
class ScheduledAction:
    """A scheduled automation action."""
    destination: Destination
    method: InteractionMethod
    image: ImageInfo
    scheduled_at: datetime
    executed_at: datetime | None = None
    action: AutomationAction | None = None


class SchedulingEngine:
    """Core scheduling engine for automation actions."""

    def __init__(
        self,
        timing_config: TimingConfig,
        registry: DestinationRegistry,
        execute_callback: Callable[[Destination, InteractionMethod, ImageInfo], Awaitable[AutomationAction]],
        config: dict[str, Any]
    ):
        self._timing = timing_config
        self._registry = registry
        self._execute = execute_callback
        self._config = config

        self._state = SchedulerState.STOPPED
        self._task: asyncio.Task | None = None
        self._pause_event = asyncio.Event()
        self._pause_event.set()  # Not paused initially
        self._stop_event = asyncio.Event()

        self._action_history: list[ScheduledAction] = []
        self._max_history = 1000

        # Tracking for variety
        self._recent_destinations: list[str] = []
        self._recent_methods: list[InteractionMethod] = []
        self._max_recent = 10

        # Session stats
        self._session_start: datetime | None = None
        self._actions_this_session = 0
        self._session_successes = 0
        self._session_failures = 0
        self._session_skips = 0
        self._max_actions = config.get('core', {}).get('max_actions_per_session', 0)

        # Emergency stop: once requested the loop will not schedule more work
        # and start() refuses to run until explicitly reset.
        self._emergency_stop = False

        # Idle detection
        self._pause_on_activity = config.get('scheduling', {}).get('pause_on_user_activity', True)
        self._idle_threshold = config.get('scheduling', {}).get('idle_threshold', 10)
        self._last_user_activity = time.time()
        # Optional async callable returning user idle seconds (None = unknown).
        self._idle_detector: Callable[[], Any] | None = None
        self._idle_detector_missing_warned = False
        self._idle_query_timeout = float(config.get('scheduling', {}).get('idle_query_timeout', 8.0))

        # Backoff when no destinations are available (bounded, never unbounded retry storms)
        self._no_destination_delay = 5.0
        self._max_no_destination_delay = 60.0

        # Observability hooks (used by the orchestration engine)
        self._action_callbacks: list[Callable[[Destination, AutomationAction], None]] = []
        self._session_end_callbacks: list[Callable[[str], None]] = []

    @property
    def state(self) -> SchedulerState:
        return self._state

    @property
    def is_running(self) -> bool:
        return self._state == SchedulerState.RUNNING

    @property
    def is_paused(self) -> bool:
        return self._state == SchedulerState.PAUSED

    @property
    def emergency_stopped(self) -> bool:
        return self._emergency_stop

    async def start(self) -> bool:
        """Start the scheduling engine. Returns False if emergency-stopped."""
        if self._state != SchedulerState.STOPPED:
            return True

        if self._emergency_stop:
            logger.warning("Refusing to start after emergency stop; reset required")
            return False

        self._state = SchedulerState.RUNNING
        self._session_start = datetime.now()
        self._actions_this_session = 0
        self._session_successes = 0
        self._session_failures = 0
        self._session_skips = 0
        self._pause_event.set()
        self._stop_event.clear()

        self._task = asyncio.create_task(self._run_loop())
        logger.info("Scheduling engine started")
        return True

    def request_emergency_stop(self) -> None:
        """Flag an immediate stop. The run loop checks this every iteration."""
        self._emergency_stop = True
        self._stop_event.set()
        self._pause_event.set()  # Unblock a paused sleep immediately

    def reset_emergency_stop(self) -> None:
        """Allow the scheduler to be started again after an emergency stop."""
        self._emergency_stop = False

    async def stop(self) -> None:
        """Stop the scheduling engine."""
        if self._state == SchedulerState.STOPPED:
            return

        self._state = SchedulerState.STOPPING
        self._stop_event.set()
        self._pause_event.set()  # Unpause if paused

        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

        self._state = SchedulerState.STOPPED
        logger.info("Scheduling engine stopped")

    async def pause(self) -> None:
        """Pause the scheduling engine."""
        if self._state == SchedulerState.RUNNING:
            self._state = SchedulerState.PAUSED
            self._pause_event.clear()
            logger.info("Scheduling engine paused")

    async def resume(self) -> None:
        """Resume the scheduling engine."""
        if self._state == SchedulerState.PAUSED:
            self._state = SchedulerState.RUNNING
            self._pause_event.set()
            logger.info("Scheduling engine resumed")

    async def _run_loop(self) -> None:
        """Main scheduling loop.

        The loop stays alive across pause/resume cycles (it only exits on
        STOPPING/STOPPED or emergency stop) so that pausing during the
        inter-action delay no longer silently kills scheduling.
        """
        consecutive_no_destination = 0

        while self._state in (SchedulerState.RUNNING, SchedulerState.PAUSED):
            try:
                # Wait until unpaused or stopped.
                await self._wait_until_active()
                if self._state == SchedulerState.STOPPING or self._emergency_stop:
                    break

                # Check max actions
                if self._max_actions > 0 and self._actions_this_session >= self._max_actions:
                    logger.info(f"Reached max actions per session ({self._max_actions})")
                    break

                # Check idle detection: prefer a real platform detector when
                # available; fall back to the wall-clock heuristic otherwise.
                if self._pause_on_activity:
                    idle_seconds = await self._query_idle_seconds()
                    if idle_seconds is not None:
                        if idle_seconds < self._idle_threshold:
                            await asyncio.sleep(min(self._idle_wait(), 2.0))
                            continue
                    elif not self._is_idle():
                        await asyncio.sleep(self._idle_wait())
                        continue

                # Select destination and method
                destination, method = await self._select_next_action()
                if not destination or method is None:
                    consecutive_no_destination += 1
                    delay = min(
                        self._no_destination_delay * consecutive_no_destination,
                        self._max_no_destination_delay,
                    )
                    logger.warning(
                        f"No suitable destination found, waiting {delay:.0f}s "
                        f"(consecutive: {consecutive_no_destination})"
                    )
                    await asyncio.sleep(delay)
                    continue
                consecutive_no_destination = 0

                # Get image (from callback context)
                image = self._get_current_image()
                if not image:
                    logger.error("No image available")
                    await asyncio.sleep(5)
                    continue

                # Schedule and execute
                scheduled = ScheduledAction(
                    destination=destination,
                    method=method,
                    image=image,
                    scheduled_at=datetime.now()
                )

                # Execute action (with timeout and retries handled by caller/executor)
                action = await self._execute(destination, method, image)
                scheduled.action = action
                scheduled.executed_at = datetime.now()

                # Record in history
                self._add_to_history(scheduled)
                self._actions_this_session += 1
                if action.status == ActionStatus.SUCCESS:
                    self._session_successes += 1
                elif action.status == ActionStatus.FAILED:
                    self._session_failures += 1
                elif action.status == ActionStatus.SKIPPED:
                    self._session_skips += 1

                # Notify observers (engine session stats, UI, ...).
                for callback in list(self._action_callbacks):
                    try:
                        callback(destination, action)
                    except Exception as e:
                        logger.debug(f"Action callback error: {e}")

                # Track for variety
                self._track_recent(destination.id, method)

                # Calculate next delay
                delay = self._timing.get_next_delay()
                logger.debug(f"Next action in {delay:.1f}s")

                # Wait for next action (interruptible by stop/pause)
                await self._interruptible_sleep(delay)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Scheduling loop error: {e}", exc_info=True)
                await self._interruptible_sleep(5)

        if self._state in (SchedulerState.RUNNING, SchedulerState.PAUSED):
            # Loop exited on its own (max actions reached or emergency stop).
            # Notify observers so the engine can finish the session instead
            # of waiting forever for a shutdown that will never be requested.
            self._state = SchedulerState.STOPPING
            reason = 'emergency_stop' if self._emergency_stop else 'max_actions'
            for session_callback in list(self._session_end_callbacks):
                try:
                    session_callback(reason)
                except Exception as e:
                    logger.debug(f"Session end callback error: {e}")

    async def _wait_until_active(self) -> None:
        """Block until the scheduler is running (not paused) or stopping.

        Uses a bounded poll instead of edge-triggered events so a pause or
        resume that races with this check can never wedge the loop.
        """
        while not self._stop_event.is_set():
            if self._state == SchedulerState.RUNNING:
                return
            if self._state != SchedulerState.PAUSED:
                return  # STOPPING / STOPPED
            await asyncio.sleep(0.25)

    def _is_idle(self) -> bool:
        """Check whether the user has been idle long enough (wall-clock fallback)."""
        return (time.time() - self._last_user_activity) >= self._idle_threshold

    def set_idle_detector(self, detector: Callable[[], Any]) -> None:
        """Set an async callable returning user idle seconds (None = unknown)."""
        self._idle_detector = detector

    async def _query_idle_seconds(self) -> float | None:
        """Query the platform idle detector, bounded and failure-tolerant."""
        detector = self._idle_detector
        if detector is None:
            return None
        try:
            result = await asyncio.wait_for(detector(), timeout=self._idle_query_timeout)
            if result is None and not self._idle_detector_missing_warned:
                self._idle_detector_missing_warned = True
                logger.debug("No user-idle detector available on this system; "
                             "pause_on_user_activity falls back to the startup heuristic")
            return result
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"Idle detection failed: {e}")
            return None

    def _idle_wait(self) -> float:
        """How long to wait before re-checking idle state (bounded poll)."""
        remaining = self._idle_threshold - (time.time() - self._last_user_activity)
        return max(0.5, min(remaining, 2.0))

    async def _interruptible_sleep(self, delay: float) -> None:
        """Sleep that wakes early on stop or pause requests.

        Polls in small increments so pause takes effect within ~0.5s even
        during a long inter-action delay, without busy-waiting.
        """
        deadline = time.monotonic() + delay
        while True:
            if self._stop_event.is_set() or self._state != SchedulerState.RUNNING:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            await asyncio.sleep(min(0.5, remaining))

    def _get_current_image(self) -> ImageInfo | None:
        """Get current image, refreshing it first when a refresher is set."""
        refresher = getattr(self, '_image_refresher', None)
        if refresher is not None:
            try:
                refreshed = refresher()
                if refreshed is not None:
                    self._current_image = refreshed
            except Exception as e:
                logger.debug(f"Image refresh failed: {e}")
        return getattr(self, '_current_image', None)

    def set_current_image(self, image: ImageInfo) -> None:
        """Set the current image."""
        self._current_image = image

    def set_image_refresher(self, refresher: Callable[[], ImageInfo | None]) -> None:
        """Set a callable that returns a new image when the source changed."""
        self._image_refresher = refresher

    async def _select_next_action(self) -> tuple[Destination | None, InteractionMethod | None]:
        """Select the next destination and method."""
        # Get enabled destinations
        candidates = self._registry.get_enabled_destinations()

        if not candidates:
            return None, None

        # Determine exclude_ids - only exclude if we have other candidates
        recent_ids = set(self._recent_destinations[-3:])
        exclude_ids = recent_ids if len(candidates) > len(recent_ids) else set()

        # Select destination using registry's intelligent selection
        destination = self._registry.select_destination(
            exclude_ids=exclude_ids
        )

        if not destination:
            return None, None

        # Select method
        method = self._select_method(destination)

        return destination, method

    def _select_method(self, destination: Destination) -> InteractionMethod:
        """Select the best method for a destination."""
        # Get stats for this destination
        stats = self._registry.get_stats(destination.id)

        # Prefer historically successful methods
        if stats and stats.methods_succeeded:
            best_method = stats.get_best_method()
            if best_method and destination.can_use_method(best_method):
                return best_method

        # Available methods for this destination
        available_methods = [
            m for m in (destination.preferred_methods or [
                InteractionMethod.CLIPBOARD_PASTE,
                InteractionMethod.DATA_URL,
                InteractionMethod.FILE_WRITE,
            ])
            if destination.can_use_method(m)
        ] or [InteractionMethod.CUSTOM]

        # Prefer methods not recently used
        unused_methods = [m for m in available_methods if m not in self._recent_methods[-3:]]
        if unused_methods:
            return random.choice(unused_methods)

        return random.choice(available_methods)

    def _track_recent(self, destination_id: str, method: InteractionMethod) -> None:
        """Track recently used destinations and methods."""
        self._recent_destinations.append(destination_id)
        if len(self._recent_destinations) > self._max_recent:
            self._recent_destinations.pop(0)

        self._recent_methods.append(method)
        if len(self._recent_methods) > self._max_recent:
            self._recent_methods.pop(0)

    def _add_to_history(self, scheduled: ScheduledAction) -> None:
        """Add action to history."""
        self._action_history.append(scheduled)
        if len(self._action_history) > self._max_history:
            self._action_history.pop(0)

    def get_recent_actions(self, limit: int = 50) -> list[ScheduledAction]:
        """Get recent action history."""
        return self._action_history[-limit:]

    def get_session_stats(self) -> dict[str, Any]:
        """Get session statistics."""
        duration = 0.0
        if self._session_start:
            duration = (datetime.now() - self._session_start).total_seconds()

        # Success rate is computed over attempts that actually ran; skips
        # (e.g. duplicate suppression) are reported separately so they do
        # not masquerade as failures.
        attempted = self._session_successes + self._session_failures
        return {
            'session_duration': duration,
            'actions_executed': self._actions_this_session,
            'successful_actions': self._session_successes,
            'failed_actions': self._session_failures,
            'skipped_actions': self._session_skips,
            'success_rate': self._session_successes / max(1, attempted),
            'recent_destinations': self._recent_destinations[-10:],
            'recent_methods': [m.value for m in self._recent_methods[-10:]],
        }

    def record_user_activity(self) -> None:
        """Record user activity for idle detection."""
        self._last_user_activity = time.time()

    def add_action_callback(self, callback: Callable[[Destination, AutomationAction], None]) -> None:
        """Register a callback invoked after every executed action."""
        self._action_callbacks.append(callback)

    def add_session_end_callback(self, callback: Callable[[str], None]) -> None:
        """Register a callback invoked when the loop ends on its own.

        The callback receives a reason string: 'max_actions' or
        'emergency_stop'.
        """
        self._session_end_callbacks.append(callback)


class ActionExecutor:
    """Executes automation actions with providers.

    Responsibilities:
    - locate the provider responsible for a destination,
    - enforce a per-action timeout (a hung provider can never wedge the loop),
    - retry with alternative interaction methods on failure (bounded),
    - record every attempt in the registry for per-method learning,
    - honour dry-run mode without touching the registry.
    """

    def __init__(self, providers, registry: DestinationRegistry, config: dict[str, Any]):
        self._providers = providers
        self._registry = registry
        self._config = config
        self._dry_run = config.get('core', {}).get('dry_run', False)
        scheduling = config.get('scheduling', {})
        self._action_timeout = float(scheduling.get('action_timeout', 60.0))
        self._max_retries = int(scheduling.get('max_retries', 1))
        self._retry_delay = float(scheduling.get('retry_delay', 0.5))

    async def execute(
        self,
        destination: Destination,
        method: InteractionMethod,
        image: ImageInfo
    ) -> AutomationAction:
        """Execute an action on a destination, with bounded retries.

        Tries the requested method first; on failure, up to ``max_retries``
        additional attempts using other methods the destination supports.
        Every attempt is recorded in the registry so method-level success
        rates improve future selection.
        """
        # Find provider for this destination type
        provider = None
        for p in self._providers:
            if p.destination_type == destination.type:
                provider = p
                break

        if not provider:
            action = AutomationAction(
                destination=destination,
                method=method,
                image=image,
                status=ActionStatus.FAILED,
                error=f"No provider for destination type {destination.type.value}"
            )
            return action

        if self._dry_run:
            logger.info(f"[DRY RUN] Would execute: {destination.name} via {method.value}")
            return AutomationAction(
                destination=destination,
                method=method,
                image=image,
                status=ActionStatus.SUCCESS,
                started_at=datetime.now(),
                completed_at=datetime.now(),
                metadata={'dry_run': True}
            )

        # Build the attempt list: requested method first, then alternatives.
        attempts = self._build_attempts(destination, method)
        last_action: AutomationAction | None = None

        for i, attempt_method in enumerate(attempts):
            if i > 0:
                await asyncio.sleep(self._retry_delay * i)

            action = await self._execute_once(provider, destination, attempt_method, image)
            last_action = action

            # Record attempt for per-method learning (skip dry runs).
            self._registry.record_result(
                destination.id,
                attempt_method,
                action.status == ActionStatus.SUCCESS,
                action.duration or 0.0,
            )

            if action.status == ActionStatus.SUCCESS:
                if i > 0:
                    action.metadata['recovered_with_method'] = attempt_method.value
                    action.metadata['attempts'] = i + 1
                return action

            # Do not retry hard failures that indicate the destination is gone
            # (e.g. missing window); those deserve the full failure count.
            if action.metadata.get('fatal'):
                break

        return last_action or AutomationAction(
            destination=destination,
            method=method,
            image=image,
            status=ActionStatus.FAILED,
            error="No attempt produced a result",
        )

    def _build_attempts(self, destination: Destination, primary: InteractionMethod) -> list[InteractionMethod]:
        """Primary method plus bounded alternatives the destination supports."""
        attempts: list[InteractionMethod] = [primary]

        if self._max_retries <= 0:
            return attempts

        preferred = list(destination.preferred_methods or [])
        # Historical successes first, then other preferred methods.
        stats = self._registry.get_stats(destination.id)
        ordered: list[InteractionMethod] = []
        if stats and stats.methods_succeeded:
            best = stats.get_best_method()
            if best:
                ordered.append(best)
        for m in preferred:
            if m not in ordered:
                ordered.append(m)
        for m in (InteractionMethod.CLIPBOARD_PASTE, InteractionMethod.DATA_URL, InteractionMethod.FILE_WRITE):
            if m not in ordered:
                ordered.append(m)

        for m in ordered:
            if m == primary:
                continue
            if not destination.can_use_method(m):
                continue
            attempts.append(m)
            if len(attempts) > self._max_retries:
                break

        return attempts

    async def _execute_once(
        self,
        provider,
        destination: Destination,
        method: InteractionMethod,
        image: ImageInfo,
    ) -> AutomationAction:
        """Single provider call with timeout enforcement."""
        start = datetime.now()
        try:
            action = await asyncio.wait_for(
                provider.execute(destination, image, method),
                timeout=self._action_timeout,
            )
            if action.started_at is None:
                action.started_at = start
            if action.completed_at is None:
                action.completed_at = datetime.now()
            return action
        except asyncio.TimeoutError:
            logger.error(
                f"Action timed out after {self._action_timeout}s: "
                f"{destination.name} via {method.value}"
            )
            return AutomationAction(
                destination=destination,
                method=method,
                image=image,
                status=ActionStatus.FAILED,
                started_at=start,
                completed_at=datetime.now(),
                error=f"Action timed out after {self._action_timeout}s",
            )
        except asyncio.CancelledError:
            # Propagate cancellation (emergency stop) without swallowing it.
            raise
        except Exception as e:
            logger.error(f"Action execution failed: {e}")
            return AutomationAction(
                destination=destination,
                method=method,
                image=image,
                status=ActionStatus.FAILED,
                started_at=start,
                completed_at=datetime.now(),
                error=str(e),
            )

    def set_dry_run(self, dry_run: bool) -> None:
        """Set dry run mode."""
        self._dry_run = dry_run

    @property
    def is_dry_run(self) -> bool:
        """Whether dry-run mode is active."""
        return self._dry_run
