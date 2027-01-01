"""
Emergency Revert Manager for Relentless Image Persistence.

Coordinates trigger detection, immediate shutdown, and state restoration
across all supported platforms.
"""
from __future__ import annotations
import asyncio
import json
import logging
import signal
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Awaitable

from ..core.types import Platform
from ..utils.platform import get_current_platform
from ..utils.logging import get_logger, configure_logging
from .trigger import TriggerDetector, create_trigger_detector, TriggerMatch
from .state import (
    StateManager,
    SystemState,
    RestoreOperation,
    RestoreResult,
    create_state_manager,
    PlatformStateHandler,
)
from .platforms.windows_state import create_windows_state_handler
from .platforms.macos_state import create_macos_state_handler
from .platforms.linux_state import create_linux_state_handler


logger = get_logger(__name__)


@dataclass
class EmergencyRevertReport:
    """Report of an emergency revert operation."""
    trigger_detected: bool = False
    trigger_match: Optional[TriggerMatch] = None
    shutdown_complete: bool = False
    shutdown_time: float = 0.0
    restoration_operations: List[RestoreOperation] = field(default_factory=list)
    total_restoration_time: float = 0.0
    errors: List[str] = field(default_factory=list)
    timestamp: float = field(default_factory=time.time)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'trigger_detected': self.trigger_detected,
            'trigger_match': self.trigger_match.__dict__ if self.trigger_match else None,
            'shutdown_complete': self.shutdown_complete,
            'shutdown_time': self.shutdown_time,
            'restoration_operations': [op.to_dict() for op in self.restoration_operations],
            'total_restoration_time': self.total_restoration_time,
            'errors': self.errors,
            'timestamp': self.timestamp,
        }
    
    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)


class EmergencyRevertManager:
    """
    Main emergency revert coordinator.
    
    Integrates trigger detection, engine shutdown, and state restoration
    into a unified cross-platform emergency stop mechanism.
    """
    
    def __init__(
        self,
        config: Dict[str, Any],
        engine: Any,  # RelentlessEngine - using Any to avoid circular import
        platform_adapter: Any,
        clipboard_manager: Any,
    ):
        self.config = config
        self.engine = engine
        self.platform_adapter = platform_adapter
        self.clipboard_manager = clipboard_manager
        
        # State management
        self.state_manager = create_state_manager(config)
        self._setup_platform_handler()
        
        # Trigger detection
        self.trigger_detector = create_trigger_detector(
            on_trigger=self._on_trigger_detected
        )
        self._input_monitor_task: Optional[asyncio.Task] = None
        self._input_buffer: str = ""
        self._triggered = False
        
        # Emergency state
        self._emergency_active = False
        self._emergency_lock = asyncio.Lock()
        self._revert_report: Optional[EmergencyRevertReport] = None
        
        # Configuration
        self._enabled = config.get('emergency', {}).get('enabled', True)
        self._auto_snapshot = config.get('emergency', {}).get('auto_snapshot', True)
        self._snapshot_interval = config.get('emergency', {}).get('snapshot_interval', 30.0)
        self._snapshot_task: Optional[asyncio.Task] = None
        
        # Callbacks
        self._on_emergency_callbacks: List[Callable[[EmergencyRevertReport], Awaitable[None]]] = []
    
    def _setup_platform_handler(self) -> None:
        """Create platform-specific state handler."""
        platform = get_current_platform()
        
        if platform == Platform.WINDOWS:
            handler = create_windows_state_handler(
                self.platform_adapter,
                self.clipboard_manager
            )
        elif platform == Platform.MACOS:
            handler = create_macos_state_handler(self.clipboard_manager)
        elif platform == Platform.LINUX:
            handler = create_linux_state_handler(self.clipboard_manager)
        else:
            logger.warning(f"No emergency state handler for platform: {platform}")
            handler = None
        
        if handler:
            self.state_manager.set_platform_handler(handler)
            logger.info(f"Emergency revert: Using {platform.value} state handler")
    
    async def initialize(self) -> bool:
        """Initialize emergency revert system."""
        if not self._enabled:
            logger.info("Emergency revert disabled in configuration")
            return True
        
        try:
            # Take initial snapshot
            if self._auto_snapshot:
                await self.state_manager.capture_snapshot("Initial state")
            
            # Start periodic snapshots
            self._snapshot_task = asyncio.create_task(self._snapshot_loop())
            
            # Start input monitoring (if supported on platform)
            await self._start_input_monitoring()
            
            logger.info("Emergency revert manager initialized")
            return True
        
        except Exception as e:
            logger.error(f"Failed to initialize emergency revert: {e}")
            return False
    
    async def _start_input_monitoring(self) -> None:
        """Start platform-specific input monitoring for trigger detection."""
        platform = get_current_platform()
        
        # On Windows, we can use a simple keyboard hook via PowerShell
        # On Linux/macOS, we'll use a simpler approach (stdin monitoring or polling)
        # For now, implement a basic stdin-based monitor that works everywhere
        # but note that global key detection requires special permissions
        
        logger.info("Starting input monitoring for emergency trigger")
        self._input_monitor_task = asyncio.create_task(self._input_monitor_loop())
    
    async def _input_monitor_loop(self) -> None:
        """
        Monitor input for trigger phrase.
        
        Note: This is a basic implementation that monitors stdin.
        For global key detection (when app is not focused), platform-specific
        implementations would be needed (Windows hooks, Linux evdev, macOS event tap).
        """
        # Simple implementation: monitor stdin if available
        # In a real deployment, this would be replaced with platform-specific
        # global keyboard hooks that require appropriate permissions
        
        try:
            import sys
            if sys.stdin.isatty():
                # Running in terminal - we can monitor stdin
                logger.debug("Monitoring stdin for trigger phrase")
                loop = asyncio.get_running_loop()
                reader = asyncio.StreamReader()
                protocol = asyncio.StreamReaderProtocol(reader)
                await loop.connect_read_pipe(lambda: protocol, sys.stdin)
                
                while not self._triggered:
                    line = await reader.readline()
                    if not line:
                        break
                    text = line.decode('utf-8', errors='ignore')
                    self.trigger_detector.add_input(text)
            else:
                # Not in terminal - use polling approach
                logger.debug("stdin not available for monitoring, using fallback")
                await self._fallback_input_monitoring()
        except Exception as e:
            logger.warning(f"Input monitoring failed: {e}")
            await self._fallback_input_monitoring()
    
    async def _fallback_input_monitoring(self) -> None:
        """
        Fallback monitoring when stdin is not available.
        
        This is a placeholder - in production, you'd use:
        - Windows: SetWindowsHookEx with WH_KEYBOARD_LL
        - Linux: evdev/uinput or X11 XRecord extension
        - macOS: CGEventTapCreate (requires accessibility permission)
        """
        # For now, just wait and allow manual trigger via API
        while not self._triggered:
            await asyncio.sleep(1)
    
    async def _snapshot_loop(self) -> None:
        """Periodically capture state snapshots."""
        while not self._triggered:
            try:
                await asyncio.sleep(self._snapshot_interval)
                if self._auto_snapshot and not self._triggered:
                    await self.state_manager.capture_snapshot("Periodic snapshot")
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Snapshot error: {e}")
    
    async def _on_trigger_detected(self, match: TriggerMatch) -> None:
        """Callback when trigger phrase is detected."""
        logger.critical(f"EMERGENCY TRIGGER DETECTED: '{match.matched_text}'")
        await self.emergency_revert(match)
    
    def check_input(self, text: str) -> bool:
        """
        Manually check input text for trigger.
        
        Can be called from UI event handlers, key listeners, etc.
        
        Args:
            text: Input text to check
            
        Returns:
            True if trigger detected, False otherwise
        """
        if self._triggered:
            return True
        
        match = self.trigger_detector.add_input(text)
        if match:
            self._triggered = True
            try:
                asyncio.create_task(self._on_trigger_detected(match))
            except RuntimeError:
                # No running event loop - log and continue
                # Caller can invoke emergency_revert() directly if needed
                logger.warning("Trigger detected but no event loop available for async callback")
            return True
        return False
    
    async def emergency_revert(self, trigger_match: Optional[TriggerMatch] = None) -> EmergencyRevertReport:
        """
        Execute full emergency revert procedure.
        
        This is the main entry point - can be triggered by:
        - Automatic trigger detection
        - Manual API call
        - Signal handler
        
        Returns:
            EmergencyRevertReport with details of the operation
        """
        async with self._emergency_lock:
            if self._emergency_active:
                logger.warning("Emergency revert already in progress")
                return self._revert_report or EmergencyRevertReport()
            
            self._emergency_active = True
            self._triggered = True
            
            report = EmergencyRevertReport(
                trigger_detected=True,  # Any emergency_revert call implies a trigger
                trigger_match=trigger_match
            )
            self._revert_report = report
            
            logger.critical("=" * 60)
            logger.critical("EMERGENCY REVERT INITIATED")
            logger.critical("=" * 60)
            
            try:
                # Phase 1: Immediate shutdown
                shutdown_start = time.time()
                await self._execute_immediate_shutdown()
                report.shutdown_complete = True
                report.shutdown_time = time.time() - shutdown_start
                logger.critical(f"Shutdown complete in {report.shutdown_time:.2f}s")
                
                # Phase 2: State restoration
                restore_start = time.time()
                operations = await self.state_manager.restore_latest()
                report.restoration_operations = operations
                report.total_restoration_time = time.time() - restore_start
                
                # Log results
                success = sum(1 for op in operations if op.result == RestoreResult.SUCCESS)
                failed = sum(1 for op in operations if op.result == RestoreResult.FAILED)
                partial = sum(1 for op in operations if op.result == RestoreResult.PARTIAL)
                skipped = sum(1 for op in operations if op.result == RestoreResult.SKIPPED)
                
                logger.critical(f"Restoration complete: {success} success, {partial} partial, {failed} failed, {skipped} skipped")
                
                if failed > 0:
                    report.errors.append(f"{failed} restoration operations failed")
                    for op in operations:
                        if op.result == RestoreResult.FAILED:
                            report.errors.append(f"  {op.name}: {op.error}")
                
            except Exception as e:
                logger.exception(f"Emergency revert failed: {e}")
                report.errors.append(f"Emergency revert exception: {e}")
            
            finally:
                # Save report
                await self._save_report(report)
                
                # Notify callbacks
                for callback in self._on_emergency_callbacks:
                    try:
                        await callback(report)
                    except Exception as e:
                        logger.error(f"Emergency callback error: {e}")
                
                logger.critical("=" * 60)
                logger.critical("EMERGENCY REVERT COMPLETE")
                logger.critical("=" * 60)
            
            return report
    
    async def _execute_immediate_shutdown(self) -> None:
        """Execute immediate shutdown of all automation."""
        logger.critical("Phase 1: Immediate shutdown of all automation")
        
        # Stop engine
        if self.engine and self.engine.get_state().running:
            await self.engine.emergency_stop()
        
        # Stop scheduler if running
        if hasattr(self.engine, '_scheduler') and self.engine._scheduler:
            await self.engine._scheduler.stop()
        
        # Stop discovery
        if hasattr(self.engine, '_discovery') and self.engine._discovery:
            await self.engine._discovery.stop_periodic_discovery()
        
        # Stop clipboard monitoring
        if self.clipboard_manager:
            await self.clipboard_manager.stop_monitoring()
        
        # Cancel any pending asyncio tasks
        current_task = asyncio.current_task()
        for task in asyncio.all_tasks():
            if task is not current_task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        
        logger.critical("All automation stopped")
    
    async def _save_report(self, report: EmergencyRevertReport) -> None:
        """Save emergency revert report to disk."""
        try:
            report_dir = Path(self.config.get('emergency', {}).get(
                'report_dir', '~/.local/share/relentless-image-persistence/emergency/reports'
            )).expanduser()
            report_dir.mkdir(parents=True, exist_ok=True)
            
            timestamp = datetime.fromtimestamp(report.timestamp).strftime('%Y%m%d_%H%M%S')
            report_file = report_dir / f"emergency_revert_{timestamp}.json"
            report_file.write_text(report.to_json())
            
            logger.info(f"Emergency revert report saved: {report_file}")
        except Exception as e:
            logger.error(f"Failed to save emergency report: {e}")
    
    def register_emergency_callback(self, callback: Callable[[EmergencyRevertReport], Awaitable[None]]) -> None:
        """Register callback for emergency revert completion."""
        self._on_emergency_callbacks.append(callback)
    
    def manual_trigger(self, text: str = "arthur gamboa") -> bool:
        """
        Manually trigger emergency revert.
        
        Args:
            text: Text to check for trigger (default: "arthur gamboa")
            
        Returns:
            True if trigger detected and revert initiated
        """
        return self.check_input(text)
    
    def get_status(self) -> Dict[str, Any]:
        """Get emergency revert system status."""
        return {
            'enabled': self._enabled,
            'triggered': self._triggered,
            'emergency_active': self._emergency_active,
            'snapshots_available': len(self.state_manager.get_snapshots()),
            'platform': get_current_platform().value,
            'last_report': self._revert_report.to_dict() if self._revert_report else None,
        }
    
    async def cleanup(self) -> None:
        """Clean up emergency revert resources."""
        if self._snapshot_task:
            self._snapshot_task.cancel()
            try:
                await self._snapshot_task
            except asyncio.CancelledError:
                pass
        
        if self._input_monitor_task:
            self._input_monitor_task.cancel()
            try:
                await self._input_monitor_task
            except asyncio.CancelledError:
                pass
        
        self.state_manager.clear_snapshots()
        logger.info("Emergency revert manager cleaned up")


async def create_emergency_revert_manager(
    config: Dict[str, Any],
    engine: Any,
    platform_adapter: Any,
    clipboard_manager: Any
) -> EmergencyRevertManager:
    """Factory function to create and initialize emergency revert manager."""
    manager = EmergencyRevertManager(config, engine, platform_adapter, clipboard_manager)
    await manager.initialize()
    return manager