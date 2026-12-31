"""
Configuration management for Relentless Image Persistence Automation.
"""
from __future__ import annotations

import copy
import os
import threading
from dataclasses import dataclass, field
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Any, TypeVar

import yaml

from ..core.types import (
    Platform,
    TimingConfig,
)
from ..utils.logging import get_logger

logger = get_logger(__name__)

T = TypeVar("T")

# Mapping from Platform enum to the YAML/config key used for platform sections.
PLATFORM_CONFIG_KEYS = {
    Platform.LINUX: 'linux',
    Platform.MACOS: 'macos',
    Platform.WINDOWS: 'windows',
}


def _filter_dataclass(cls: type, data: dict[str, Any]) -> dict[str, Any]:
    """Keep only keys that are actual fields of the dataclass.

    Unknown keys in user YAML would otherwise raise TypeError; dropping them
    (with a warning) keeps the application resilient to config drift.
    """
    known = {f.name for f in dataclass_fields(cls)}
    filtered = {k: v for k, v in (data or {}).items() if k in known}
    unknown = set((data or {}).keys()) - known
    if unknown:
        logger.warning(f"Ignoring unknown config keys for {cls.__name__}: {sorted(unknown)}")
    return filtered


def _package_config_path() -> Path:
    """Locate the bundled config/default.yaml relative to the installed package."""
    # src/config/manager.py -> <root>/config/default.yaml
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / 'config' / 'default.yaml'
        if candidate.exists():
            return candidate
    return Path('config/default.yaml')


@dataclass
class CoreConfig:
    min_delay: float = 2.0
    normal_delay_min: float = 5.0
    normal_delay_max: float = 20.0
    long_delay_min: float = 30.0
    long_delay_max: float = 60.0
    long_delay_probability: float = 0.1
    max_actions_per_session: int = 0
    dry_run: bool = False
    log_level: str = "INFO"
    persist_logs: bool = True
    log_dir: str = "~/.local/share/relentless-image-persistence/logs"


@dataclass
class ImageConfig:
    source_path: str = ""
    allowed_formats: list[str] = field(default_factory=lambda: ["png", "jpg", "jpeg", "gif", "bmp", "webp", "tiff"])
    max_size_mb: int = 50
    copy_on_startup: bool = True
    verify_clipboard: bool = True
    preferred_viewer: str = ""  # app name for FILE_WRITE opens; "" = system default


@dataclass
class DestinationsConfig:
    clipboard: bool = True
    applications: bool = True
    browser: bool = True
    file_system: bool = True
    notifications: bool = True
    widgets: bool = False


@dataclass
class DiscoveryConfig:
    scan_interval: int = 300
    cache_enabled: bool = True
    cache_path: str = "~/.local/share/relentless-image-persistence/discovered_apps.json"
    min_confidence: float = 0.6
    excluded_apps: list[str] = field(default_factory=list)
    excluded_windows: list[str] = field(default_factory=list)
    preferred_apps: list[str] = field(default_factory=list)


@dataclass
class BrowserConfig:
    enabled: bool = True
    preferred: str = "auto"
    reuse_sessions: bool = True
    local_only: bool = True
    local_destinations: list[str] = field(default_factory=lambda: [
        "data:image/*", "file://*", "http://localhost*",
        "http://127.0.0.1*", "https://localhost*"
    ])
    actions: list[str] = field(default_factory=lambda: [
        "new_tab_image", "new_tab_data_url", "html_file", "local_editor"
    ])
    new_tab_delay: float = 1.0


@dataclass
class ClipboardConfig:
    use_history: bool = True
    monitor: bool = True
    clear_on_stop: bool = False
    check_interval: float = 1.0


@dataclass
class SchedulingConfig:
    randomize: bool = True
    jitter: float = 0.3
    pause_on_user_activity: bool = True
    idle_threshold: int = 10
    max_concurrent: int = 3
    action_timeout: float = 60.0
    max_retries: int = 1
    retry_delay: float = 0.5
    max_consecutive_failures: int = 5
    cooldown_base_seconds: float = 60.0
    cooldown_cap_seconds: float = 1800.0


@dataclass
class UIConfig:
    type: str = "tui"
    show_notifications: bool = True
    notification_duration: int = 3
    theme: str = "auto"
    update_interval: float = 1.0


@dataclass
class PlatformConfig:
    linux: dict[str, Any] = field(default_factory=lambda: {
        "use_xdotool": True,
        "use_xclip": True,
        "use_wmctrl": True,
        "use_ydotool": False,
        "detect_de": True
    })
    macos: dict[str, Any] = field(default_factory=lambda: {
        "use_osascript": True,
        "use_pbcopy": True,
        "use_accessibility": True
    })
    windows: dict[str, Any] = field(default_factory=lambda: {
        "use_powershell": True,
        "use_clipboard_api": True,
        "use_uiautomation": True
    })


@dataclass
class SafetyConfig:
    protected_processes: list[str] = field(default_factory=lambda: [
        "systemd", "init", "kernel", "Xorg", "wayland"
    ])
    max_memory_mb: int = 500
    max_cpu_percent: int = 10
    emergency_stop: str = "ctrl+shift+esc"
    confirm_destructive: bool = True
    respect_exclusions: bool = True


class ConfigManager:
    """Manages configuration loading, saving, and validation."""

    def __init__(self, config_path: Path | None = None, user_config_path: Path | None = None,
                 use_user_config: bool = True):
        self._config_path = config_path or self._resolve_default_config_path()
        self._user_config_path = user_config_path or Path("~/.config/relentless-image-persistence/config.yaml").expanduser()
        self._use_user_config = use_user_config
        self._lock = threading.RLock()
        self._config: dict[str, Any] = {}
        self._loaded = False

    @staticmethod
    def _resolve_default_config_path() -> Path:
        """Resolve the default config file robustly (CWD, then package)."""
        cwd_candidate = Path("config/default.yaml")
        if cwd_candidate.exists():
            return cwd_candidate
        package_candidate = _package_config_path()
        if package_candidate.exists():
            return package_candidate
        # Last resort: the caller gets built-in defaults below.
        return cwd_candidate

    def load(self) -> dict[str, Any]:
        """Load configuration from files."""
        with self._lock:
            # Load default config (file or built-in fallback). Built-in
            # defaults also apply when the file is missing OR unparseable,
            # so a corrupt YAML never leaves the app without configuration.
            self._config = self._load_yaml(self._config_path)
            if not self._config:
                self._config = self._builtin_defaults()

            # Override with user config if exists (and not disabled)
            if self._use_user_config and self._user_config_path.exists():
                user_config = self._load_yaml(self._user_config_path, required=True)
                self._config = self._deep_merge(self._config, user_config)

            # Expand environment variables and paths
            self._config = self._expand_paths(self._config)

            self._loaded = True
            return self._config

    def _builtin_defaults(self) -> dict[str, Any]:
        """Built-in defaults used when no YAML file is available (installed packages)."""
        return {
            'core': {
                'min_delay': 2, 'normal_delay_min': 5, 'normal_delay_max': 20,
                'long_delay_min': 30, 'long_delay_max': 60, 'long_delay_probability': 0.1,
                'max_actions_per_session': 0, 'dry_run': False, 'log_level': 'INFO',
                'persist_logs': True,
                'log_dir': '~/.local/share/relentless-image-persistence/logs',
            },
            'image': {
                'source_path': '',
                'allowed_formats': ['png', 'jpg', 'jpeg', 'gif', 'bmp', 'webp', 'tiff'],
                'max_size_mb': 50, 'copy_on_startup': True, 'verify_clipboard': True,
                'preferred_viewer': '',
            },
            'destinations': {
                'clipboard': True, 'applications': True, 'browser': True,
                'file_system': True, 'notifications': True, 'widgets': False,
            },
            'discovery': {
                'scan_interval': 300, 'cache_enabled': True,
                'cache_path': '~/.local/share/relentless-image-persistence/discovered_apps.json',
                'min_confidence': 0.6, 'excluded_apps': [], 'excluded_windows': [],
                'preferred_apps': [],
            },
            'browser': {
                'enabled': True, 'preferred': 'auto', 'reuse_sessions': True,
                'local_only': True,
                'local_destinations': ['data:image/*', 'file://*', 'http://localhost*',
                                       'http://127.0.0.1*', 'https://localhost*'],
                'actions': ['new_tab_image', 'new_tab_data_url', 'html_file', 'local_editor'],
                'new_tab_delay': 1,
            },
            'clipboard': {'use_history': True, 'monitor': True, 'clear_on_stop': False, 'check_interval': 1},
            'scheduling': {
                'randomize': True, 'jitter': 0.3, 'pause_on_user_activity': True,
                'idle_threshold': 10, 'max_concurrent': 3,
            },
            'ui': {'type': 'tui', 'show_notifications': True, 'notification_duration': 3,
                   'theme': 'auto', 'update_interval': 1},
            'platform': {
                'linux': {'use_xdotool': True, 'use_xclip': True, 'use_wmctrl': True,
                          'use_ydotool': False, 'detect_de': True},
                'macos': {'use_osascript': True, 'use_pbcopy': True, 'use_accessibility': True},
                'windows': {'use_powershell': True, 'use_clipboard_api': True, 'use_uiautomation': True},
            },
            'safety': {
                'protected_processes': ['systemd', 'init', 'kernel', 'Xorg', 'wayland'],
                'max_memory_mb': 500, 'max_cpu_percent': 10,
                'emergency_stop': 'ctrl+shift+esc', 'confirm_destructive': True,
                'respect_exclusions': True,
            },
        }

    def _load_yaml(self, path: Path, required: bool = False) -> dict[str, Any]:
        """Load YAML file safely, logging (not swallowing) parse errors."""
        try:
            with open(path) as f:
                data = yaml.safe_load(f)
                if data is None:
                    return {}
                if not isinstance(data, dict):
                    logger.error(f"Config {path} must contain a mapping, got {type(data).__name__}")
                    return {}
                return data
        except FileNotFoundError:
            if required:
                logger.error(f"Required config file not found: {path}")
            return {}
        except yaml.YAMLError as e:
            logger.error(f"Invalid YAML in {path}: {e}")
            return {}
        except OSError as e:
            logger.error(f"Cannot read config {path}: {e}")
            return {}

    def _deep_merge(self, base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
        """Deep merge two dictionaries."""
        result = copy.deepcopy(base)
        for key, value in override.items():
            if key in result and isinstance(result[key], dict) and isinstance(value, dict):
                result[key] = self._deep_merge(result[key], value)
            else:
                result[key] = copy.deepcopy(value)
        return result

    def _expand_paths(self, config: dict[str, Any]) -> dict[str, Any]:
        """Expand ~ and environment variables in paths."""
        def expand_value(value):
            if isinstance(value, str):
                return os.path.expandvars(os.path.expanduser(value))
            elif isinstance(value, dict):
                return {k: expand_value(v) for k, v in value.items()}
            elif isinstance(value, list):
                return [expand_value(v) for v in value]
            return value

        return expand_value(config)

    def save_user_config(self, config: dict[str, Any]) -> bool:
        """Save configuration to user config file."""
        with self._lock:
            try:
                self._user_config_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self._user_config_path, 'w') as f:
                    yaml.dump(config, f, default_flow_style=False, sort_keys=False)
                self._config = self._deep_merge(self._config, config)
                return True
            except Exception:
                return False

    def get(self, key: str, default: Any = None) -> Any:
        """Get a configuration value by dot-notation key."""
        with self._lock:
            if not self._loaded:
                self.load()

            keys = key.split('.')
            value = self._config
            for k in keys:
                if isinstance(value, dict) and k in value:
                    value = value[k]
                else:
                    return default
            return value

    def set(self, key: str, value: Any) -> None:
        """Set a configuration value by dot-notation key."""
        with self._lock:
            if not self._loaded:
                self.load()

            keys = key.split('.')
            target = self._config
            for k in keys[:-1]:
                if k not in target:
                    target[k] = {}
                target = target[k]
            target[keys[-1]] = value

    @property
    def core(self) -> CoreConfig:
        """Get core configuration as typed object."""
        data = self.get('core', {})
        return CoreConfig(**_filter_dataclass(CoreConfig, data))

    @property
    def image(self) -> ImageConfig:
        """Get image configuration as typed object."""
        data = self.get('image', {})
        return ImageConfig(**_filter_dataclass(ImageConfig, data))

    @property
    def destinations(self) -> DestinationsConfig:
        """Get destinations configuration as typed object."""
        data = self.get('destinations', {})
        return DestinationsConfig(**_filter_dataclass(DestinationsConfig, data))

    @property
    def discovery(self) -> DiscoveryConfig:
        """Get discovery configuration as typed object."""
        data = self.get('discovery', {})
        return DiscoveryConfig(**_filter_dataclass(DiscoveryConfig, data))

    @property
    def browser(self) -> BrowserConfig:
        """Get browser configuration as typed object."""
        data = self.get('browser', {})
        return BrowserConfig(**_filter_dataclass(BrowserConfig, data))

    @property
    def clipboard(self) -> ClipboardConfig:
        """Get clipboard configuration as typed object."""
        data = self.get('clipboard', {})
        return ClipboardConfig(**_filter_dataclass(ClipboardConfig, data))

    @property
    def scheduling(self) -> SchedulingConfig:
        """Get scheduling configuration as typed object."""
        data = self.get('scheduling', {})
        return SchedulingConfig(**_filter_dataclass(SchedulingConfig, data))

    @property
    def ui(self) -> UIConfig:
        """Get UI configuration as typed object."""
        data = self.get('ui', {})
        return UIConfig(**_filter_dataclass(UIConfig, data))

    @property
    def platform(self) -> PlatformConfig:
        """Get platform configuration as typed object."""
        data = self.get('platform', {})
        return PlatformConfig(**_filter_dataclass(PlatformConfig, data))

    @property
    def safety(self) -> SafetyConfig:
        """Get safety configuration as typed object."""
        data = self.get('safety', {})
        return SafetyConfig(**_filter_dataclass(SafetyConfig, data))

    def get_timing_config(self) -> TimingConfig:
        """Get timing configuration as TimingConfig object."""
        core = self.core
        scheduling = self.scheduling
        return TimingConfig(
            min_delay=core.min_delay,
            normal_min=core.normal_delay_min,
            normal_max=core.normal_delay_max,
            long_min=core.long_delay_min,
            long_max=core.long_delay_max,
            long_probability=core.long_delay_probability,
            jitter=scheduling.jitter,
            randomize=scheduling.randomize
        )

    def get_platform_config(self, platform: Platform) -> dict[str, Any]:
        """Get platform-specific configuration.

        Note: Platform enum values are OS identifiers ("darwin", "win32")
        while the config sections are named "macos"/"windows", so an
        explicit mapping is required.
        """
        platform_key = PLATFORM_CONFIG_KEYS.get(platform)
        if platform_key is None:
            return {}
        return self.get(f'platform.{platform_key}', {}) or {}

    def apply_overrides(self, overrides: dict[str, Any]) -> dict[str, Any]:
        """Apply in-memory overrides (e.g. from CLI flags) without writing to disk."""
        with self._lock:
            if not self._loaded:
                self.load()
            self._config = self._deep_merge(self._config, overrides)
            return self._config

    def validate(self) -> list[str]:
        """Validate configuration and return list of errors."""
        errors = []

        # Validate image source
        if not self.image.source_path:
            errors.append("Image source_path is required")
        else:
            path = Path(self.image.source_path).expanduser()
            if not path.exists():
                errors.append(f"Image file not found: {path}")

        # Validate timing values
        core = self.core
        if core.min_delay < 0:
            errors.append("min_delay must be >= 0")
        if core.normal_delay_min > core.normal_delay_max:
            errors.append("normal_delay_min must be <= normal_delay_max")
        if core.long_delay_min > core.long_delay_max:
            errors.append("long_delay_min must be <= long_delay_max")
        if not 0 <= core.long_delay_probability <= 1:
            errors.append("long_delay_probability must be between 0 and 1")

        # Validate scheduling
        sched = self.scheduling
        if not 0 <= sched.jitter <= 1:
            errors.append("jitter must be between 0 and 1")
        if sched.max_concurrent < 1:
            errors.append("max_concurrent must be >= 1")

        # Validate discovery
        disc = self.discovery
        if not 0 <= disc.min_confidence <= 1:
            errors.append("min_confidence must be between 0 and 1")
        if self.get('discovery.scan_interval', 300) < 0:
            errors.append("discovery.scan_interval must be >= 0")

        # Validate logging
        if core.log_level.upper() not in ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'):
            errors.append(f"Invalid log_level: {core.log_level}")

        # Validate scheduling extras
        sched_raw = self.get('scheduling', {}) or {}
        action_timeout = sched_raw.get('action_timeout', 60.0)
        if not isinstance(action_timeout, (int, float)) or action_timeout <= 0:
            errors.append("scheduling.action_timeout must be a positive number")
        max_retries = sched_raw.get('max_retries', 1)
        if not isinstance(max_retries, int) or max_retries < 0:
            errors.append("scheduling.max_retries must be a non-negative integer")

        return errors

    def to_dict(self) -> dict[str, Any]:
        """Return current configuration as dictionary."""
        with self._lock:
            return copy.deepcopy(self._config)


# Global config manager instance
_config_manager: ConfigManager | None = None


def get_config_manager(config_path: Path | None = None, user_config_path: Path | None = None,
                       use_user_config: bool = True) -> ConfigManager:
    """Get or create the global config manager.

    If a manager already exists but is bound to different paths or options,
    a fresh manager is created so callers never silently receive another
    caller's configuration.
    """
    global _config_manager
    if _config_manager is not None:
        same = (
            _config_manager._config_path == (config_path or _config_manager._config_path)
            and _config_manager._user_config_path == (user_config_path or _config_manager._user_config_path)
            and _config_manager._use_user_config == use_user_config
        )
        if same:
            return _config_manager
        logger.debug("Config manager requested with different options; creating a new instance")
    _config_manager = ConfigManager(config_path, user_config_path, use_user_config)
    return _config_manager


def reset_config_manager() -> None:
    """Reset the global config manager (used by tests and tooling)."""
    global _config_manager
    _config_manager = None


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    """Load and return configuration."""
    return get_config_manager(config_path).load()
