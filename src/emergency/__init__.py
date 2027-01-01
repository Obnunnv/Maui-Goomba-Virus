"""
Emergency Revert System for Relentless Image Persistence.

Provides cross-platform emergency stop and state restoration triggered by
the phrase "arthur gamboa" (case/space insensitive).
"""
from __future__ import annotations

from .trigger import TriggerDetector, create_trigger_detector, TriggerMatch
from .state import (
    StateManager,
    SystemState,
    ClipboardState,
    WindowState,
    ApplicationState,
    RestoreOperation,
    RestoreResult,
    PlatformStateHandler,
    create_state_manager,
)
from .manager import EmergencyRevertManager, EmergencyRevertReport, create_emergency_revert_manager
from .platforms import (
    create_windows_state_handler,
    create_macos_state_handler,
    create_linux_state_handler,
)

__all__ = [
    # Trigger detection
    'TriggerDetector',
    'create_trigger_detector',
    'TriggerMatch',
    
    # State management
    'StateManager',
    'SystemState',
    'ClipboardState',
    'WindowState',
    'ApplicationState',
    'RestoreOperation',
    'RestoreResult',
    'PlatformStateHandler',
    'create_state_manager',
    
    # Main manager
    'EmergencyRevertManager',
    'EmergencyRevertReport',
    'create_emergency_revert_manager',
    
    # Platform handlers
    'create_windows_state_handler',
    'create_macos_state_handler',
    'create_linux_state_handler',
]