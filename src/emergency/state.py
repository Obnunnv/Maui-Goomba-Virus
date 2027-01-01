"""
State snapshot and restoration for emergency revert.

Captures system/application state before modifications so it can be restored
during emergency revert. Supports cross-platform state management.
"""
from __future__ import annotations
import asyncio
import json
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set
from enum import Enum
import uuid

from ..core.types import Platform
from ..utils.platform import get_current_platform
from ..utils.logging import get_logger


logger = get_logger(__name__)


class RestoreResult(Enum):
    """Result of a restoration operation."""
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"
    PARTIAL = "partial"
    NOT_SUPPORTED = "not_supported"


@dataclass
class RestoreOperation:
    """A single restoration operation with its result."""
    name: str
    description: str
    result: RestoreResult = RestoreResult.SKIPPED
    error: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'name': self.name,
            'description': self.description,
            'result': self.result.value,
            'error': self.error,
            'details': self.details,
            'timestamp': self.timestamp,
        }


@dataclass
class ClipboardState:
    """Snapshot of clipboard state."""
    has_image: bool = False
    image_data: Optional[bytes] = None
    image_format: Optional[str] = None
    text_content: Optional[str] = None
    timestamp: float = field(default_factory=time.time)
    platform: Platform = field(default_factory=get_current_platform)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'has_image': self.has_image,
            'image_format': self.image_format,
            'text_content': self.text_content,
            'timestamp': self.timestamp,
            'platform': self.platform.value,
        }


@dataclass
class WindowState:
    """Snapshot of window state."""
    active_window_id: Optional[str] = None
    active_window_title: Optional[str] = None
    active_window_pid: Optional[int] = None
    window_positions: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'active_window_id': self.active_window_id,
            'active_window_title': self.active_window_title,
            'active_window_pid': self.active_window_pid,
            'window_positions': self.window_positions,
            'timestamp': self.timestamp,
        }


@dataclass
class ApplicationState:
    """Snapshot of application state."""
    focused_app_pid: Optional[int] = None
    focused_app_name: Optional[str] = None
    modified_settings: Dict[str, Any] = field(default_factory=dict)
    temp_files: List[str] = field(default_factory=list)
    timestamp: float = field(default_factory=time.time)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'focused_app_pid': self.focused_app_pid,
            'focused_app_name': self.focused_app_name,
            'modified_settings': self.modified_settings,
            'temp_files': self.temp_files,
            'timestamp': self.timestamp,
        }


@dataclass
class SystemState:
    """Complete system state snapshot for emergency revert."""
    snapshot_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: float = field(default_factory=time.time)
    platform: Platform = field(default_factory=get_current_platform)
    clipboard: ClipboardState = field(default_factory=ClipboardState)
    window: WindowState = field(default_factory=WindowState)
    application: ApplicationState = field(default_factory=ApplicationState)
    metadata: Dict[str, Any] = field(default_factory=dict)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'snapshot_id': self.snapshot_id,
            'timestamp': self.timestamp,
            'platform': self.platform.value,
            'clipboard': self.clipboard.to_dict(),
            'window': self.window.to_dict(),
            'application': self.application.to_dict(),
            'metadata': self.metadata,
        }
    
    def to_json(self) -> str:
        """Serialize to JSON string."""
        return json.dumps(self.to_dict(), indent=2)
    
    @classmethod
    def from_json(cls, json_str: str) -> 'SystemState':
        """Deserialize from JSON string."""
        data = json.loads(json_str)
        state = cls(
            snapshot_id=data['snapshot_id'],
            timestamp=data['timestamp'],
            platform=Platform(data['platform']),
        )
        
        if 'clipboard' in data:
            c = data['clipboard']
            state.clipboard = ClipboardState(
                has_image=c.get('has_image', False),
                image_format=c.get('image_format'),
                text_content=c.get('text_content'),
                timestamp=c.get('timestamp', time.time()),
                platform=Platform(c.get('platform', 'unknown')),
            )
        
        if 'window' in data:
            w = data['window']
            state.window = WindowState(
                active_window_id=w.get('active_window_id'),
                active_window_title=w.get('active_window_title'),
                active_window_pid=w.get('active_window_pid'),
                window_positions=w.get('window_positions', {}),
                timestamp=w.get('timestamp', time.time()),
            )
        
        if 'application' in data:
            a = data['application']
            state.application = ApplicationState(
                focused_app_pid=a.get('focused_app_pid'),
                focused_app_name=a.get('focused_app_name'),
                modified_settings=a.get('modified_settings', {}),
                temp_files=a.get('temp_files', []),
                timestamp=a.get('timestamp', time.time()),
            )
        
        state.metadata = data.get('metadata', {})
        return state


class StateManager:
    """
    Manages state snapshots for emergency revert.
    
    Captures state before risky operations and restores on emergency trigger.
    """
    
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self._snapshots: List[SystemState] = []
        self._max_snapshots = config.get('emergency', {}).get('max_snapshots', 10)
        self._auto_snapshot = config.get('emergency', {}).get('auto_snapshot', True)
        self._snapshot_dir = Path(config.get('emergency', {}).get(
            'snapshot_dir', '~/.local/share/relentless-image-persistence/emergency'
        )).expanduser()
        self._snapshot_dir.mkdir(parents=True, exist_ok=True)
        
        # Platform-specific state capture/restore
        self._platform_state_handler: Optional['PlatformStateHandler'] = None
    
    def set_platform_handler(self, handler: 'PlatformStateHandler') -> None:
        """Set the platform-specific state handler."""
        self._platform_state_handler = handler
    
    async def capture_snapshot(self, description: str = "") -> SystemState:
        """
        Capture current system state.
        
        Args:
            description: Optional description of when/why snapshot was taken
            
        Returns:
            SystemState snapshot
        """
        state = SystemState()
        state.metadata['description'] = description
        
        # Capture clipboard state
        if self._platform_state_handler:
            state.clipboard = await self._platform_state_handler.capture_clipboard_state()
        
        # Capture window state
        if self._platform_state_handler:
            state.window = await self._platform_state_handler.capture_window_state()
        
        # Capture application state
        if self._platform_state_handler:
            state.application = await self._platform_state_handler.capture_application_state()
        
        # Add to history
        self._snapshots.append(state)
        
        # Trim old snapshots
        if len(self._snapshots) > self._max_snapshots:
            self._snapshots = self._snapshots[-self._max_snapshots:]
        
        # Persist to disk
        await self._persist_snapshot(state)
        
        logger.debug(f"Captured state snapshot: {state.snapshot_id[:8]} - {description}")
        return state
    
    async def _persist_snapshot(self, state: SystemState) -> None:
        """Persist snapshot to disk."""
        try:
            snapshot_file = self._snapshot_dir / f"snapshot_{state.snapshot_id[:8]}.json"
            snapshot_file.write_text(state.to_json())
        except Exception as e:
            logger.warning(f"Failed to persist snapshot: {e}")
    
    async def restore_latest(self) -> List[RestoreOperation]:
        """
        Restore system state from latest snapshot.
        
        Returns:
            List of restoration operations with results
        """
        if not self._snapshots:
            logger.warning("No snapshots available for restoration")
            return [RestoreOperation(
                name="restore",
                description="No snapshots available",
                result=RestoreResult.SKIPPED,
                error="No snapshots available"
            )]
        
        # Use the most recent snapshot
        snapshot = self._snapshots[-1]
        return await self.restore_snapshot(snapshot)
    
    async def restore_snapshot(self, snapshot: SystemState) -> List[RestoreOperation]:
        """
        Restore system state from a specific snapshot.
        
        Args:
            snapshot: SystemState to restore
            
        Returns:
            List of restoration operations with results
        """
        logger.warning(f"Starting emergency state restoration from snapshot {snapshot.snapshot_id[:8]}")
        
        operations: List[RestoreOperation] = []
        
        if not self._platform_state_handler:
            return [RestoreOperation(
                name="restore",
                description="No platform state handler available",
                result=RestoreResult.NOT_SUPPORTED,
                error="Platform state handler not configured"
            )]
        
        # Restore clipboard
        op = await self._platform_state_handler.restore_clipboard_state(snapshot.clipboard)
        operations.append(op)
        
        # Restore window state
        op = await self._platform_state_handler.restore_window_state(snapshot.window)
        operations.append(op)
        
        # Restore application state
        op = await self._platform_state_handler.restore_application_state(snapshot.application)
        operations.append(op)
        
        # Cleanup temporary files
        op = await self._cleanup_temp_files(snapshot.application.temp_files)
        operations.append(op)
        
        # Log results
        success_count = sum(1 for op in operations if op.result == RestoreResult.SUCCESS)
        failed_count = sum(1 for op in operations if op.result == RestoreResult.FAILED)
        
        logger.warning(f"Restoration complete: {success_count} succeeded, {failed_count} failed")
        
        for op in operations:
            if op.result != RestoreResult.SUCCESS:
                logger.warning(f"  {op.name}: {op.result.value} - {op.error or 'OK'}")
        
        return operations
    
    async def _cleanup_temp_files(self, temp_files: List[str]) -> RestoreOperation:
        """Clean up temporary files created by the application."""
        cleaned = 0
        errors = []
        
        for file_path in temp_files:
            try:
                path = Path(file_path)
                if path.exists():
                    path.unlink()
                    cleaned += 1
            except Exception as e:
                errors.append(f"{file_path}: {e}")
        
        return RestoreOperation(
            name="cleanup_temp_files",
            description=f"Clean up {len(temp_files)} temporary files",
            result=RestoreResult.SUCCESS if not errors else RestoreResult.PARTIAL,
            error="; ".join(errors) if errors else None,
            details={'cleaned': cleaned, 'total': len(temp_files)}
        )
    
    def get_snapshots(self) -> List[SystemState]:
        """Get all available snapshots."""
        return self._snapshots.copy()
    
    def clear_snapshots(self) -> None:
        """Clear all snapshots."""
        self._snapshots.clear()
        # Also clear persisted files
        for f in self._snapshot_dir.glob("snapshot_*.json"):
            try:
                f.unlink()
            except Exception:
                pass


class PlatformStateHandler:
    """Abstract base class for platform-specific state capture/restore."""
    
    async def capture_clipboard_state(self) -> ClipboardState:
        """Capture current clipboard state."""
        raise NotImplementedError
    
    async def restore_clipboard_state(self, state: ClipboardState) -> RestoreOperation:
        """Restore clipboard state."""
        raise NotImplementedError
    
    async def capture_window_state(self) -> WindowState:
        """Capture current window state."""
        raise NotImplementedError
    
    async def restore_window_state(self, state: WindowState) -> RestoreOperation:
        """Restore window state."""
        raise NotImplementedError
    
    async def capture_application_state(self) -> ApplicationState:
        """Capture current application state."""
        raise NotImplementedError
    
    async def restore_application_state(self, state: ApplicationState) -> RestoreOperation:
        """Restore application state."""
        raise NotImplementedError


def create_state_manager(config: Dict[str, Any]) -> StateManager:
    """Factory function to create state manager."""
    return StateManager(config)