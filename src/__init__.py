"""
Maui Goomba Virus (MGV) Automation
A sophisticated cross-platform desktop automation program that repeatedly
introduces, pastes, stores, and displays a user-selected image throughout
the operating system.
"""
__version__ = "1.0.0"
__author__ = "Maui Goomba Virus Team"
__description__ = "Maui Goomba Virus (MGV) - Cross-platform desktop image persistence automation"

from .config.manager import ConfigManager, load_config
from .core.engine import RelentlessEngine, create_engine
from .core.types import (
    ActionStatus,
    ApplicationCapability,
    AutomationAction,
    Destination,
    DestinationType,
    ImageInfo,
    InteractionMethod,
    Platform,
)

__all__ = [
    'ActionStatus',
    'ApplicationCapability',
    'AutomationAction',
    'ConfigManager',
    'Destination',
    'DestinationType',
    'ImageInfo',
    'InteractionMethod',
    'Platform',
    'RelentlessEngine',
    'create_engine',
    'load_config',
]
