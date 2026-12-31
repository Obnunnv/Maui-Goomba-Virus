"""
Destination providers for Relentless Image Persistence Automation.

Providers translate registry destinations into concrete actions:
- ClipboardProvider: place the image on the system clipboard.
- ApplicationProvider: target open application windows (paste / open-with).
- BrowserProvider: display the image in a Chromium browser via CDP.
- FileSystemProvider: persist copies to disk with retention + dedupe.
- NotificationProvider: show a desktop notification with the image.
- WallpaperProvider: set the desktop wallpaper (cross-platform).

Design rules:
- Never report success for an action that did not happen (no fake pastes).
- Share one ClipboardManager instance instead of spawning a monitor per action.
- Honour user exclusions (discovery.excluded_apps / excluded_windows) and
  safety.protected_processes before targeting anything.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..clipboard.manager import ClipboardManager

from ..core.types import (
    ActionStatus,
    ApplicationCapability,
    AutomationAction,
    Destination,
    DestinationProvider,
    DestinationType,
    ImageInfo,
    InteractionMethod,
)
from ..platform_adapter import Platform, get_current_platform
from ..utils.logging import get_logger
from ..utils.subprocess import run_cmd

logger = get_logger(__name__)


def _action_failed(destination: Destination, method: InteractionMethod,
                   image: ImageInfo, error: str) -> AutomationAction:
    """Build a failed action with standard fields."""
    return AutomationAction(
        destination=destination,
        method=method,
        image=image,
        status=ActionStatus.FAILED,
        error=error,
    )


class ClipboardProvider(DestinationProvider):
    """Provider for clipboard destinations."""

    def __init__(self, clipboard_manager=None):
        # A shared manager is injected by the engine; fall back to a private one.
        self._shared = clipboard_manager
        self._private = None

    async def _get_manager(self):
        if self._shared is not None:
            return self._shared
        if self._private is None:
            from ..clipboard.manager import ClipboardManager
            self._private = ClipboardManager({})
            await self._private.initialize()
        return self._private

    @property
    def destination_type(self) -> DestinationType:
        return DestinationType.CLIPBOARD

    async def discover(self) -> list[Destination]:
        """Discover clipboard as a destination."""
        manager = await self._get_manager()
        caps = manager.capabilities
        available = bool(caps and caps.supports_images)
        return [
            Destination(
                id="system_clipboard",
                name="System Clipboard",
                type=DestinationType.CLIPBOARD,
                application_name="System",
                capabilities={ApplicationCapability.IMAGE_PASTE},
                preferred_methods=[InteractionMethod.CLIPBOARD_PASTE],
                confidence=1.0 if available else 0.3,
                metadata={'persistent': True, 'dynamic': False,
                          'available': available},
            )
        ]

    async def test_destination(self, destination: Destination, image: ImageInfo) -> bool:
        """Test clipboard destination."""
        manager = await self._get_manager()
        caps = manager.capabilities
        return bool(caps and caps.supports_images)

    async def execute(self, destination: Destination, image: ImageInfo, method: InteractionMethod) -> AutomationAction:
        """Execute clipboard action."""
        action = AutomationAction(
            destination=destination,
            method=method,
            image=image,
            status=ActionStatus.RUNNING
        )

        try:
            manager = await self._get_manager()
            success = await manager.set_image(image)

            action.status = ActionStatus.SUCCESS if success else ActionStatus.FAILED
            if not success:
                action.error = "Failed to set clipboard image"
                # Clipboard tools missing/broken is fatal for this destination;
                # retrying with other methods is pointless.
                action.metadata['fatal'] = True
        except Exception as e:
            action.status = ActionStatus.FAILED
            action.error = str(e)

        return action

    async def cleanup_destination(self, destination: Destination) -> None:
        """Cleanup clipboard destination."""
        pass


class ApplicationProvider(DestinationProvider):
    """Provider for application destinations (open windows)."""

    def __init__(self, platform_adapter, config: dict[str, Any], clipboard_manager=None,
                 known_image_apps=None):
        self._adapter = platform_adapter
        self._config = config
        self._shared_clipboard = clipboard_manager
        self._private_clipboard: ClipboardManager | None = None
        discovery = config.get('discovery', {}) or {}
        self._excluded_apps = [str(a).lower() for a in discovery.get('excluded_apps', [])]
        self._excluded_windows = [str(w).lower() for w in discovery.get('excluded_windows', [])]
        self._preferred_apps = [str(a).lower() for a in discovery.get('preferred_apps', [])]
        self._min_confidence = float(discovery.get('min_confidence', 0.0))
        safety = config.get('safety', {}) or {}
        self._protected = [str(p).lower() for p in safety.get('protected_processes', [])]
        # Advisory set of known image-capable app names/executables.
        self._known_image_apps = {str(a).lower() for a in (known_image_apps or set()) if a}

    async def _get_clipboard(self):
        if self._shared_clipboard is not None:
            return self._shared_clipboard
        if self._private_clipboard is None:
            from ..clipboard.manager import ClipboardManager
            self._private_clipboard = ClipboardManager(self._config.get('clipboard', {}))
            await self._private_clipboard.initialize()
        return self._private_clipboard

    @property
    def destination_type(self) -> DestinationType:
        return DestinationType.APPLICATION

    def _is_excluded(self, window: dict[str, Any]) -> bool:
        """Check window against user exclusions and protected processes."""
        class_name = str(window.get('class', '')).lower()
        title = str(window.get('title', '')).lower()

        def matches_class_or_title(patterns: list[str]) -> bool:
            return any(p and (p in class_name or p in title) for p in patterns)

        if matches_class_or_title(self._protected):
            return True
        if matches_class_or_title(self._excluded_apps):
            return True
        return any(p and p in title for p in self._excluded_windows)

    def _confidence_boost(self, window: dict[str, Any]) -> float:
        """Boost confidence for user-preferred and known image-capable applications.

        User-configured preferred apps get the largest boost; windows whose
        class matches a discovered image-capable application get a smaller
        one. Purely advisory - it only influences selection order.
        """
        class_name = str(window.get('class', '')).lower()
        title = str(window.get('title', '')).lower()

        for app in self._preferred_apps:
            if app and (app in class_name or app in title):
                return 0.2

        if self._known_image_apps:
            for app in self._known_image_apps:
                if len(app) >= 3 and app in class_name:
                    return 0.15

        return 0.0

    async def discover(self) -> list[Destination]:
        """Discover application destinations from open windows."""
        destinations = []

        windows = await self._adapter.list_windows()

        for window in windows:
            if self._is_excluded(window):
                continue

            caps = self._infer_capabilities(window)
            if not caps:
                continue

            methods = self._infer_methods(window, caps)
            if not methods:
                continue

            confidence = min(1.0, 0.7 + self._confidence_boost(window))
            if confidence < self._min_confidence:
                continue

            dest = Destination(
                id=f"app_{window.get('id', 'unknown')}",
                name=window.get('title') or window.get('class') or 'Unknown Window',
                type=DestinationType.APPLICATION,
                application_name=window.get('class', 'Unknown'),
                window_title=window.get('title', ''),
                window_id=window.get('id'),
                process_id=window.get('pid'),
                capabilities=caps,
                preferred_methods=methods,
                confidence=confidence,
                metadata={'window': window, 'dynamic': True},
            )
            destinations.append(dest)

        return destinations

    def _infer_capabilities(self, window: dict[str, Any]) -> set[ApplicationCapability]:
        """Infer application capabilities from window info."""
        caps = set()
        class_name = window.get('class', '').lower()
        title = window.get('title', '').lower()

        # Text editors and IDEs
        editor_keywords = ['code', 'vim', 'nvim', 'emacs', 'gedit', 'kate', 'mousepad',
                           'notepad', 'sublime', 'atom', 'textedit', 'sublime_text']
        if any(kw in class_name for kw in editor_keywords) or any(kw in title for kw in editor_keywords):
            caps.add(ApplicationCapability.IMAGE_PASTE)
            caps.add(ApplicationCapability.FILE_OPEN)

        # Office applications
        office_keywords = ['libreoffice', 'openoffice', 'word', 'writer', 'powerpoint',
                           'impress', 'excel', 'calc', 'pages', 'keynote', 'numbers']
        if any(kw in class_name for kw in office_keywords) or any(kw in title for kw in office_keywords):
            caps.add(ApplicationCapability.IMAGE_PASTE)
            caps.add(ApplicationCapability.IMAGE_IMPORT)
            caps.add(ApplicationCapability.FILE_OPEN)

        # Browsers
        browser_keywords = ['firefox', 'chrome', 'chromium', 'edge', 'brave', 'vivaldi',
                            'safari', 'browser', 'navigator']
        if any(kw in class_name for kw in browser_keywords):
            caps.add(ApplicationCapability.IMAGE_PASTE)
            caps.add(ApplicationCapability.DRAG_DROP)

        # Image editors
        image_keywords = ['gimp', 'krita', 'inkscape', 'paint', 'photoshop', 'affinity',
                          'pixelmator', 'acorn', 'sketch', 'preview', 'eog', 'image']
        if any(kw in class_name for kw in image_keywords) or any(kw in title for kw in image_keywords):
            caps.add(ApplicationCapability.IMAGE_PASTE)
            caps.add(ApplicationCapability.IMAGE_IMPORT)
            caps.add(ApplicationCapability.DRAG_DROP)
            caps.add(ApplicationCapability.FILE_OPEN)

        # Note taking
        note_keywords = ['obsidian', 'notion', 'joplin', 'onenote', 'evernote',
                         'standardnotes', 'notes', 'logseq', 'bear']
        if any(kw in class_name for kw in note_keywords) or any(kw in title for kw in note_keywords):
            caps.add(ApplicationCapability.IMAGE_PASTE)
            caps.add(ApplicationCapability.DRAG_DROP)

        # Communication
        comm_keywords = ['slack', 'discord', 'telegram', 'signal', 'teams', 'skype',
                         'whatsapp', 'element', 'thunderbird']
        if any(kw in class_name for kw in comm_keywords):
            caps.add(ApplicationCapability.IMAGE_PASTE)
            caps.add(ApplicationCapability.DRAG_DROP)

        # Image viewers / media players
        viewer_keywords = ['feh', 'sxiv', 'mpv', 'vlc', 'gwenview', 'ristretto', 'nomacs',
                           'xviewer', 'mirage', 'geeqie', 'qimgv', 'nsxiv', 'viewer']
        if any(kw in class_name for kw in viewer_keywords):
            caps.add(ApplicationCapability.FILE_OPEN)
            caps.add(ApplicationCapability.EMBED_DISPLAY)

        # Wallpaper-capable terminals and file managers can open files too
        file_manager_keywords = ['nautilus', 'dolphin', 'thunar', 'pcmanfm', 'nemo',
                                 'caja', 'explorer', 'finder']
        if any(kw in class_name for kw in file_manager_keywords):
            caps.add(ApplicationCapability.FILE_OPEN)

        # Default: assume paste might work
        if not caps:
            caps.add(ApplicationCapability.IMAGE_PASTE)

        return caps

    def _infer_methods(self, window: dict[str, Any], caps: set[ApplicationCapability]) -> list[InteractionMethod]:
        """Infer interaction methods that this adapter can actually perform."""
        methods = []

        if ApplicationCapability.IMAGE_PASTE in caps:
            methods.append(InteractionMethod.CLIPBOARD_PASTE)

        # Only offer drag-and-drop when the adapter genuinely supports it.
        if ApplicationCapability.DRAG_DROP in caps and getattr(self._adapter, 'supports_drag_drop', False):
            methods.append(InteractionMethod.DRAG_AND_DROP)

        if ApplicationCapability.FILE_OPEN in caps:
            # FILE_WRITE now means: persist a copy and open it with the default app.
            methods.append(InteractionMethod.FILE_WRITE)

        return methods

    async def test_destination(self, destination: Destination, image: ImageInfo) -> bool:
        """Test application destination by checking the window still exists."""
        if destination.window_id:
            windows = await self._adapter.list_windows()
            return any(str(w.get('id')) == str(destination.window_id) for w in windows)
        return False

    async def execute(self, destination: Destination, image: ImageInfo, method: InteractionMethod) -> AutomationAction:
        """Execute application action."""
        action = AutomationAction(
            destination=destination,
            method=method,
            image=image,
            status=ActionStatus.RUNNING
        )

        try:
            # Verify the window still exists before acting on it.
            if destination.window_id:
                windows = await self._adapter.list_windows()
                if not any(str(w.get('id')) == str(destination.window_id) for w in windows):
                    action.status = ActionStatus.FAILED
                    action.error = "Target window no longer exists"
                    action.metadata['fatal'] = True  # registry will prune it
                    return action

                await self._adapter.focus_window(destination.window_id)
                await asyncio.sleep(0.2)

            success = False

            if method == InteractionMethod.CLIPBOARD_PASTE:
                clipboard = await self._get_clipboard()
                if await clipboard.set_image(image):
                    await asyncio.sleep(0.1)
                    success = await self._adapter.paste(destination.window_id)
                else:
                    action.error = "Clipboard set failed before paste"

            elif method == InteractionMethod.DRAG_AND_DROP:
                if not getattr(self._adapter, 'supports_drag_drop', False):
                    action.error = "Drag and drop not supported on this platform"
                    action.metadata['fatal'] = True
                elif image.path.exists():
                    success = await self._adapter.drag_drop_file(image.path, destination.window_id)

            elif method == InteractionMethod.FILE_WRITE:
                # Persist a copy next to the source and open it with the default app.
                success = await self._persist_and_open(image, destination)
            else:
                action.error = f"Method {method.value} not implemented for applications"
                action.metadata['fatal'] = True

            action.status = ActionStatus.SUCCESS if success else ActionStatus.FAILED
            if not success and not action.error:
                action.error = f"Method {method.value} failed"

        except Exception as e:
            action.status = ActionStatus.FAILED
            action.error = str(e)

        return action

    async def _persist_and_open(self, image: ImageInfo, destination: Destination) -> bool:
        """Write a copy of the image to a temp location and open it."""
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix='relentless_', suffix=f'.{image.format}', delete=False
            ) as f:
                f.write(image.path.read_bytes())
                temp_path = Path(f.name)

            opener = getattr(self._adapter, 'open_file', None)
            if opener is None:
                return False

            # Optional user-preferred viewer (image.preferred_viewer).
            preferred = str((self._config.get('image', {}) or {}).get('preferred_viewer', '') or '')
            try:
                return await opener(temp_path, preferred)
            except TypeError:
                # Adapter with the older single-argument signature.
                return await opener(temp_path)
        except OSError as e:
            logger.debug(f"Persist and open failed: {e}")
            return False
        finally:
            # Give the opened application a moment to load the file, then clean up.
            if temp_path:
                await asyncio.sleep(1.0)
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    async def cleanup_destination(self, destination: Destination) -> None:
        """Cleanup application destination."""
        pass


class BrowserProvider(DestinationProvider):
    """Provider for browser destinations."""

    def __init__(self, browser_manager, config: dict[str, Any], platform_adapter=None,
                 clipboard_manager=None):
        self._browser = browser_manager
        self._config = config
        self._adapter = platform_adapter
        self._shared_clipboard = clipboard_manager
        self._private_clipboard: ClipboardManager | None = None

    async def _get_clipboard(self):
        if self._shared_clipboard is not None:
            return self._shared_clipboard
        if self._private_clipboard is None:
            from ..clipboard.manager import ClipboardManager
            self._private_clipboard = ClipboardManager(self._config.get('clipboard', {}))
            await self._private_clipboard.initialize()
        return self._private_clipboard

    @property
    def destination_type(self) -> DestinationType:
        return DestinationType.BROWSER

    async def discover(self) -> list[Destination]:
        """Discover browser destinations."""
        destinations: list[Destination] = []

        if not self._browser.is_initialized:
            return destinations

        # Get existing tabs (dynamic: tabs come and go)
        tabs = await self._browser.automation.get_tabs()
        for tab in tabs:
            dest = Destination(
                id=f"browser_tab_{tab.get('id', 'unknown')}",
                name=f"Browser Tab: {tab.get('title') or tab.get('url') or 'Unknown'}",
                type=DestinationType.BROWSER,
                application_name="Browser",
                window_title=tab.get('title', ''),
                capabilities={ApplicationCapability.EMBED_DISPLAY, ApplicationCapability.IMAGE_PASTE},
                preferred_methods=[
                    InteractionMethod.DATA_URL,
                    InteractionMethod.HTML_INJECTION,
                ],
                confidence=0.8,
                metadata={'tab': tab, 'url': tab.get('url'), 'dynamic': True},
            )
            destinations.append(dest)

        # Add special browser actions as destinations (static)
        special_destinations = [
            Destination(
                id="browser_new_tab_image",
                name="New Tab (Image Display)",
                type=DestinationType.BROWSER,
                application_name="Browser",
                capabilities={ApplicationCapability.EMBED_DISPLAY},
                preferred_methods=[InteractionMethod.DATA_URL],
                confidence=0.9,
                metadata={'action': 'new_tab_image', 'dynamic': False},
            ),
            Destination(
                id="browser_new_tab_data_url",
                name="New Tab (HTML Page)",
                type=DestinationType.BROWSER,
                application_name="Browser",
                capabilities={ApplicationCapability.EMBED_DISPLAY},
                preferred_methods=[InteractionMethod.HTML_INJECTION],
                confidence=0.9,
                metadata={'action': 'new_tab_data_url', 'dynamic': False},
            ),
            Destination(
                id="browser_local_html",
                name="Local HTML File",
                type=DestinationType.BROWSER,
                application_name="Browser",
                capabilities={ApplicationCapability.EMBED_DISPLAY, ApplicationCapability.FILE_OPEN},
                preferred_methods=[InteractionMethod.FILE_WRITE],
                confidence=0.8,
                metadata={'action': 'local_html', 'dynamic': False},
            ),
        ]

        destinations.extend(special_destinations)
        return destinations

    async def test_destination(self, destination: Destination, image: ImageInfo) -> bool:
        """Test browser destination."""
        return self._browser.is_initialized

    async def execute(self, destination: Destination, image: ImageInfo, method: InteractionMethod) -> AutomationAction:
        """Execute browser action."""
        action = AutomationAction(
            destination=destination,
            method=method,
            image=image,
            status=ActionStatus.RUNNING
        )

        try:
            if not self._browser.is_initialized or self._browser.automation is None:
                action.status = ActionStatus.FAILED
                action.error = "Browser automation not initialized"
                action.metadata['fatal'] = True
                return action

            automation = self._browser.automation
            success = False
            meta = destination.metadata

            if meta.get('action') == 'new_tab_image' or meta.get('action') == 'new_tab_data_url':
                await automation.new_tab()
                await asyncio.sleep(self._config.get('browser', {}).get('new_tab_delay', 1.0))
                success = await automation.create_data_url_page(image)

            elif meta.get('action') == 'local_html':
                success = await self._write_and_navigate_html(automation, image)

            elif 'tab' in meta:
                # Existing tab: navigate/inject into the active page.
                if method == InteractionMethod.DATA_URL:
                    success = await automation.create_data_url_page(image)
                elif method == InteractionMethod.HTML_INJECTION:
                    success = await automation.inject_image(image)
                elif method == InteractionMethod.CLIPBOARD_PASTE:
                    success = await self._paste_into_browser(image)
                else:
                    action.error = f"Method {method.value} not supported for browser tabs"
                    action.metadata['fatal'] = True

            action.status = ActionStatus.SUCCESS if success else ActionStatus.FAILED
            if not success and not action.error:
                action.error = "Browser action failed"

        except Exception as e:
            action.status = ActionStatus.FAILED
            action.error = str(e)

        return action

    async def _write_and_navigate_html(self, automation, image: ImageInfo) -> bool:
        """Write the image page to a persistent-per-session file and navigate to it.

        The file is intentionally NOT deleted immediately: the browser may
        still be loading it. Stale files are cleaned by the browser manager.
        """
        try:
            html = self._create_image_html(image)
            cache_dir = Path(tempfile.gettempdir()) / 'relentless-image-persistence'
            cache_dir.mkdir(parents=True, exist_ok=True)
            file_path = cache_dir / f"page_{int(time.time() * 1000)}.html"
            file_path.write_text(html, encoding='utf-8')

            # Best-effort pruning of old generated pages (never touches user files).
            try:
                pages = sorted(cache_dir.glob('page_*.html'), key=lambda p: p.stat().st_mtime)
                for old in pages[:-20]:
                    old.unlink(missing_ok=True)
            except OSError:
                pass

            return await automation.navigate(file_path.as_uri())
        except OSError as e:
            logger.debug(f"Local HTML navigation failed: {e}")
            return False

    async def _paste_into_browser(self, image: ImageInfo) -> bool:
        """Paste the image into the focused browser window (real paste, no fake success)."""
        if self._adapter is None:
            return False
        clipboard = await self._get_clipboard()
        if not await clipboard.set_image(image):
            return False
        await asyncio.sleep(0.1)
        return await self._adapter.paste()

    def _create_image_html(self, image: ImageInfo) -> str:
        """Create HTML page with image."""
        data_url = (image.data_url or '').replace('"', '&quot;').replace('<', '&lt;')
        return f'''<!DOCTYPE html>
<html>
<head>
    <title>Relentless Image Persistence</title>
    <style>
        body {{ margin: 0; padding: 20px; background: #1a1a1a; display: flex; flex-direction: column; align-items: center; min-height: 100vh; font-family: sans-serif; }}
        h1 {{ color: #fff; margin-bottom: 20px; }}
        img {{ max-width: 100%; max-height: 80vh; box-shadow: 0 4px 20px rgba(0,0,0,0.5); border-radius: 8px; }}
        .info {{ color: #888; margin-top: 20px; font-size: 0.9em; }}
    </style>
</head>
<body>
    <h1>Relentless Image Persistence</h1>
    <img src="{data_url}" alt="Persisted Image" />
    <div class="info">
        {image.path.name} &bull; {image.width}&times;{image.height} &bull; {image.size_bytes:,} bytes
    </div>
</body>
</html>'''

    async def cleanup_destination(self, destination: Destination) -> None:
        """Cleanup browser destination."""
        pass


class FileSystemProvider(DestinationProvider):
    """Provider for file system destinations.

    Adds two safeguards for long sessions:
    - duplicate suppression: the same image checksum is not written twice
      (config ``file_system.skip_duplicates``, default true),
    - retention: only the newest ``file_system.max_files`` (default 200)
      generated files are kept; older *generated* files (prefix
      ``relentless_``) are deleted first. User files are never touched.
    """

    GENERATED_PREFIX = 'relentless_'

    def __init__(self, config: dict[str, Any]):
        self._config = config
        fs_config = config.get('file_system', {}) or {}
        self._output_dir = Path(fs_config.get('output_dir', '~/Pictures/RelentlessImages')).expanduser()
        self._skip_duplicates = bool(fs_config.get('skip_duplicates', True))
        self._max_files = int(fs_config.get('max_files', 200))
        self._last_checksums: dict[str, str] = {}  # destination id -> checksum

    @property
    def destination_type(self) -> DestinationType:
        return DestinationType.FILE_SYSTEM

    async def discover(self) -> list[Destination]:
        """Discover file system destinations."""
        try:
            self._output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            logger.error(f"Cannot create output directory {self._output_dir}: {e}")
            return []

        destinations = [
            Destination(
                id="fs_output_dir",
                name=f"Output Directory: {self._output_dir}",
                type=DestinationType.FILE_SYSTEM,
                application_name="File System",
                capabilities={ApplicationCapability.FILE_OPEN, ApplicationCapability.EMBED_DISPLAY},
                preferred_methods=[InteractionMethod.FILE_WRITE],
                confidence=1.0,
                metadata={'path': str(self._output_dir), 'dynamic': False},
            ),
        ]

        # Only register well-known folders when they actually exist; never
        # create stray Desktop/Pictures directories on headless systems.
        desktop = Path.home() / 'Desktop'
        if desktop.is_dir():
            destinations.append(Destination(
                id="fs_desktop",
                name="Desktop",
                type=DestinationType.FILE_SYSTEM,
                application_name="File System",
                capabilities={ApplicationCapability.FILE_OPEN},
                preferred_methods=[InteractionMethod.FILE_WRITE],
                confidence=0.9,
                metadata={'path': str(desktop), 'dynamic': False},
            ))

        pictures = Path.home() / 'Pictures'
        if pictures.is_dir():
            destinations.append(Destination(
                id="fs_pictures",
                name="Pictures Folder",
                type=DestinationType.FILE_SYSTEM,
                application_name="File System",
                capabilities={ApplicationCapability.FILE_OPEN, ApplicationCapability.EMBED_DISPLAY},
                preferred_methods=[InteractionMethod.FILE_WRITE],
                confidence=0.9,
                metadata={'path': str(pictures), 'dynamic': False},
            ))

        return destinations

    async def test_destination(self, destination: Destination, image: ImageInfo) -> bool:
        """Test file system destination."""
        path = Path(destination.metadata.get('path', ''))
        return path.exists() and os.access(path, os.W_OK)

    async def execute(self, destination: Destination, image: ImageInfo, method: InteractionMethod) -> AutomationAction:
        """Execute file system action."""
        action = AutomationAction(
            destination=destination,
            method=method,
            image=image,
            status=ActionStatus.RUNNING
        )

        try:
            dest_path = Path(destination.metadata.get('path', str(self._output_dir)))
            dest_path.mkdir(parents=True, exist_ok=True)

            # Duplicate suppression for long sessions.
            checksum = image.checksum or ''
            if self._skip_duplicates and checksum and self._last_checksums.get(destination.id) == checksum:
                action.status = ActionStatus.SKIPPED
                action.error = None
                action.metadata['skipped'] = 'duplicate'
                return action

            # Generate unique filename (timestamp + checksum prefix for traceability)
            timestamp = int(time.time() * 1000)
            tag = checksum[:8] if checksum else 'img'
            filename = f"{self.GENERATED_PREFIX}{timestamp}_{tag}.{image.format}"
            output_file = dest_path / filename

            # Avoid collisions in the same millisecond.
            counter = 0
            while output_file.exists() and counter < 100:
                output_file = dest_path / f"{self.GENERATED_PREFIX}{timestamp}_{tag}_{counter}.{image.format}"
                counter += 1

            shutil.copy2(image.path, output_file)
            if checksum:
                self._last_checksums[destination.id] = checksum

            self._enforce_retention(dest_path)

            action.status = ActionStatus.SUCCESS
            action.metadata['output_file'] = str(output_file)

        except Exception as e:
            action.status = ActionStatus.FAILED
            action.error = str(e)

        return action

    def _enforce_retention(self, dest_path: Path) -> None:
        """Delete oldest generated files beyond the retention limit."""
        if self._max_files <= 0:
            return
        try:
            generated = sorted(
                (p for p in dest_path.glob(f'{self.GENERATED_PREFIX}*') if p.is_file()),
                key=lambda p: p.stat().st_mtime,
            )
            excess = len(generated) - self._max_files
            for old in generated[:max(0, excess)]:
                try:
                    old.unlink()
                    logger.debug(f"Retention: removed {old}")
                except OSError as e:
                    logger.debug(f"Retention: could not remove {old}: {e}")
        except OSError as e:
            logger.debug(f"Retention scan failed for {dest_path}: {e}")

    async def cleanup_destination(self, destination: Destination) -> None:
        """Cleanup file system destination."""
        pass


class NotificationProvider(DestinationProvider):
    """Provider for desktop notifications."""

    def __init__(self, platform_adapter, config: dict[str, Any]):
        self._adapter = platform_adapter
        self._config = config

    @property
    def destination_type(self) -> DestinationType:
        return DestinationType.NOTIFICATION

    async def discover(self) -> list[Destination]:
        """Discover notification destinations."""
        return [
            Destination(
                id="desktop_notification",
                name="Desktop Notification",
                type=DestinationType.NOTIFICATION,
                application_name="System",
                capabilities={ApplicationCapability.EMBED_DISPLAY},
                preferred_methods=[InteractionMethod.CUSTOM],
                confidence=0.8,
                metadata={'supports_image': True, 'dynamic': False},
            )
        ]

    async def test_destination(self, destination: Destination, image: ImageInfo) -> bool:
        """Test notification destination."""
        temp_path = await self._stage_image(image)
        if temp_path is None:
            return False
        try:
            return await self._adapter.show_notification(
                "Relentless Image Persistence",
                "Test notification with image",
                temp_path
            )
        finally:
            temp_path.unlink(missing_ok=True)

    @staticmethod
    async def _stage_image(image: ImageInfo) -> Path | None:
        """Copy the image to a temp file for notification backends."""
        try:
            with tempfile.NamedTemporaryFile(
                prefix='relentless_notify_', suffix=f'.{image.format}', delete=False
            ) as f:
                f.write(image.path.read_bytes())
                return Path(f.name)
        except OSError as e:
            logger.debug(f"Could not stage image for notification: {e}")
            return None

    async def execute(self, destination: Destination, image: ImageInfo, method: InteractionMethod) -> AutomationAction:
        """Execute notification action."""
        action = AutomationAction(
            destination=destination,
            method=method,
            image=image,
            status=ActionStatus.RUNNING
        )

        temp_path = await self._stage_image(image)
        if temp_path is None:
            action.status = ActionStatus.FAILED
            action.error = "Could not stage image for notification"
            return action

        try:
            success = await self._adapter.show_notification(
                "Relentless Image Persistence",
                f"Image: {image.path.name}",
                temp_path
            )
            action.status = ActionStatus.SUCCESS if success else ActionStatus.FAILED
            if not success:
                action.error = "Notification backend rejected or failed"
        except Exception as e:
            action.status = ActionStatus.FAILED
            action.error = str(e)
        finally:
            temp_path.unlink(missing_ok=True)

        return action

    async def cleanup_destination(self, destination: Destination) -> None:
        """Cleanup notification destination."""
        pass


class WallpaperProvider(DestinationProvider):
    """Provider that sets the desktop wallpaper as a persistence destination.

    Backend selection (detected at discovery time):
    - Linux:   gsettings (GNOME), then feh / pcmanfm / nitrogen.
    - macOS:   AppleScript ``System Events`` desktop picture.
    - Windows: user32 SystemParametersInfo via PowerShell.

    The image is copied to a stable path first because most wallpaper
    backends require a persistent file (data URLs are not accepted).
    """

    def __init__(self, platform_adapter, config: dict[str, Any]):
        self._adapter = platform_adapter
        self._config = config
        wallpaper_config = config.get('wallpaper', {}) or {}
        default_path = Path('~/.local/share/relentless-image-persistence/wallpaper').expanduser()
        self._wallpaper_dir = Path(wallpaper_config.get('path', str(default_path))).expanduser()
        self._backend: str | None = None
        self._detected = False

    @property
    def destination_type(self) -> DestinationType:
        return DestinationType.WIDGET

    def detect_backend(self) -> str | None:
        """Detect which wallpaper backend is available (cached)."""
        if self._detected:
            return self._backend

        self._detected = True
        platform_name = get_current_platform()

        if platform_name == Platform.LINUX:
            # DE detection: only GNOME/Unity actually read the
            # org.gnome.desktop.background schema. XFCE uses xfconf, and
            # everything else falls back to a root-window tool (feh etc.).
            de = os.environ.get('XDG_CURRENT_DESKTOP', '').lower()
            if shutil.which('gsettings') and ('gnome' in de or 'unity' in de
                                              or (not de and shutil.which('gdbus'))):
                self._backend = 'gsettings'
            elif 'xfce' in de and shutil.which('xfconf-query'):
                self._backend = 'xfconf'
            if self._backend is None:
                for tool in ('feh', 'pcmanfm', 'nitrogen'):
                    if shutil.which(tool):
                        self._backend = tool
                        break
        elif platform_name == Platform.MACOS and shutil.which('osascript'):
            self._backend = 'osascript'
        elif platform_name == Platform.WINDOWS and (shutil.which('powershell') or shutil.which('pwsh')):
            self._backend = 'powershell'

        if self._backend:
            logger.info(f"Wallpaper backend detected: {self._backend}")
        else:
            logger.debug("No wallpaper backend detected on this system")
        return self._backend

    async def discover(self) -> list[Destination]:
        """Discover the wallpaper destination when a backend exists."""
        backend = self.detect_backend()
        if not backend:
            return []

        return [
            Destination(
                id="desktop_wallpaper",
                name="Desktop Wallpaper",
                type=DestinationType.WIDGET,
                application_name="Desktop",
                capabilities={ApplicationCapability.EMBED_DISPLAY},
                preferred_methods=[InteractionMethod.SET_WALLPAPER],
                confidence=0.85,
                metadata={'backend': backend, 'dynamic': False},
            )
        ]

    async def test_destination(self, destination: Destination, image: ImageInfo) -> bool:
        """Test wallpaper destination."""
        return self.detect_backend() is not None

    async def execute(self, destination: Destination, image: ImageInfo, method: InteractionMethod) -> AutomationAction:
        """Execute wallpaper action."""
        action = AutomationAction(
            destination=destination,
            method=method,
            image=image,
            status=ActionStatus.RUNNING
        )

        backend = self.detect_backend()
        if not backend:
            action.status = ActionStatus.FAILED
            action.error = "No wallpaper backend available"
            action.metadata['fatal'] = True
            return action

        try:
            stable_path = self._stage_wallpaper(image)
            if stable_path is None:
                action.status = ActionStatus.FAILED
                action.error = "Could not stage wallpaper file"
                return action

            success = await self._set_wallpaper(backend, stable_path)
            action.status = ActionStatus.SUCCESS if success else ActionStatus.FAILED
            if success:
                action.metadata['wallpaper_path'] = str(stable_path)
            else:
                action.error = f"Wallpaper backend '{backend}' failed"

        except Exception as e:
            action.status = ActionStatus.FAILED
            action.error = str(e)

        return action

    def _stage_wallpaper(self, image: ImageInfo) -> Path | None:
        """Copy the image to a stable wallpaper path."""
        try:
            self._wallpaper_dir.mkdir(parents=True, exist_ok=True)
            target = self._wallpaper_dir / f"wallpaper.{image.format}"
            shutil.copy2(image.path, target)
            return target
        except OSError as e:
            logger.debug(f"Wallpaper staging failed: {e}")
            return None

    async def _set_wallpaper(self, backend: str, path: Path) -> bool:
        """Dispatch to the platform-specific wallpaper setter."""
        platform_name = get_current_platform()

        if platform_name == Platform.LINUX:
            return await self._set_wallpaper_linux(backend, path)
        if platform_name == Platform.MACOS:
            return await self._set_wallpaper_macos(path)
        if platform_name == Platform.WINDOWS:
            return await self._set_wallpaper_windows(path)
        return False

    async def _set_wallpaper_linux(self, backend: str, path: Path) -> bool:
        """Set wallpaper on Linux using the detected backend."""
        uri = path.as_uri()
        if backend == 'gsettings':
            # GNOME >= 42 uses picture-uri-dark as well; set both, ignore failures.
            for key in ('picture-uri', 'picture-uri-dark'):
                await run_cmd(['gsettings', 'set', 'org.gnome.desktop.background', key, uri])
            returncode, _, _ = await run_cmd(
                ['gsettings', 'get', 'org.gnome.desktop.background', 'picture-uri']
            )
            return returncode == 0
        if backend == 'xfconf':
            # XFCE: set last-image on the first few monitor descriptors.
            set_any = False
            for monitor in range(3):
                prop = f'/desktop-monitors{monitor}/workspace0/last-image'
                returncode, _, _ = await run_cmd([
                    'xfconf-query', '-c', 'xfce4-desktop', '-p', prop,
                    '-s', uri, '-n', '-t', 'string',
                ])
                if returncode == 0:
                    set_any = True
            if set_any:
                await run_cmd(['xfdesktop', '--reload'])
            return set_any
        if backend == 'feh':
            returncode, _, _ = await run_cmd(['feh', '--bg-scale', str(path)])
            return returncode == 0
        if backend == 'pcmanfm':
            returncode, _, _ = await run_cmd(['pcmanfm', '--set-wallpaper', str(path)])
            return returncode == 0
        if backend == 'nitrogen':
            returncode, _, _ = await run_cmd(['nitrogen', '--set-scaled', str(path)])
            return returncode == 0
        return False

    async def _set_wallpaper_macos(self, path: Path) -> bool:
        """Set wallpaper on macOS via AppleScript."""
        escaped = str(path).replace('\\', '\\\\').replace('"', '\\"')
        script = (
            'tell application "System Events"\n'
            f'    tell every desktop to set picture to "{escaped}"\n'
            'end tell'
        )
        returncode, _, stderr = await run_cmd(['osascript', '-e', script])
        if returncode != 0:
            logger.debug(f"macOS wallpaper failed: {stderr.decode(errors='replace')[:200]}")
        return returncode == 0

    async def _set_wallpaper_windows(self, path: Path) -> bool:
        """Set wallpaper on Windows via SystemParametersInfo."""
        powershell = shutil.which('pwsh') or shutil.which('powershell')
        if not powershell:
            return False
        # Escape single quotes for PowerShell single-quoted string literal.
        win_path = str(path).replace("'", "''")
        ps_script = (
            "$ErrorActionPreference = 'Stop'\n"
            "Add-Type @\"\n"
            "using System;\n"
            "using System.Runtime.InteropServices;\n"
            "public class RelentlessWallpaper {\n"
            "    [DllImport(\"user32.dll\", CharSet = CharSet.Auto)]\n"
            "    public static extern int SystemParametersInfo(int uAction, int uParam, "
            "string lpvParam, int fuWinIni);\n"
            "}\n"
            "\"@\n"
            # SPI_SETDESKWALLPAPER = 20; SPIF_UPDATEINIFILE | SPIF_SENDCHANGE = 3
            "[RelentlessWallpaper]::SystemParametersInfo(20, 0, '" + win_path + "', 3)\n"
        )
        returncode, _, stderr = await run_cmd([powershell, '-NoProfile', '-Command', ps_script])
        if returncode != 0:
            logger.debug(f"Windows wallpaper failed: {stderr.decode(errors='replace')[:200]}")
        return returncode == 0

    async def cleanup_destination(self, destination: Destination) -> None:
        """Cleanup wallpaper destination (wallpaper intentionally persists)."""
        pass


def create_providers(platform_adapter, browser_manager, config: dict[str, Any],
                     clipboard_manager=None, known_image_apps=None) -> list[DestinationProvider]:
    """Create all destination providers based on config.

    Args:
        platform_adapter: Initialized platform adapter.
        browser_manager: Browser manager (may be uninitialized).
        config: Full application config.
        clipboard_manager: Optional shared ClipboardManager to avoid
            spawning per-action monitors inside providers.
        known_image_apps: Optional set of known image-capable app names
            (advisory confidence boost for window targeting).
    """
    providers: list[DestinationProvider] = []
    destinations_config = config.get('destinations', {}) or {}

    if destinations_config.get('clipboard', True):
        providers.append(ClipboardProvider(clipboard_manager))

    if destinations_config.get('applications', True):
        providers.append(ApplicationProvider(platform_adapter, config, clipboard_manager,
                                             known_image_apps=known_image_apps))

    if destinations_config.get('browser', True) and browser_manager is not None and browser_manager.is_initialized:
        providers.append(BrowserProvider(browser_manager, config, platform_adapter, clipboard_manager))

    if destinations_config.get('file_system', True):
        providers.append(FileSystemProvider(config))

    if destinations_config.get('notifications', True):
        providers.append(NotificationProvider(platform_adapter, config))

    if destinations_config.get('widgets', False):
        providers.append(WallpaperProvider(platform_adapter, config))

    return providers
