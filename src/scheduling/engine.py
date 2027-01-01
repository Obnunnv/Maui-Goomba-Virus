"""
Scheduling engine for Relentless Image Persistence Automation.
"""
from __future__ import annotations
import asyncio
import random
import time
from typing import Optional, Callable, Awaitable, List, Dict, Any, Set
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

from ..core.types import TimingConfig, Destination, InteractionMethod, ActionStatus, AutomationAction, ImageInfo
from ..utils.logging import get_logger
from ..registry.destination_registry import DestinationRegistry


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
    executed_at: Optional[datetime] = None
    action: Optional[AutomationAction] = None


class SchedulingEngine:
    """Core scheduling engine for automation actions."""
    
    def __init__(
        self,
        timing_config: TimingConfig,
        registry: DestinationRegistry,
        execute_callback: Callable[[Destination, InteractionMethod, ImageInfo], Awaitable[AutomationAction]],
        config: Dict[str, Any]
    ):
        self._timing = timing_config
        self._registry = registry
        self._execute = execute_callback
        self._config = config
        
        self._state = SchedulerState.STOPPED
        self._task: Optional[asyncio.Task] = None
        self._pause_event = asyncio.Event()
        self._pause_event.set()  # Not paused initially
        
        self._action_history: List[ScheduledAction] = []
        self._max_history = 1000
        
        # Tracking for variety
        self._recent_destinations: List[str] = []
        self._recent_methods: List[InteractionMethod] = []
        self._max_recent = 10
        
        # Session stats
        self._session_start: Optional[datetime] = None
        self._actions_this_session = 0
        self._max_actions = config.get('core', {}).get('max_actions_per_session', 0)
        
        # Idle detection
        self._pause_on_activity = config.get('scheduling', {}).get('pause_on_user_activity', True)
        self._idle_threshold = config.get('scheduling', {}).get('idle_threshold', 10)
        self._last_user_activity = time.time()

        # Called when the run loop exits on its own (max actions reached) so
        # the orchestration engine can shut down instead of hanging forever.
        self._on_complete: Optional[Callable[[], Awaitable[None]]] = None

    def set_complete_callback(self, callback: Callable[[], Awaitable[None]]) -> None:
        """Register a callback invoked when the run loop finishes on its own."""
        self._on_complete = callback
    
    @property
    def state(self) -> SchedulerState:
        return self._state
    
    @property
    def is_running(self) -> bool:
        return self._state == SchedulerState.RUNNING
    
    @property
    def is_paused(self) -> bool:
        return self._state == SchedulerState.PAUSED
    
    async def start(self) -> None:
        """Start the scheduling engine."""
        if self._state != SchedulerState.STOPPED:
            return
        
        self._state = SchedulerState.RUNNING
        self._session_start = datetime.now()
        self._actions_this_session = 0
        self._pause_event.set()
        
        self._task = asyncio.create_task(self._run_loop())
        logger.info("Scheduling engine started")
    
    async def stop(self) -> None:
        """Stop the scheduling engine."""
        if self._state == SchedulerState.STOPPED:
            return
        
        self._state = SchedulerState.STOPPING
        self._pause_event.set()  # Unpause if paused
        
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        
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
        """Main scheduling loop."""
        while self._state == SchedulerState.RUNNING:
            try:
                # Wait if paused
                await self._pause_event.wait()
                
                # Check max actions
                if self._max_actions > 0 and self._actions_this_session >= self._max_actions:
                    logger.info(f"Reached max actions per session ({self._max_actions})")
                    if self._on_complete:
                        try:
                            await self._on_complete()
                        except Exception as e:
                            logger.error(f"Scheduler completion callback error: {e}")
                    break
                
                # Check idle detection
                if self._pause_on_activity:
                    idle_time = time.time() - self._last_user_activity
                    if idle_time < self._idle_threshold:
                        await asyncio.sleep(1)
                        continue
                
                # Select destination and method
                destination, method = await self._select_next_action()
                if not destination:
                    logger.warning("No suitable destination found, waiting...")
                    await asyncio.sleep(5)
                    continue
                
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
                
                # Execute action
                action = await self._execute(destination, method, image)
                scheduled.action = action
                scheduled.executed_at = datetime.now()
                
                # Record in history
                self._add_to_history(scheduled)
                self._actions_this_session += 1
                
                # Update registry stats
                duration = action.duration or 0
                self._registry.record_result(
                    destination.id, method, action.status == ActionStatus.SUCCESS, duration
                )
                
                # Track for variety
                self._track_recent(destination.id, method)
                
                # Calculate next delay
                delay = self._timing.get_next_delay()
                logger.debug(f"Next action in {delay:.1f}s")
                
                # Wait for next action
                await asyncio.sleep(delay)
                
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Scheduling loop error: {e}")
                await asyncio.sleep(5)
    
    def _get_current_image(self) -> Optional[ImageInfo]:
        """Get current image from config/context."""
        # This would be set by the orchestration engine
        return getattr(self, '_current_image', None)
    
    def set_current_image(self, image: ImageInfo) -> None:
        """Set the current image."""
        self._current_image = image
    
    async def _select_next_action(self) -> tuple[Optional[Destination], Optional[InteractionMethod]]:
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
            if best_method and best_method in destination.preferred_methods:
                return best_method
        
        # Prefer methods not recently used
        available_methods = destination.preferred_methods or [
            InteractionMethod.CLIPBOARD_PASTE,
            InteractionMethod.DATA_URL,
            InteractionMethod.FILE_WRITE,
        ]
        
        unused_methods = [m for m in available_methods if m not in self._recent_methods[-3:]]
        if unused_methods:
            import random
            return random.choice(unused_methods)
        
        import random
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
    
    def get_recent_actions(self, limit: int = 50) -> List[ScheduledAction]:
        """Get recent action history."""
        return self._action_history[-limit:]
    
    def get_session_stats(self) -> Dict[str, Any]:
        """Get session statistics."""
        duration = 0
        if self._session_start:
            duration = (datetime.now() - self._session_start).total_seconds()
        
        successful = sum(1 for a in self._action_history if a.action and a.action.status == ActionStatus.SUCCESS)
        failed = sum(1 for a in self._action_history if a.action and a.action.status == ActionStatus.FAILED)
        
        return {
            'session_duration': duration,
            'actions_executed': self._actions_this_session,
            'successful_actions': successful,
            'failed_actions': failed,
            'success_rate': successful / max(1, self._actions_this_session),
            'recent_destinations': self._recent_destinations[-10:],
            'recent_methods': [m.value for m in self._recent_methods[-10:]],
        }
    
    def record_user_activity(self) -> None:
        """Record user activity for idle detection."""
        self._last_user_activity = time.time()


class ActionExecutor:
    """Executes automation actions with providers."""
    
    def __init__(self, providers, registry: DestinationRegistry, config: Dict[str, Any]):
        self._providers = providers
        self._registry = registry
        self._config = config
        self._dry_run = config.get('core', {}).get('dry_run', False)
    
    async def execute(
        self,
        destination: Destination,
        method: InteractionMethod,
        image: ImageInfo
    ) -> AutomationAction:
        """Execute an action on a destination."""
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
                metadata={'dry_run': True}
            )
        
        try:
            action = await provider.execute(destination, image, method)
            return action
        except Exception as e:
            logger.error(f"Action execution failed: {e}")
            return AutomationAction(
                destination=destination,
                method=method,
                image=image,
                status=ActionStatus.FAILED,
                error=str(e)
            )
    
    def set_dry_run(self, dry_run: bool) -> None:
        """Set dry run mode."""
        self._dry_run = dry_run