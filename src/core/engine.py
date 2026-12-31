"""
Core orchestration engine for Relentless Image Persistence Automation.
"""
from __future__ import annotations

import asyncio
import signal
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ..browser.automation import create_browser_manager
from ..clipboard.manager import ClipboardManager
from ..config.manager import ConfigManager, get_config_manager
from ..discovery.providers import create_providers
from ..image.manager import ImageManager, create_image_manager
from ..platform_adapter import (
    create_application_discovery,
    create_platform_adapter,
    get_current_platform,
)
from ..registry.destination_registry import DestinationDiscovery, DestinationRegistry
from ..scheduling.engine import ActionExecutor, SchedulingEngine
from ..utils.logging import configure_logging, get_logger
from .types import (
    ActionStatus,
    AutomationAction,
    Destination,
    ImageInfo,
    PlatformAdapter,
    SessionStats,
)

logger = get_logger(__name__)


@dataclass
class EngineState:
    """Current engine state."""
    running: bool = False
    paused: bool = False
    session_stats: SessionStats | None = None
    current_image: ImageInfo | None = None
    error: str | None = None
    emergency_stopped: bool = False


class RelentlessEngine:
    """Main orchestration engine."""

    def __init__(self, config_path: Path | None = None, use_user_config: bool = True):
        self._config_path = config_path
        self._use_user_config = use_user_config
        self._config_manager: ConfigManager | None = None
        self._config: dict[str, Any] = {}

        # Components
        self._platform_adapter: PlatformAdapter | None = None
        self._image_manager: ImageManager | None = None
        self._clipboard_manager: ClipboardManager | None = None
        self._browser_manager: Any = None
        self._providers: list = []
        self._registry: DestinationRegistry | None = None
        self._discovery: DestinationDiscovery | None = None
        self._scheduler: SchedulingEngine | None = None
        self._executor: ActionExecutor | None = None

        # State
        self._state = EngineState()
        self._shutdown_event = asyncio.Event()
        self._callbacks: dict[str, list[Callable]] = {}
        self._signals_installed = False
        self._stop_task: asyncio.Task | None = None

        # Emergency stop
        self._emergency_stop = False

        # Pending config overrides (applied on load and immediately if loaded)
        self._overrides: dict[str, Any] = {}

        # Tracked background tasks (prevents garbage collection mid-run)
        self._bg_tasks: set = set()

        # Known image-capable applications (advisory confidence boost)
        self._known_image_apps: set = set()

    async def initialize(self) -> bool:
        """Initialize all components."""
        try:
            # Load configuration
            self._config_manager = get_config_manager(self._config_path, use_user_config=self._use_user_config)
            self._config = self._config_manager.load()

            # Re-apply any overrides registered before initialization.
            if self._overrides and self._config_manager is not None:
                self._config = self._config_manager.apply_overrides(self._overrides)

            # Validate configuration
            errors = self._config_manager.validate()
            if errors:
                for error in errors:
                    logger.error(f"Config error: {error}")
                self._state.error = "; ".join(errors)
                return False

            # Configure logging
            log_dir = Path(self._config.get('core', {}).get('log_dir',
                '~/.local/share/relentless-image-persistence/logs')).expanduser()
            configure_logging(
                log_dir=log_dir,
                level=self._config.get('core', {}).get('log_level', 'INFO'),
                console=True,
                json_logs=self._config.get('core', {}).get('persist_logs', True)
            )

            logger.info("=" * 50)
            logger.info("Relentless Image Persistence Automation")
            logger.info("=" * 50)
            logger.info(f"Platform: {get_current_platform().value}")
            logger.info(f"Config: {self._config_path or 'default'}")

            # Initialize image manager
            self._image_manager = create_image_manager(self._config.get('image', {}))
            image_result = self._image_manager.load_source_image(
                self._config.get('image', {}).get('source_path')
            )

            if not image_result.valid or image_result.info is None:
                logger.error(f"Failed to load image: {image_result.error}")
                self._state.error = image_result.error or "Image load failed"
                return False

            self._state.current_image = image_result.info
            logger.info(f"Loaded image: {image_result.info.path} ({image_result.info.width}x{image_result.info.height})")

            # Initialize platform adapter
            self._platform_adapter = await create_platform_adapter(self._config)
            if not self._platform_adapter:
                logger.error("Failed to initialize platform adapter")
                self._state.error = "Platform adapter initialization failed"
                return False

            # Initialize clipboard (shared with providers)
            self._clipboard_manager = ClipboardManager(self._config.get('clipboard', {}))
            await self._clipboard_manager.initialize()

            # Copy image to clipboard on startup
            if self._config.get('image', {}).get('copy_on_startup', True):
                if await self._clipboard_manager.set_image(self._state.current_image):
                    logger.info("Image copied to clipboard")
                    # Optionally verify the clipboard actually holds it.
                    if self._config.get('image', {}).get('verify_clipboard', True):
                        checksum = self._state.current_image.checksum
                        if checksum and not await self._clipboard_manager.verify_clipboard(checksum):
                            logger.warning(
                                "Clipboard verification failed: the clipboard may have "
                                "re-encoded the image or another application took it"
                            )
                else:
                    logger.warning("Could not copy image to clipboard at startup")

            # Initialize browser
            self._browser_manager = await create_browser_manager(self._config)

            # Build the known-image-app set (advisory confidence boost only;
            # nothing is ever launched from it). Skipped when application
            # targeting is disabled - the set would be unused.
            if (self._config.get('destinations', {}) or {}).get('applications', True):
                self._known_image_apps = await self._discover_known_image_apps()

            # Create providers (share the clipboard manager)
            self._providers = create_providers(
                self._platform_adapter,
                self._browser_manager,
                self._config,
                clipboard_manager=self._clipboard_manager,
                known_image_apps=self._known_image_apps,
            )

            # Create registry
            self._registry = DestinationRegistry(self._config)

            # Load cache if enabled
            if self._config.get('discovery', {}).get('cache_enabled', True):
                self._registry.load_cache()

            # Create discovery
            self._discovery = DestinationDiscovery(
                self._providers,
                self._registry,
                self._config
            )

            # Initial discovery
            await self._discovery.discover_all()

            # Create executor
            self._executor = ActionExecutor(
                self._providers,
                self._registry,
                self._config
            )

            # Create scheduler
            timing_config = self._config_manager.get_timing_config()
            self._scheduler = SchedulingEngine(
                timing_config,
                self._registry,
                self._executor.execute,
                self._config
            )
            self._scheduler.set_current_image(self._state.current_image)

            # Long-session stability: pick up edits to the source image.
            self._scheduler.set_image_refresher(self._refresh_source_image)

            # Real user-idle detection when the platform supports it.
            if self._config.get('scheduling', {}).get('pause_on_user_activity', True):
                from ..utils.idle import get_idle_seconds
                self._scheduler.set_idle_detector(get_idle_seconds)

            # Keep engine session stats in sync and finish the session when
            # the scheduler ends on its own (e.g. max actions reached).
            self._scheduler.add_action_callback(self._on_action_completed)
            self._scheduler.add_session_end_callback(self._on_scheduler_session_end)

            # Setup signal handlers
            self._setup_signals()

            logger.info("Engine initialized successfully")
            return True

        except Exception as e:
            logger.exception(f"Initialization failed: {e}")
            self._state.error = str(e)
            return False

    def _setup_signals(self) -> None:
        """Install graceful-shutdown signal handlers on the running loop."""
        if self._signals_installed:
            return

        loop = asyncio.get_running_loop()
        installed = False

        def _request_stop(signum, _frame=None):
            logger.info(f"Received signal {signum}, initiating shutdown...")
            task = asyncio.ensure_future(self.stop())
            # Keep a reference so the task is not garbage collected mid-run.
            self._stop_task = task

        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, _request_stop, sig)
                installed = True
            except (NotImplementedError, RuntimeError, ValueError):
                # add_signal_handler is unavailable on some platforms/loops.
                try:
                    signal.signal(sig, _request_stop)
                    installed = True
                except (ValueError, OSError):
                    pass

        self._signals_installed = installed

    def _remove_signals(self) -> None:
        """Remove installed signal handlers."""
        if not self._signals_installed:
            return
        try:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                try:
                    loop.remove_signal_handler(sig)
                except (NotImplementedError, RuntimeError, ValueError):
                    pass
        except RuntimeError:
            pass
        signal.signal(signal.SIGINT, signal.default_int_handler)
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        self._signals_installed = False

    def apply_overrides(self, overrides: dict[str, Any]) -> None:
        """Apply in-memory config overrides (CLI flags).

        Overrides are accumulated and (re-)applied whenever the configuration
        is loaded, so calling this before ``initialize()`` works as expected.
        """
        def _merge(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
            result = dict(base)
            for key, value in extra.items():
                if isinstance(value, dict) and isinstance(result.get(key), dict):
                    result[key] = _merge(result[key], value)
                else:
                    result[key] = value
            return result

        self._overrides = _merge(self._overrides, overrides)

        if self._config_manager is not None and self._config:
            self._config = self._config_manager.apply_overrides(overrides)
        else:
            self._config = _merge(self._config, overrides)

    async def start(self) -> bool:
        """Start the automation engine."""
        if self._state.running:
            logger.warning("Engine already running")
            return True

        if not self._scheduler:
            logger.error("Engine not initialized")
            return False

        if self._emergency_stop:
            logger.error("Engine was emergency-stopped; refusing to start (restart explicitly reset)")
            return False

        # Start periodic discovery
        if self._discovery:
            await self._discovery.start_periodic_discovery()

        # Start scheduler (returns False when emergency-stopped)
        started = await self._scheduler.start()
        if not started:
            logger.error("Scheduler refused to start")
            return False

        self._state.running = True
        self._state.paused = False
        self._state.session_stats = SessionStats()
        self._shutdown_event.clear()

        # Notify callbacks
        await self._notify_callbacks('started')

        logger.info("Automation engine started")
        return True

    async def stop(self) -> None:
        """Stop the automation engine. Idempotent; always signals shutdown."""
        if not self._state.running:
            # Still make sure waiters are released (e.g. emergency stop before start).
            if not self._shutdown_event.is_set():
                self._shutdown_event.set()
            return

        logger.info("Stopping automation engine...")
        self._state.running = False

        # Stop scheduler first so no new actions begin.
        if self._scheduler:
            await self._scheduler.stop()

        # Stop discovery
        if self._discovery:
            await self._discovery.stop_periodic_discovery()

        # Save registry cache
        if self._registry:
            self._registry.save_cache()

        # Update session stats
        if self._state.session_stats:
            self._state.session_stats.stopped_at = datetime.now()

        self._shutdown_event.set()

        # Notify callbacks
        await self._notify_callbacks('stopped')

        logger.info("Automation engine stopped")

    async def pause(self) -> None:
        """Pause the automation engine."""
        if self._scheduler and self._state.running and not self._state.paused:
            await self._scheduler.pause()
            self._state.paused = True
            await self._notify_callbacks('paused')
            logger.info("Engine paused")

    async def resume(self) -> None:
        """Resume the automation engine."""
        if self._scheduler and self._state.running and self._state.paused:
            await self._scheduler.resume()
            self._state.paused = False
            await self._notify_callbacks('resumed')
            logger.info("Engine resumed")

    async def emergency_stop(self) -> None:
        """Emergency stop - immediate, irreversible shutdown.

        Sets the emergency flag (the scheduler and engine refuse to run
        afterwards), unblocks any pause, and stops all activity. This never
        waits on in-flight UI or external systems beyond cancelling tasks.
        """
        logger.warning("EMERGENCY STOP triggered")
        self._emergency_stop = True
        self._state.emergency_stopped = True
        if self._scheduler:
            self._scheduler.request_emergency_stop()
        await self.stop()

    def reset_emergency_stop(self) -> None:
        """Explicitly allow restarting after an emergency stop."""
        self._emergency_stop = False
        self._state.emergency_stopped = False
        if self._scheduler:
            self._scheduler.reset_emergency_stop()

    async def wait_for_shutdown(self) -> None:
        """Wait for engine to shut down."""
        await self._shutdown_event.wait()

    def _on_action_completed(self, destination: Destination, action: AutomationAction) -> None:
        """Update session stats after an action (called from the scheduler loop)."""
        stats = self._state.session_stats
        if stats is None:
            return

        stats.total_actions += 1
        stats.destinations_used.add(destination.id)
        if destination.application_name:
            stats.applications_targeted.add(destination.application_name)

        if action.status == ActionStatus.SUCCESS:
            stats.successful_actions += 1
        elif action.status == ActionStatus.FAILED:
            stats.failed_actions += 1
            if action.error:
                stats.errors.append(f"{destination.name}: {action.error}")
                # Bound the error list for long sessions.
                if len(stats.errors) > 200:
                    del stats.errors[:len(stats.errors) - 200]
        elif action.status == ActionStatus.SKIPPED:
            stats.skipped_actions += 1

    async def _discover_known_image_apps(self, timeout: float = 20.0) -> set:
        """Discover installed image-capable applications (advisory only).

        The resulting set boosts the confidence of matching open windows so
        known image tools are preferred targets. Nothing is ever launched
        from this list.
        """
        try:
            app_discovery = await create_application_discovery(self._config)
            if app_discovery is None:
                return set()
            apps = await asyncio.wait_for(app_discovery.discover(), timeout=timeout)
            known: set = set()
            for app in apps or []:
                if not isinstance(app, dict):
                    continue
                for key in ('name', 'executable'):
                    value = str(app.get(key, '')).lower().strip()
                    if value:
                        known.add(value)
            logger.debug(f"Known image-capable applications: {len(known)}")
            return known
        except asyncio.TimeoutError:
            logger.debug(f"Application discovery timed out after {timeout}s")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug(f"Application discovery failed: {e}")
        return set()

    def _spawn_background(self, coro) -> asyncio.Task:
        """Spawn a tracked background task (references kept until done)."""
        task = asyncio.ensure_future(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    def _on_scheduler_session_end(self, reason: str) -> None:
        """Finish the engine session when the scheduler stops by itself."""
        logger.info(f"Scheduling session ended ({reason}); stopping engine")
        if not self._shutdown_event.is_set():
            self._spawn_background(self.stop())

    def _refresh_source_image(self) -> ImageInfo | None:
        """Reload the source image if it changed on disk; return the new image."""
        if not self._image_manager:
            return None
        if self._image_manager.reload_if_changed():
            new_image = self._image_manager.get_source_image()
            if new_image is not None and new_image != self._state.current_image:
                self._state.current_image = new_image
                logger.info(f"Source image reloaded: {new_image.path}")
                # Keep the clipboard in sync with the new source image.
                if self._clipboard_manager and self._config.get('image', {}).get('copy_on_startup', True):
                    self._spawn_background(self._clipboard_manager.set_image(new_image))
            return new_image
        return None

    def get_state(self) -> EngineState:
        """Get current engine state."""
        return self._state

    def get_session_stats(self) -> dict[str, Any]:
        """Get session statistics."""
        stats = {}

        if self._scheduler:
            stats.update(self._scheduler.get_session_stats())

        if self._state.session_stats:
            stats.update({
                'session_id': self._state.session_stats.session_id,
                'session_duration': self._state.session_stats.duration,
                'total_actions': self._state.session_stats.total_actions,
                'successful_actions': self._state.session_stats.successful_actions,
                'failed_actions': self._state.session_stats.failed_actions,
                'skipped_actions': self._state.session_stats.skipped_actions,
            })

        if self._registry:
            stats['registry'] = self._registry.get_summary()

        return stats

    def get_recent_actions(self, limit: int = 50) -> list[dict[str, Any]]:
        """Get recent actions."""
        if not self._scheduler:
            return []

        actions = self._scheduler.get_recent_actions(limit)
        result = []
        for a in actions:
            dest_name = a.destination.name if a.destination else 'unknown'
            status_value = a.action.status.value if a.action else 'unknown'
            result.append({
                'destination': dest_name,
                'method': a.method.value,
                'status': status_value,
                'duration': a.action.duration if a.action else None,
                'error': a.action.error if a.action else None,
                'timestamp': a.scheduled_at.isoformat(),
            })
        return result

    def get_destinations(self, enabled_only: bool = True) -> list[dict[str, Any]]:
        """Get all destinations."""
        if not self._registry:
            return []

        dests = self._registry.get_all(enabled_only)
        return [
            {
                'id': d.id,
                'name': d.name,
                'type': d.type.value,
                'application': d.application_name,
                'capabilities': [c.value for c in d.capabilities],
                'methods': [m.value for m in d.preferred_methods],
                'confidence': d.confidence,
                'enabled': d.enabled,
                'excluded': d.excluded,
                'success_count': d.success_count,
                'failure_count': d.failure_count,
            }
            for d in dests
        ]

    def exclude_destination(self, destination_id: str, reason: str = "") -> bool:
        """Exclude a destination."""
        if self._registry:
            return self._registry.exclude_destination(destination_id, reason)
        return False

    def exclude_destination_by_name(self, name_fragment: str, reason: str = "user exclusion") -> list[str]:
        """Exclude destinations whose id or name contains a fragment. Returns matched ids."""
        if not self._registry:
            return []
        fragment = name_fragment.lower()
        matched = []
        for dest in self._registry.get_all(enabled_only=False):
            matches = fragment in dest.id.lower() or fragment in dest.name.lower()
            if matches and self._registry.exclude_destination(dest.id, reason):
                matched.append(dest.id)
        return matched

    def enable_destination(self, destination_id: str) -> bool:
        """Enable a destination."""
        if self._registry:
            return self._registry.enable_destination(destination_id)
        return False

    def disable_destination(self, destination_id: str) -> bool:
        """Disable a destination."""
        if self._registry:
            return self._registry.disable_destination(destination_id)
        return False

    def set_dry_run(self, dry_run: bool) -> None:
        """Set dry run mode."""
        if self._executor:
            self._executor.set_dry_run(dry_run)
        if self._config_manager:
            self._config_manager.set('core.dry_run', dry_run)

    async def discover(self) -> int:
        """Run a discovery cycle. Public API for CLI/TUI."""
        if not self._discovery:
            return 0
        count = await self._discovery.discover_all()
        if self._registry:
            self._registry.save_cache()
        return count

    def register_callback(self, event: str, callback: Callable) -> None:
        """Register event callback."""
        if event not in self._callbacks:
            self._callbacks[event] = []
        self._callbacks[event].append(callback)

    async def _notify_callbacks(self, event: str) -> None:
        """Notify all callbacks for an event."""
        import inspect
        for callback in list(self._callbacks.get(event, [])):
            try:
                if inspect.iscoroutinefunction(callback):
                    await callback(self)
                else:
                    callback(self)
            except Exception as e:
                logger.error(f"Callback error for {event}: {e}")

    async def cleanup(self) -> None:
        """Cleanup all resources."""
        logger.info("Cleaning up engine...")

        # Stop if running
        if self._state.running:
            await self.stop()

        self._remove_signals()

        # Cleanup components (each independently; one failure must not leak the rest)
        for name, coro in (
            ('browser manager', self._browser_manager.cleanup() if self._browser_manager else None),
            ('clipboard manager', self._clipboard_manager.cleanup() if self._clipboard_manager else None),
            ('platform adapter', self._platform_adapter.cleanup() if self._platform_adapter else None),
        ):
            if coro is None:
                continue
            try:
                await coro
            except Exception as e:
                logger.warning(f"Cleanup error ({name}): {e}")

        if self._image_manager:
            try:
                self._image_manager.clear_cache()
            except Exception as e:
                logger.debug(f"Image cache cleanup error: {e}")

        self._shutdown_event.set()
        logger.info("Cleanup complete")


async def create_engine(config_path: Path | None = None) -> RelentlessEngine | None:
    """Factory function to create and initialize engine."""
    engine = RelentlessEngine(config_path)
    if await engine.initialize():
        return engine
    await engine.cleanup()
    return None
