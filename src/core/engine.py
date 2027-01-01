"""
Core orchestration engine for Relentless Image Persistence Automation.
"""
from __future__ import annotations
import asyncio
import signal
import sys
from pathlib import Path
from typing import Optional, Dict, Any, List, Callable, Awaitable
from dataclasses import dataclass
from datetime import datetime

from .types import (
    Platform, ImageInfo, Destination, InteractionMethod,
    ActionStatus, AutomationAction, SessionStats
)
from ..config.manager import ConfigManager, load_config, get_config_manager
from ..utils.logging import configure_logging, get_logger, get_action_logger
from ..image.manager import ImageManager, create_image_manager
from ..clipboard.manager import ClipboardManager
from ..platform_adapter import create_platform_adapter, get_current_platform, create_application_discovery
from ..browser.automation import create_browser_manager
from ..discovery.providers import create_providers
from ..registry.destination_registry import DestinationRegistry, DestinationDiscovery
from ..scheduling.engine import SchedulingEngine, ActionExecutor, SchedulerState
from ..emergency import EmergencyRevertManager, create_emergency_revert_manager


logger = get_logger(__name__)


@dataclass
class EngineState:
    """Current engine state."""
    running: bool = False
    paused: bool = False
    session_stats: Optional[SessionStats] = None
    current_image: Optional[ImageInfo] = None
    error: Optional[str] = None


class RelentlessEngine:
    """Main orchestration engine."""
    
    def __init__(self, config_path: Optional[Path] = None, config_overrides: Optional[Dict[str, Any]] = None):
        self._config_path = config_path
        self._config_overrides = config_overrides or {}
        self._config_manager: Optional[ConfigManager] = None
        self._config: Dict[str, Any] = {}
        
        # Components
        self._platform_adapter = None
        self._image_manager: Optional[ImageManager] = None
        self._clipboard_manager: Optional[ClipboardManager] = None
        self._browser_manager = None
        self._providers: List = []
        self._registry: Optional[DestinationRegistry] = None
        self._discovery: Optional[DestinationDiscovery] = None
        self._scheduler: Optional[SchedulingEngine] = None
        self._executor: Optional[ActionExecutor] = None
        
        # Emergency revert
        self._emergency_manager: Optional[EmergencyRevertManager] = None
        
        # State
        self._state = EngineState()
        self._shutdown_event = asyncio.Event()
        self._callbacks: Dict[str, List[Callable]] = {}
        
        # Emergency stop
        self._emergency_stop = False
    
    async def initialize(self) -> bool:
        """Initialize all components."""
        try:
            # Load configuration
            self._config_manager = get_config_manager(self._config_path)
            self._config = self._config_manager.load()
            
            # Apply runtime overrides from CLI (not persisted to user config)
            if self._config_overrides:
                self._config = self._deep_merge(self._config, self._config_overrides)
                # Also update the config manager so validate() sees the overrides
                self._config_manager._config = self._config
            
            # Validate configuration
            errors = self._config_manager.validate()
            if errors:
                for error in errors:
                    logger.error(f"Config error: {error}")
                return False
            
            # Configure logging
            log_dir = Path(self._config.get('core', {}).get('log_dir', 
                '~/.local/share/relentless-image-persistence/logs')).expanduser()
            configure_logging(
                log_dir=log_dir,
                level=self._config.get('core', {}).get('log_level', 'INFO'),
                console=True,
                json_logs=True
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
            
            if not image_result.valid:
                logger.error(f"Failed to load image: {image_result.error}")
                return False
            
            self._state.current_image = image_result.info
            logger.info(f"Loaded image: {image_result.info.path} ({image_result.info.width}x{image_result.info.height})")
            
            # Initialize platform adapter
            self._platform_adapter = await create_platform_adapter(self._config)
            if not self._platform_adapter:
                logger.error("Failed to initialize platform adapter")
                return False
            
            # Initialize clipboard
            self._clipboard_manager = ClipboardManager(self._config.get('clipboard', {}))
            await self._clipboard_manager.initialize()
            
            # Copy image to clipboard on startup
            if self._config.get('image', {}).get('copy_on_startup', True):
                await self._clipboard_manager.set_image(self._state.current_image)
                logger.info("Image copied to clipboard")
            
            # Initialize browser
            self._browser_manager = await create_browser_manager(self._config)
            
            # Create providers
            self._providers = create_providers(
                self._platform_adapter,
                self._browser_manager,
                self._config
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
            self._scheduler.set_complete_callback(self._on_scheduler_complete)
            
            # Setup signal handlers
            self._setup_signals()
            
            # Initialize emergency revert manager
            self._emergency_manager = await create_emergency_revert_manager(
                self._config,
                self,
                self._platform_adapter,
                self._clipboard_manager
            )
            
            logger.info("Engine initialized successfully")
            return True
            
        except Exception as e:
            logger.exception(f"Initialization failed: {e}")
            self._state.error = str(e)
            return False
    
    def _setup_signals(self) -> None:
        """Setup signal handlers for graceful shutdown."""
        def signal_handler(signum, frame):
            logger.info(f"Received signal {signum}, initiating shutdown...")
            try:
                asyncio.create_task(self.stop())
            except RuntimeError:
                # No running loop in this context (e.g. signal arrived between
                # loop phases) - request shutdown via the flag instead.
                self._emergency_stop = True
                self._shutdown_event.set()

        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, signal_handler)
            except Exception:
                pass
    
    async def start(self) -> bool:
        """Start the automation engine."""
        if self._state.running:
            logger.warning("Engine already running")
            return True

        if not self._scheduler:
            logger.error("Engine not initialized")
            return False

        # Start periodic discovery
        await self._discovery.start_periodic_discovery()

        # Start scheduler
        await self._scheduler.start()

        self._state.running = True
        self._state.session_stats = SessionStats()
        self._shutdown_event.clear()

        # Notify callbacks
        await self._notify_callbacks('started')

        logger.info("Automation engine started")
        return True

    async def _on_scheduler_complete(self) -> None:
        """Handle the scheduler finishing on its own (max actions reached).

        Runs inside the scheduler's task, so it must NOT await scheduler.stop()
        (that would await the task itself); it only marks state and releases
        waiters so the CLI can shut down cleanly.
        """
        logger.info("Scheduler finished - max actions per session reached")
        self._state.running = False
        if self._state.session_stats:
            self._state.session_stats.stopped_at = datetime.now()
        if self._registry:
            self._registry.save_cache()
        if self._discovery:
            await self._discovery.stop_periodic_discovery()
        self._shutdown_event.set()
        await self._notify_callbacks('stopped')
    
    async def stop(self) -> None:
        """Stop the automation engine."""
        if not self._state.running:
            return
        
        logger.info("Stopping automation engine...")
        self._state.running = False
        
        # Stop scheduler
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
        """Emergency stop - immediate shutdown with state restoration."""
        logger.warning("EMERGENCY STOP triggered")
        self._emergency_stop = True

        # Use emergency revert manager if available and not already handling
        # a revert (the manager calls back into this method during its own
        # shutdown phase - re-entering it would deadlock on its lock).
        if self._emergency_manager and not self._emergency_manager.is_reverting:
            await self._emergency_manager.emergency_revert()
        else:
            await self.stop()
    
    async def wait_for_shutdown(self) -> None:
        """Wait for engine to shut down."""
        await self._shutdown_event.wait()
    
    def get_state(self) -> EngineState:
        """Get current engine state."""
        return self._state
    
    def get_session_stats(self) -> Dict[str, Any]:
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
            })
        
        if self._registry:
            stats['registry'] = self._registry.get_summary()
        
        return stats
    
    def get_recent_actions(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Get recent actions."""
        if not self._scheduler:
            return []
        
        actions = self._scheduler.get_recent_actions(limit)
        return [
            {
                'destination': a.destination.name,
                'method': a.method.value,
                'status': a.action.status.value if a.action else 'unknown',
                'duration': a.action.duration if a.action else None,
                'error': a.action.error if a.action else None,
                'timestamp': a.scheduled_at.isoformat(),
            }
            for a in actions
        ]
    
    def get_destinations(self, enabled_only: bool = True) -> List[Dict[str, Any]]:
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
    
    def register_callback(self, event: str, callback: Callable) -> None:
        """Register event callback."""
        if event not in self._callbacks:
            self._callbacks[event] = []
        self._callbacks[event].append(callback)
    
    async def _notify_callbacks(self, event: str) -> None:
        """Notify all callbacks for an event."""
        for callback in self._callbacks.get(event, []):
            try:
                if asyncio.iscoroutinefunction(callback):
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
        
        # Cleanup emergency manager
        if self._emergency_manager:
            await self._emergency_manager.cleanup()
        
        # Cleanup components
        if self._browser_manager:
            await self._browser_manager.cleanup()
        
        if self._clipboard_manager:
            await self._clipboard_manager.cleanup()
        
        if self._platform_adapter:
            await self._platform_adapter.cleanup()
        
        if self._image_manager:
            self._image_manager.clear_cache()
        
        logger.info("Cleanup complete")
    
    def get_emergency_manager(self) -> Optional[EmergencyRevertManager]:
        """Get the emergency revert manager."""
        return self._emergency_manager
    
    def check_emergency_trigger(self, text: str) -> bool:
        """
        Manually check text for emergency trigger phrase.
        
        Args:
            text: Text to check for trigger
            
        Returns:
            True if trigger detected and emergency revert initiated
        """
        if self._emergency_manager:
            return self._emergency_manager.manual_trigger(text)
        return False
    
    def get_emergency_status(self) -> Dict[str, Any]:
        """Get emergency revert system status."""
        if self._emergency_manager:
            return self._emergency_manager.get_status()
        return {'enabled': False, 'error': 'Emergency manager not initialized'}
    
    def get_config(self) -> Dict[str, Any]:
        """Get the current configuration."""
        return self._config
    
    @staticmethod
    def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
        """Deep merge two dictionaries."""
        import copy
        result = copy.deepcopy(base)
        for key, value in override.items():
            if key in result and isinstance(result[key], dict) and isinstance(value, dict):
                result[key] = RelentlessEngine._deep_merge(result[key], value)
            else:
                result[key] = copy.deepcopy(value)
        return result


async def create_engine(config_path: Optional[Path] = None, config_overrides: Optional[Dict[str, Any]] = None) -> Optional[RelentlessEngine]:
    """Factory function to create and initialize engine."""
    engine = RelentlessEngine(config_path, config_overrides)
    if await engine.initialize():
        return engine
    await engine.cleanup()
    return None