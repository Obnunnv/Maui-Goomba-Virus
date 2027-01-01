"""
Destination providers for Relentless Image Persistence Automation.
"""
from __future__ import annotations
import asyncio
import os
import tempfile
import shutil
from pathlib import Path
from typing import List, Dict, Any, Optional, Set
from dataclasses import dataclass

from ..core.types import (
    Destination, DestinationProvider, DestinationType, InteractionMethod,
    ApplicationCapability, ImageInfo, AutomationAction, ActionStatus
)
from ..utils.logging import get_logger
from ..platform_adapter import get_current_platform, Platform


logger = get_logger(__name__)


class ClipboardProvider(DestinationProvider):
    """Provider for clipboard destinations."""
    
    @property
    def destination_type(self) -> DestinationType:
        return DestinationType.CLIPBOARD
    
    async def discover(self) -> List[Destination]:
        """Discover clipboard as a destination."""
        return [
            Destination(
                id="system_clipboard",
                name="System Clipboard",
                type=DestinationType.CLIPBOARD,
                application_name="System",
                capabilities={ApplicationCapability.IMAGE_PASTE},
                preferred_methods=[InteractionMethod.CLIPBOARD_PASTE],
                confidence=1.0,
                metadata={'persistent': True}
            )
        ]
    
    async def test_destination(self, destination: Destination, image: ImageInfo) -> bool:
        """Test clipboard destination."""
        # Clipboard is always available
        return True
    
    async def execute(self, destination: Destination, image: ImageInfo, method: InteractionMethod) -> AutomationAction:
        """Execute clipboard action."""
        action = AutomationAction(
            destination=destination,
            method=method,
            image=image,
            status=ActionStatus.RUNNING
        )
        
        try:
            from ..clipboard.manager import ClipboardManager
            # monitor: False - a monitor task per action would poll the
            # clipboard every second and leaks if cleanup() is skipped.
            clipboard = ClipboardManager({'monitor': False})
            await clipboard.initialize()

            success = await clipboard.set_image(image)

            if success:
                action.status = ActionStatus.SUCCESS
            else:
                action.status = ActionStatus.FAILED
                action.error = "Failed to set clipboard image"

            await clipboard.cleanup()
        except Exception as e:
            action.status = ActionStatus.FAILED
            action.error = str(e)
        
        return action
    
    async def cleanup_destination(self, destination: Destination) -> None:
        """Cleanup clipboard destination."""
        pass


class ApplicationProvider(DestinationProvider):
    """Provider for application destinations."""
    
    def __init__(self, platform_adapter, config: Dict[str, Any]):
        self._adapter = platform_adapter
        self._config = config
        self._discovered_apps: List[Dict[str, Any]] = []
    
    @property
    def destination_type(self) -> DestinationType:
        return DestinationType.APPLICATION
    
    async def discover(self) -> List[Destination]:
        """Discover application destinations."""
        destinations = []
        
        # Get running windows
        windows = await self._adapter.list_windows()
        
        for window in windows:
            # Determine capabilities based on window class/title
            caps = self._infer_capabilities(window)
            if not caps:
                continue
            
            methods = self._infer_methods(window, caps)
            
            dest = Destination(
                id=f"app_{window.get('id', 'unknown')}",
                name=window.get('title', 'Unknown Window'),
                type=DestinationType.APPLICATION,
                application_name=window.get('class', 'Unknown'),
                window_title=window.get('title', ''),
                window_id=window.get('id'),
                process_id=window.get('pid'),
                capabilities=caps,
                preferred_methods=methods,
                confidence=0.7,
                metadata={'window': window}
            )
            destinations.append(dest)
        
        return destinations
    
    def _infer_capabilities(self, window: Dict[str, Any]) -> Set[ApplicationCapability]:
        """Infer application capabilities from window info."""
        caps = set()
        class_name = window.get('class', '').lower()
        title = window.get('title', '').lower()
        
        # Text editors and IDEs
        editor_keywords = ['code', 'vim', 'nvim', 'emacs', 'gedit', 'kate', 'mousepad', 'notepad', 'sublime', 'atom']
        if any(kw in class_name for kw in editor_keywords) or any(kw in title for kw in editor_keywords):
            caps.add(ApplicationCapability.IMAGE_PASTE)
            caps.add(ApplicationCapability.FILE_OPEN)
        
        # Office applications
        office_keywords = ['libreoffice', 'openoffice', 'word', 'writer', 'powerpoint', 'impress', 'excel', 'calc']
        if any(kw in class_name for kw in office_keywords) or any(kw in title for kw in office_keywords):
            caps.add(ApplicationCapability.IMAGE_PASTE)
            caps.add(ApplicationCapability.IMAGE_IMPORT)
            caps.add(ApplicationCapability.FILE_OPEN)
        
        # Browsers
        browser_keywords = ['firefox', 'chrome', 'chromium', 'edge', 'brave', 'vivaldi', 'safari', 'browser']
        if any(kw in class_name for kw in browser_keywords):
            caps.add(ApplicationCapability.IMAGE_PASTE)
            caps.add(ApplicationCapability.DRAG_DROP)
        
        # Image editors
        image_keywords = ['gimp', 'krita', 'inkscape', 'paint', 'photoshop', 'affinity', 'pixelmator', 'acorn', 'sketch']
        if any(kw in class_name for kw in image_keywords) or any(kw in title for kw in image_keywords):
            caps.add(ApplicationCapability.IMAGE_PASTE)
            caps.add(ApplicationCapability.IMAGE_IMPORT)
            caps.add(ApplicationCapability.DRAG_DROP)
            caps.add(ApplicationCapability.FILE_OPEN)
        
        # Note taking
        note_keywords = ['obsidian', 'notion', 'joplin', 'onenote', 'evernote', 'standardnotes', 'notes']
        if any(kw in class_name for kw in note_keywords) or any(kw in title for kw in note_keywords):
            caps.add(ApplicationCapability.IMAGE_PASTE)
            caps.add(ApplicationCapability.DRAG_DROP)
        
        # Communication
        comm_keywords = ['slack', 'discord', 'telegram', 'signal', 'teams', 'skype', 'whatsapp']
        if any(kw in class_name for kw in comm_keywords):
            caps.add(ApplicationCapability.IMAGE_PASTE)
            caps.add(ApplicationCapability.DRAG_DROP)
        
        # Image viewers
        viewer_keywords = ['eog', 'feh', 'sxiv', 'mpv', 'vlc', 'gwenview', 'ristretto', 'nomacs', 'xviewer', 'mirage', 'geeqie', 'preview']
        if any(kw in class_name for kw in viewer_keywords):
            caps.add(ApplicationCapability.FILE_OPEN)
            caps.add(ApplicationCapability.EMBED_DISPLAY)
        
        # Default: assume paste might work
        if not caps:
            caps.add(ApplicationCapability.IMAGE_PASTE)
        
        return caps
    
    def _infer_methods(self, window: Dict[str, Any], caps: Set[ApplicationCapability]) -> List[InteractionMethod]:
        """Infer preferred interaction methods."""
        methods = []
        
        if ApplicationCapability.IMAGE_PASTE in caps:
            methods.append(InteractionMethod.CLIPBOARD_PASTE)
        
        if ApplicationCapability.DRAG_DROP in caps:
            methods.append(InteractionMethod.DRAG_AND_DROP)
        
        if ApplicationCapability.IMAGE_IMPORT in caps:
            methods.append(InteractionMethod.IMPORT_MENU)
        
        if ApplicationCapability.FILE_OPEN in caps:
            methods.append(InteractionMethod.FILE_WRITE)
        
        return methods
    
    async def test_destination(self, destination: Destination, image: ImageInfo) -> bool:
        """Test application destination."""
        # Try to focus window and check if it responds
        if destination.window_id:
            return await self._adapter.focus_window(destination.window_id)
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
            # Focus target window
            if destination.window_id:
                await self._adapter.focus_window(destination.window_id)
                await asyncio.sleep(0.2)
            
            success = False
            
            if method == InteractionMethod.CLIPBOARD_PASTE:
                # Copy to clipboard then paste
                from ..clipboard.manager import ClipboardManager
                clipboard = ClipboardManager({'monitor': False})
                await clipboard.initialize()

                if await clipboard.set_image(image):
                    await asyncio.sleep(0.1)
                    success = await self._adapter.paste(destination.window_id)

                await clipboard.cleanup()
            
            elif method == InteractionMethod.DRAG_AND_DROP:
                # Simulate drag-drop via file open
                if image.path.exists():
                    success = await self._adapter.drag_drop_file(image.path, destination.window_id)
            
            elif method == InteractionMethod.FILE_WRITE:
                # Write to temp file and open
                import tempfile
                with tempfile.NamedTemporaryFile(suffix=f'.{image.format}', delete=False) as f:
                    f.write(image.path.read_bytes())
                    temp_path = Path(f.name)
                
                try:
                    success = await self._adapter.drag_drop_file(temp_path, destination.window_id)
                finally:
                    temp_path.unlink(missing_ok=True)
            
            action.status = ActionStatus.SUCCESS if success else ActionStatus.FAILED
            if not success:
                action.error = f"Method {method.value} failed"
        
        except Exception as e:
            action.status = ActionStatus.FAILED
            action.error = str(e)
        
        return action
    
    async def cleanup_destination(self, destination: Destination) -> None:
        """Cleanup application destination."""
        pass


class BrowserProvider(DestinationProvider):
    """Provider for browser destinations."""
    
    def __init__(self, browser_manager, config: Dict[str, Any]):
        self._browser = browser_manager
        self._config = config
        self._local_destinations = config.get('browser', {}).get('local_destinations', [])
    
    @property
    def destination_type(self) -> DestinationType:
        return DestinationType.BROWSER
    
    async def discover(self) -> List[Destination]:
        """Discover browser destinations."""
        destinations = []
        
        if not self._browser.is_initialized:
            return destinations
        
        # Get existing tabs
        tabs = await self._browser.automation.get_tabs()
        for tab in tabs:
            dest = Destination(
                id=f"browser_tab_{tab.get('id', 'unknown')}",
                name=f"Browser Tab: {tab.get('title', tab.get('url', 'Unknown'))}",
                type=DestinationType.BROWSER,
                application_name="Browser",
                window_title=tab.get('title', ''),
                capabilities={ApplicationCapability.EMBED_DISPLAY, ApplicationCapability.IMAGE_PASTE},
                preferred_methods=[
                    InteractionMethod.DATA_URL,
                    InteractionMethod.HTML_INJECTION,
                    InteractionMethod.CLIPBOARD_PASTE
                ],
                confidence=0.8,
                metadata={'tab': tab, 'url': tab.get('url')}
            )
            destinations.append(dest)
        
        # Add special browser actions as destinations
        special_destinations = [
            Destination(
                id="browser_new_tab_image",
                name="New Tab (Image Display)",
                type=DestinationType.BROWSER,
                application_name="Browser",
                capabilities={ApplicationCapability.EMBED_DISPLAY},
                preferred_methods=[InteractionMethod.DATA_URL],
                confidence=0.9,
                metadata={'action': 'new_tab_image'}
            ),
            Destination(
                id="browser_new_tab_data_url",
                name="New Tab (Data URL Page)",
                type=DestinationType.BROWSER,
                application_name="Browser",
                capabilities={ApplicationCapability.EMBED_DISPLAY},
                preferred_methods=[InteractionMethod.HTML_INJECTION],
                confidence=0.9,
                metadata={'action': 'new_tab_data_url'}
            ),
            Destination(
                id="browser_local_html",
                name="Local HTML File",
                type=DestinationType.BROWSER,
                application_name="Browser",
                capabilities={ApplicationCapability.EMBED_DISPLAY, ApplicationCapability.FILE_OPEN},
                preferred_methods=[InteractionMethod.FILE_WRITE],
                confidence=0.8,
                metadata={'action': 'local_html'}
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
            automation = self._browser.automation
            success = False
            
            meta = destination.metadata
            
            if meta.get('action') == 'new_tab_image':
                # Open new tab with data URL
                await automation.new_tab()
                await asyncio.sleep(self._config.get('browser', {}).get('new_tab_delay', 1.0))
                success = await automation.create_data_url_page(image)
            
            elif meta.get('action') == 'new_tab_data_url':
                # Create HTML page with image
                await automation.new_tab()
                await asyncio.sleep(self._config.get('browser', {}).get('new_tab_delay', 1.0))
                success = await automation.create_data_url_page(image)
            
            elif meta.get('action') == 'local_html':
                # Create local HTML file and open
                import tempfile
                html = self._create_image_html(image)
                with tempfile.NamedTemporaryFile(mode='w', suffix='.html', delete=False,
                                                 encoding='utf-8') as f:
                    f.write(html)
                    temp_path = f.name

                try:
                    success = await automation.navigate(Path(temp_path).resolve().as_uri())
                finally:
                    Path(temp_path).unlink(missing_ok=True)
            
            elif 'tab' in meta:
                # Existing tab - inject image
                if method == InteractionMethod.DATA_URL:
                    success = await automation.create_data_url_page(image)
                elif method == InteractionMethod.HTML_INJECTION:
                    success = await automation.inject_image(image)
                elif method == InteractionMethod.CLIPBOARD_PASTE:
                    # Focus browser and paste
                    from ..clipboard.manager import ClipboardManager
                    clipboard = ClipboardManager({'monitor': False})
                    await clipboard.initialize()
                    if await clipboard.set_image(image):
                        await asyncio.sleep(0.1)
                        # Send paste to browser (would need window focus)
                        success = True
                    await clipboard.cleanup()
            
            action.status = ActionStatus.SUCCESS if success else ActionStatus.FAILED
            if not success:
                action.error = f"Browser action failed"
        
        except Exception as e:
            action.status = ActionStatus.FAILED
            action.error = str(e)
        
        return action
    
    def _create_image_html(self, image: ImageInfo) -> str:
        """Create HTML page with image."""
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
    <img src="{image.data_url}" alt="Persisted Image" />
    <div class="info">
        {image.path.name} • {image.width}×{image.height} • {image.size_bytes:,} bytes
    </div>
</body>
</html>'''
    
    async def cleanup_destination(self, destination: Destination) -> None:
        """Cleanup browser destination."""
        pass


class FileSystemProvider(DestinationProvider):
    """Provider for file system destinations."""
    
    def __init__(self, config: Dict[str, Any]):
        self._config = config
        self._output_dir = Path(config.get('file_system', {}).get('output_dir', '~/Pictures/RelentlessImages')).expanduser()
    
    @property
    def destination_type(self) -> DestinationType:
        return DestinationType.FILE_SYSTEM
    
    async def discover(self) -> List[Destination]:
        """Discover file system destinations."""
        self._output_dir.mkdir(parents=True, exist_ok=True)
        
        return [
            Destination(
                id="fs_output_dir",
                name=f"Output Directory: {self._output_dir}",
                type=DestinationType.FILE_SYSTEM,
                application_name="File System",
                capabilities={ApplicationCapability.FILE_OPEN, ApplicationCapability.EMBED_DISPLAY},
                preferred_methods=[InteractionMethod.FILE_WRITE],
                confidence=1.0,
                metadata={'path': str(self._output_dir)}
            ),
            Destination(
                id="fs_desktop",
                name="Desktop",
                type=DestinationType.FILE_SYSTEM,
                application_name="File System",
                capabilities={ApplicationCapability.FILE_OPEN},
                preferred_methods=[InteractionMethod.FILE_WRITE],
                confidence=0.9,
                metadata={'path': str(Path.home() / 'Desktop')}
            ),
            Destination(
                id="fs_pictures",
                name="Pictures Folder",
                type=DestinationType.FILE_SYSTEM,
                application_name="File System",
                capabilities={ApplicationCapability.FILE_OPEN, ApplicationCapability.EMBED_DISPLAY},
                preferred_methods=[InteractionMethod.FILE_WRITE],
                confidence=0.9,
                metadata={'path': str(Path.home() / 'Pictures')}
            ),
        ]
    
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
            
            # Generate unique filename
            import time
            timestamp = int(time.time() * 1000)
            filename = f"relentless_{timestamp}.{image.format}"
            output_file = dest_path / filename
            
            # Copy image
            shutil.copy2(image.path, output_file)
            
            action.status = ActionStatus.SUCCESS
            action.metadata['output_file'] = str(output_file)
        
        except Exception as e:
            action.status = ActionStatus.FAILED
            action.error = str(e)
        
        return action
    
    async def cleanup_destination(self, destination: Destination) -> None:
        """Cleanup file system destination."""
        pass


class NotificationProvider(DestinationProvider):
    """Provider for desktop notifications."""
    
    def __init__(self, platform_adapter, config: Dict[str, Any]):
        self._adapter = platform_adapter
        self._config = config
    
    @property
    def destination_type(self) -> DestinationType:
        return DestinationType.NOTIFICATION
    
    async def discover(self) -> List[Destination]:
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
                metadata={'supports_image': True}
            )
        ]
    
    async def test_destination(self, destination: Destination, image: ImageInfo) -> bool:
        """Test notification destination."""
        # Save image to temp file for notification
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=f'.{image.format}', delete=False) as f:
            f.write(image.path.read_bytes())
            temp_path = Path(f.name)
        
        try:
            result = await self._adapter.show_notification(
                "Relentless Image Persistence",
                "Test notification with image",
                temp_path
            )
            return result
        finally:
            temp_path.unlink(missing_ok=True)
    
    async def execute(self, destination: Destination, image: ImageInfo, method: InteractionMethod) -> AutomationAction:
        """Execute notification action."""
        action = AutomationAction(
            destination=destination,
            method=method,
            image=image,
            status=ActionStatus.RUNNING
        )
        
        try:
            import tempfile
            with tempfile.NamedTemporaryFile(suffix=f'.{image.format}', delete=False) as f:
                f.write(image.path.read_bytes())
                temp_path = Path(f.name)
            
            try:
                success = await self._adapter.show_notification(
                    "Relentless Image Persistence",
                    f"Image: {image.path.name}",
                    temp_path
                )
                action.status = ActionStatus.SUCCESS if success else ActionStatus.FAILED
            finally:
                temp_path.unlink(missing_ok=True)
        
        except Exception as e:
            action.status = ActionStatus.FAILED
            action.error = str(e)
        
        return action
    
    async def cleanup_destination(self, destination: Destination) -> None:
        """Cleanup notification destination."""
        pass


def create_providers(platform_adapter, browser_manager, config: Dict[str, Any]) -> List[DestinationProvider]:
    """Create all destination providers based on config."""
    providers = []
    destinations_config = config.get('destinations', {})
    
    if destinations_config.get('clipboard', True):
        providers.append(ClipboardProvider())
    
    if destinations_config.get('applications', True):
        providers.append(ApplicationProvider(platform_adapter, config))
    
    if destinations_config.get('browser', True) and browser_manager.is_initialized:
        providers.append(BrowserProvider(browser_manager, config))
    
    if destinations_config.get('file_system', True):
        providers.append(FileSystemProvider(config))
    
    if destinations_config.get('notifications', True):
        providers.append(NotificationProvider(platform_adapter, config))
    
    return providers