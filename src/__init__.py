"""
Relentless Image Persistence Automation
A sophisticated cross-platform desktop automation program that repeatedly 
introduces, pastes, stores, and displays a user-selected image throughout 
the operating system.
"""
__version__ = "1.0.0"
__author__ = "Relentless Image Persistence Team"
__description__ = "Cross-platform desktop image persistence automation"

from .core.engine import RelentlessEngine, create_engine
from .core.types import (
    Platform, Destination, DestinationType, InteractionMethod,
    ApplicationCapability, ImageInfo, AutomationAction, ActionStatus
)
from .config.manager import ConfigManager, load_config

__all__ = [
    'RelentlessEngine',
    'create_engine',
    'Platform',
    'Destination',
    'DestinationType',
    'InteractionMethod',
    'ApplicationCapability',
    'ImageInfo',
    'AutomationAction',
    'ActionStatus',
    'ConfigManager',
    'load_config',
]