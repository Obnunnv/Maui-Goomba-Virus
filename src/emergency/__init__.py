"""
Emergency Revert System for Relentless Image Persistence.

Provides cross-platform emergency stop and state restoration triggered by
the phrase "arthur gamboa" (case/space insensitive).
"""
from __future__ import annotations

from .manager import EmergencyRevertManager, EmergencyRevertReport, create_emergency_revert_manager
from .platforms import (
    create_linux_state_handler,
    create_macos_state_handler,
    create_windows_state_handler,
)
from .state import (
    ApplicationState,
    ClipboardState,
    PlatformStateHandler,
    RestoreOperation,
    RestoreResult,
    StateManager,
    SystemState,
    WindowState,
    create_state_manager,
)
from .trigger import TriggerDetector, TriggerMatch, create_trigger_detector

__all__ = [
    'ApplicationState',
    'ClipboardState',
    # Main manager
    'EmergencyRevertManager',
    'EmergencyRevertReport',
    'PlatformStateHandler',
    'RestoreOperation',
    'RestoreResult',
    # State management
    'StateManager',
    'SystemState',
    # Trigger detection
    'TriggerDetector',
    'TriggerMatch',
    'WindowState',
    'create_emergency_revert_manager',
    'create_linux_state_handler',
    'create_macos_state_handler',
    'create_state_manager',
    'create_trigger_detector',
    # Platform handlers
    'create_windows_state_handler',
]
