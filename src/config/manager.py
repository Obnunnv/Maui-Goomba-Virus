"""
Configuration management for Relentless Image Persistence Automation.
"""
from __future__ import annotations
import os
import yaml
from pathlib import Path
from typing import Any, Dict, Optional, List
from dataclasses import dataclass, field, asdict
import threading
import copy

from ..core.types import (
    Platform, DestinationType, InteractionMethod, 
    TimingConfig, ApplicationCapability
)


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
    allowed_formats: List[str] = field(default_factory=lambda: ["png", "jpg", "jpeg", "gif", "bmp", "webp", "tiff"])
    max_size_mb: int = 50
    copy_on_startup: bool = True
    verify_clipboard: bool = True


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
    excluded_apps: List[str] = field(default_factory=list)
    excluded_windows: List[str] = field(default_factory=list)
    preferred_apps: List[str] = field(default_factory=list)


@dataclass
class BrowserConfig:
    enabled: bool = True
    preferred: str = "auto"
    reuse_sessions: bool = True
    local_only: bool = True
    local_destinations: List[str] = field(default_factory=lambda: [
        "data:image/*", "file://*", "http://localhost*", 
        "http://127.0.0.1*", "https://localhost*"
    ])
    actions: List[str] = field(default_factory=lambda: [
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


@dataclass
class UIConfig:
    type: str = "tui"
    show_notifications: bool = True
    notification_duration: int = 3
    theme: str = "auto"
    update_interval: float = 1.0


@dataclass
class PlatformConfig:
    linux: Dict[str, Any] = field(default_factory=lambda: {
        "use_xdotool": True,
        "use_xclip": True,
        "use_wmctrl": True,
        "use_ydotool": False,
        "detect_de": True
    })
    macos: Dict[str, Any] = field(default_factory=lambda: {
        "use_osascript": True,
        "use_pbcopy": True,
        "use_accessibility": True
    })
    windows: Dict[str, Any] = field(default_factory=lambda: {
        "use_powershell": True,
        "use_clipboard_api": True,
        "use_uiautomation": True
    })


@dataclass
class SafetyConfig:
    protected_processes: List[str] = field(default_factory=lambda: [
        "systemd", "init", "kernel", "Xorg", "wayland"
    ])
    max_memory_mb: int = 500
    max_cpu_percent: int = 10
    emergency_stop: str = "ctrl+shift+esc"
    confirm_destructive: bool = True
    respect_exclusions: bool = True


class ConfigManager:
    """Manages configuration loading, saving, and validation."""
    
    def __init__(self, config_path: Optional[Path] = None, user_config_path: Optional[Path] = None):
        # Fix: resolve default config independent of the current working
        # directory. Order: explicit path > project-root default.yaml
        # (development / editable installs) > packaged default.yaml
        # (non-editable installs) > user config dir.
        if config_path is None:
            project_config = Path(__file__).resolve().parent.parent.parent / "config" / "default.yaml"
            package_config = Path(__file__).resolve().parent / "default.yaml"
            if project_config.exists():
                config_path = project_config
            elif package_config.exists():
                config_path = package_config
            else:
                config_path = Path.home() / ".config" / "relentless-image-persistence" / "default.yaml"
        
        self._config_path = config_path
        self._user_config_path = user_config_path or Path("~/.config/relentless-image-persistence/config.yaml").expanduser()
        self._lock = threading.RLock()
        self._config: Dict[str, Any] = {}
        self._loaded = False
    
    def load(self) -> Dict[str, Any]:
        """Load configuration from files."""
        with self._lock:
            # Load default config
            self._config = self._load_yaml(self._config_path)
            
            # Override with user config if exists
            if self._user_config_path.exists():
                user_config = self._load_yaml(self._user_config_path)
                self._config = self._deep_merge(self._config, user_config)
            
            # Expand environment variables and paths
            self._config = self._expand_paths(self._config)
            
            self._loaded = True
            return self._config
    
    def _load_yaml(self, path: Path) -> Dict[str, Any]:
        """Load YAML file safely."""
        try:
            with open(path, 'r') as f:
                return yaml.safe_load(f) or {}
        except Exception:
            return {}
    
    def _deep_merge(self, base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
        """Deep merge two dictionaries."""
        result = copy.deepcopy(base)
        for key, value in override.items():
            if key in result and isinstance(result[key], dict) and isinstance(value, dict):
                result[key] = self._deep_merge(result[key], value)
            else:
                result[key] = copy.deepcopy(value)
        return result
    
    def _expand_paths(self, config: Dict[str, Any]) -> Dict[str, Any]:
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
    
    def save_user_config(self, config: Dict[str, Any]) -> bool:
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
        return CoreConfig(**data)
    
    @property
    def image(self) -> ImageConfig:
        """Get image configuration as typed object."""
        data = self.get('image', {})
        return ImageConfig(**data)
    
    @property
    def destinations(self) -> DestinationsConfig:
        """Get destinations configuration as typed object."""
        data = self.get('destinations', {})
        return DestinationsConfig(**data)
    
    @property
    def discovery(self) -> DiscoveryConfig:
        """Get discovery configuration as typed object."""
        data = self.get('discovery', {})
        return DiscoveryConfig(**data)
    
    @property
    def browser(self) -> BrowserConfig:
        """Get browser configuration as typed object."""
        data = self.get('browser', {})
        return BrowserConfig(**data)
    
    @property
    def clipboard(self) -> ClipboardConfig:
        """Get clipboard configuration as typed object."""
        data = self.get('clipboard', {})
        return ClipboardConfig(**data)
    
    @property
    def scheduling(self) -> SchedulingConfig:
        """Get scheduling configuration as typed object."""
        data = self.get('scheduling', {})
        return SchedulingConfig(**data)
    
    @property
    def ui(self) -> UIConfig:
        """Get UI configuration as typed object."""
        data = self.get('ui', {})
        return UIConfig(**data)
    
    @property
    def platform(self) -> PlatformConfig:
        """Get platform configuration as typed object."""
        data = self.get('platform', {})
        return PlatformConfig(**data)
    
    @property
    def safety(self) -> SafetyConfig:
        """Get safety configuration as typed object."""
        data = self.get('safety', {})
        return SafetyConfig(**data)
    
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
    
    def get_platform_config(self, platform: Platform) -> Dict[str, Any]:
        """Get platform-specific configuration."""
        platform_key = platform.value
        return self.get(f'platform.{platform_key}', {})
    
    def validate(self) -> List[str]:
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
        
        return errors
    
    def to_dict(self) -> Dict[str, Any]:
        """Return current configuration as dictionary."""
        with self._lock:
            return copy.deepcopy(self._config)


# Global config manager instance
_config_manager: Optional[ConfigManager] = None


def get_config_manager(config_path: Optional[Path] = None, user_config_path: Optional[Path] = None) -> ConfigManager:
    """Get or create the global config manager."""
    global _config_manager
    if _config_manager is None:
        _config_manager = ConfigManager(config_path, user_config_path)
    return _config_manager


def load_config(config_path: Optional[Path] = None) -> Dict[str, Any]:
    """Load and return configuration."""
    return get_config_manager(config_path).load()