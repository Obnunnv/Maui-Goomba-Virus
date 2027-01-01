"""
Platform-specific emergency revert implementations.
"""
from __future__ import annotations

from .windows_state import create_windows_state_handler
from .macos_state import create_macos_state_handler
from .linux_state import create_linux_state_handler

__all__ = [
    'create_windows_state_handler',
    'create_macos_state_handler',
    'create_linux_state_handler',
]