"""
Core type definitions for Relentless Image Persistence Automation.
"""
from __future__ import annotations

import enum
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


class Platform(enum.Enum):
    """Supported operating systems."""
    LINUX = "linux"
    MACOS = "darwin"
    WINDOWS = "win32"
    UNKNOWN = "unknown"


class DestinationType(enum.Enum):
    """Types of image destinations."""
    CLIPBOARD = "clipboard"
    APPLICATION = "application"
    BROWSER = "browser"
    FILE_SYSTEM = "file_system"
    NOTIFICATION = "notification"
    WIDGET = "widget"
    CUSTOM = "custom"


class InteractionMethod(enum.Enum):
    """Methods for introducing images to destinations."""
    CLIPBOARD_PASTE = "clipboard_paste"
    DRAG_AND_DROP = "drag_and_drop"
    IMPORT_MENU = "import_menu"
    API_CALL = "api_call"
    FILE_WRITE = "file_write"
    DATA_URL = "data_url"
    HTML_INJECTION = "html_injection"
    SCREENSHOT_OVERLAY = "screenshot_overlay"
    PRINT_TO_FILE = "print_to_file"
    SET_WALLPAPER = "set_wallpaper"
    CUSTOM = "custom"


class ActionStatus(enum.Enum):
    """Status of an automation action."""
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


class ApplicationCapability(enum.Enum):
    """Capabilities of discovered applications."""
    IMAGE_PASTE = "image_paste"
    IMAGE_IMPORT = "image_import"
    DRAG_DROP = "drag_drop"
    API_ACCESS = "api_access"
    FILE_OPEN = "file_open"
    EMBED_DISPLAY = "embed_display"
    UNKNOWN = "unknown"


@dataclass
class ImageInfo:
    """Information about the source image."""
    path: Path
    format: str
    size_bytes: int
    width: int
    height: int
    mime_type: str
    data_url: str | None = None
    checksum: str | None = None

    def __post_init__(self):
        self.path = Path(self.path).expanduser().resolve()


@dataclass
class Destination:
    """Represents a target destination for image placement."""
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    name: str = ""
    type: DestinationType = DestinationType.CUSTOM
    application_name: str = ""
    window_title: str = ""
    process_id: int | None = None
    window_id: str | None = None
    capabilities: set[ApplicationCapability] = field(default_factory=set)
    preferred_methods: list[InteractionMethod] = field(default_factory=list)
    confidence: float = 0.0  # 0.0-1.0
    last_success: datetime | None = None
    last_attempt: datetime | None = None
    success_count: int = 0
    failure_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    excluded: bool = False

    @property
    def success_rate(self) -> float:
        total = self.success_count + self.failure_count
        return self.success_count / total if total > 0 else 0.0

    def can_use_method(self, method: InteractionMethod) -> bool:
        return method in self.preferred_methods or not self.preferred_methods


@dataclass
class ApplicationInfo:
    """Information about a discovered application."""
    name: str
    executable: str
    path: Path
    version: str | None = None
    capabilities: set[ApplicationCapability] = field(default_factory=set)
    supported_formats: list[str] = field(default_factory=list)
    window_class: str | None = None
    desktop_file: str | None = None
    bundle_id: str | None = None  # macOS
    app_id: str | None = None  # Windows
    confidence: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class AutomationAction:
    """Represents a single automation action."""
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    destination: Destination | None = None
    method: InteractionMethod = InteractionMethod.CUSTOM
    image: ImageInfo | None = None
    status: ActionStatus = ActionStatus.PENDING
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    dry_run: bool = False

    @property
    def duration(self) -> float | None:
        if self.started_at and self.completed_at:
            return (self.completed_at - self.started_at).total_seconds()
        return None


@dataclass
class TimingConfig:
    """Timing configuration for automation."""
    min_delay: float = 2.0
    normal_min: float = 5.0
    normal_max: float = 20.0
    long_min: float = 30.0
    long_max: float = 60.0
    long_probability: float = 0.1
    jitter: float = 0.3
    randomize: bool = True

    def get_next_delay(self) -> float:
        """Calculate the next delay with randomization."""
        import random

        jitter_factor = (1.0 + random.uniform(-self.jitter, self.jitter)) if self.randomize else 1.0

        if random.random() < self.long_probability:
            base = random.uniform(self.long_min, self.long_max)
        else:
            base = random.uniform(self.normal_min, self.normal_max)

        return max(self.min_delay, base * jitter_factor)


@dataclass
class SessionStats:
    """Statistics for the current automation session."""
    session_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    started_at: datetime = field(default_factory=datetime.now)
    stopped_at: datetime | None = None
    total_actions: int = 0
    successful_actions: int = 0
    failed_actions: int = 0
    skipped_actions: int = 0
    destinations_used: set[str] = field(default_factory=set)
    applications_targeted: set[str] = field(default_factory=set)
    errors: list[str] = field(default_factory=list)

    @property
    def success_rate(self) -> float:
        if self.total_actions == 0:
            return 0.0
        return self.successful_actions / self.total_actions

    @property
    def duration(self) -> float | None:
        if self.stopped_at:
            return (self.stopped_at - self.started_at).total_seconds()
        return (datetime.now() - self.started_at).total_seconds()


class PlatformAdapter(ABC):
    """Abstract base class for platform-specific implementations."""

    @property
    @abstractmethod
    def platform(self) -> Platform:
        """Return the platform this adapter supports."""
        pass

    @abstractmethod
    async def initialize(self) -> bool:
        """Initialize the platform adapter. Returns success."""
        pass

    @abstractmethod
    async def cleanup(self) -> None:
        """Clean up resources."""
        pass

    @abstractmethod
    async def get_clipboard_image(self) -> bytes | None:
        """Get image data from clipboard."""
        pass

    @abstractmethod
    async def set_clipboard_image(self, image_data: bytes, mime_type: str) -> bool:
        """Set image data to clipboard."""
        pass

    @abstractmethod
    async def paste(self, target_window: str | None = None) -> bool:
        """Simulate paste operation."""
        pass

    @abstractmethod
    async def get_active_window(self) -> dict[str, Any] | None:
        """Get information about the active window."""
        pass

    @abstractmethod
    async def list_windows(self) -> list[dict[str, Any]]:
        """List all visible windows."""
        pass

    @abstractmethod
    async def focus_window(self, window_id: str) -> bool:
        """Focus a specific window."""
        pass

    @abstractmethod
    async def send_keys(self, keys: str, target_window: str | None = None) -> bool:
        """Send keystrokes to a window."""
        pass

    @abstractmethod
    async def drag_drop_file(self, file_path: Path, target_window: str) -> bool:
        """Drag and drop a file to a window."""
        pass

    @abstractmethod
    async def take_screenshot(self, region: tuple | None = None) -> bytes | None:
        """Take a screenshot."""
        pass

    # -- Optional capabilities (default: unsupported) ------------------------

    #: Whether this adapter can perform genuine drag-and-drop.
    supports_drag_drop: bool = False

    async def open_file(self, file_path: Path, app: str = "") -> bool:
        """Open a file with the system default (or a specified) application.

        Adapters override this with a native mechanism (xdg-open, open,
        Invoke-Item). The default implementation reports unsupported.

        Args:
            file_path: File to open.
            app: Optional application name/path to open it with; empty means
                the system default.
        """
        return False

    @abstractmethod
    async def show_notification(self, title: str, message: str, image_path: Path | None = None) -> bool:
        """Show a desktop notification with optional image."""
        pass


class DestinationProvider(ABC):
    """Abstract base class for destination providers."""

    @property
    @abstractmethod
    def destination_type(self) -> DestinationType:
        """Type of destinations this provider handles."""
        pass

    @abstractmethod
    async def discover(self) -> list[Destination]:
        """Discover available destinations of this type."""
        pass

    @abstractmethod
    async def test_destination(self, destination: Destination, image: ImageInfo) -> bool:
        """Test if a destination works with the given image."""
        pass

    @abstractmethod
    async def execute(self, destination: Destination, image: ImageInfo, method: InteractionMethod) -> AutomationAction:
        """Execute an action on the destination."""
        pass

    @abstractmethod
    async def cleanup_destination(self, destination: Destination) -> None:
        """Clean up after using a destination."""
        pass


class BrowserAutomation(ABC):
    """Abstract base class for browser automation."""

    @abstractmethod
    async def initialize(self) -> bool:
        """Initialize browser automation."""
        pass

    @abstractmethod
    async def cleanup(self) -> None:
        """Clean up browser resources."""
        pass

    @abstractmethod
    async def new_tab(self, url: str = "about:blank") -> bool:
        """Open a new tab."""
        pass

    @abstractmethod
    async def navigate(self, url: str) -> bool:
        """Navigate to a URL."""
        pass

    @abstractmethod
    async def inject_image(self, image: ImageInfo, selector: str | None = None) -> bool:
        """Inject an image into the current page."""
        pass

    @abstractmethod
    async def create_data_url_page(self, image: ImageInfo) -> bool:
        """Create a page displaying the image via data URL."""
        pass

    @abstractmethod
    async def get_tabs(self) -> list[dict[str, Any]]:
        """Get list of open tabs."""
        pass

    @abstractmethod
    async def close_tab(self, tab_id: str) -> bool:
        """Close a specific tab."""
        pass
