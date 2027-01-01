"""
Platform detection utilities.
"""
from __future__ import annotations

import platform

from ..core.types import Platform


def get_current_platform() -> Platform:
    """Detect current platform."""
    system = platform.system().lower()
    if system == 'linux':
        return Platform.LINUX
    elif system == 'darwin':
        return Platform.MACOS
    elif system == 'windows':
        return Platform.WINDOWS
    return Platform.UNKNOWN
