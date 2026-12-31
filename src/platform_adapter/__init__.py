"""
Platform adapter factory for Relentless Image Persistence Automation.
"""
from __future__ import annotations
import platform
import asyncio
from typing import Optional, Dict, Any

from .linux_adapter import LinuxAdapter, create_linux_adapter
from .macos_adapter import MacOSAdapter, create_macos_adapter
from .windows_adapter import WindowsAdapter, create_windows_adapter
from ..core.types import Platform, PlatformAdapter
from ..utils.logging import get_logger


logger = get_logger(__name__)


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


async def create_platform_adapter(config: Dict[str, Any]) -> Optional[PlatformAdapter]:
    """Create platform-specific adapter."""
    current_platform = get_current_platform()
    
    logger.info(f"Detected platform: {current_platform.value}")
    
    if current_platform == Platform.LINUX:
        return await create_linux_adapter(config)
    elif current_platform == Platform.MACOS:
        return await create_macos_adapter(config)
    elif current_platform == Platform.WINDOWS:
        return await create_windows_adapter(config)
    
    logger.error(f"Unsupported platform: {current_platform}")
    return None


async def create_application_discovery(config: Dict[str, Any]):
    """Create platform-specific application discovery."""
    current_platform = get_current_platform()
    
    if current_platform == Platform.LINUX:
        from .linux_adapter import LinuxApplicationDiscovery
        return LinuxApplicationDiscovery(config)
    elif current_platform == Platform.MACOS:
        from .macos_adapter import MacOSApplicationDiscovery
        return MacOSApplicationDiscovery(config)
    elif current_platform == Platform.WINDOWS:
        from .windows_adapter import WindowsApplicationDiscovery
        return WindowsApplicationDiscovery(config)
    
    return None


__all__ = [
    'PlatformAdapter',
    'LinuxAdapter',
    'MacOSAdapter',
    'WindowsAdapter',
    'get_current_platform',
    'create_platform_adapter',
    'create_application_discovery',
]