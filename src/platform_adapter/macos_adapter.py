"""
macOS platform adapter for Relentless Image Persistence Automation.
"""
from __future__ import annotations
import asyncio
import subprocess
import shutil
import os
from pathlib import Path
from typing import Optional, List, Dict, Any

from ..core.types import (
    Platform, PlatformAdapter, Destination, InteractionMethod,
    ApplicationCapability, AutomationAction, ActionStatus, ImageInfo
)
from ..utils.logging import get_logger
from ..clipboard.manager import ClipboardManager


logger = get_logger(__name__)


class MacOSAdapter(PlatformAdapter):
    """macOS platform adapter using osascript and native APIs."""
    
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self._platform_config = config.get('platform', {}).get('macos', {})
        self._clipboard: Optional[ClipboardManager] = None
        self._initialized = False
    
    @property
    def platform(self) -> Platform:
        return Platform.MACOS
    
    async def initialize(self) -> bool:
        """Initialize macOS adapter."""
        # Check for osascript
        if not shutil.which('osascript'):
            logger.error("osascript not found")
            return False
        
        # Initialize clipboard
        self._clipboard = ClipboardManager(self.config.get('clipboard', {}))
        await self._clipboard.initialize()
        
        self._initialized = True
        logger.info("macOS adapter initialized")
        return True
    
    async def cleanup(self) -> None:
        """Cleanup resources."""
        if self._clipboard:
            await self._clipboard.cleanup()
        self._initialized = False
    
    async def get_clipboard_image(self) -> Optional[bytes]:
        """Get image from clipboard."""
        if self._clipboard:
            return await self._clipboard.get_image()
        return None
    
    async def set_clipboard_image(self, image_data: bytes, mime_type: str) -> bool:
        """Set image to clipboard."""
        if self._clipboard:
            from ..core.types import ImageInfo
            import hashlib
            import base64
            checksum = hashlib.sha256(image_data).hexdigest()
            data_url = f"data:{mime_type};base64,{base64.b64encode(image_data).decode()}"
            img = ImageInfo(
                path=Path("clipboard"),
                format=mime_type.split('/')[-1],
                size_bytes=len(image_data),
                width=0,
                height=0,
                mime_type=mime_type,
                data_url=data_url,
                checksum=checksum
            )
            return await self._clipboard.set_image(img)
        return False
    
    async def paste(self, target_window: Optional[str] = None) -> bool:
        """Simulate paste operation (Cmd+V)."""
        try:
            script = 'tell application "System Events" to keystroke "v" using command down'
            proc = await asyncio.create_subprocess_exec(
                'osascript', '-e', script,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
            await proc.communicate()
            return proc.returncode == 0
        except Exception as e:
            logger.error(f"Paste failed: {e}")
            return False
    
    async def get_active_window(self) -> Optional[Dict[str, Any]]:
        """Get active window info."""
        script = '''
        tell application "System Events"
            set frontApp to first application process whose frontmost is true
            set windowName to name of frontApp
            set windowId to id of frontApp
            return windowName & "|" & windowId
        end tell
        '''
        try:
            proc = await asyncio.create_subprocess_exec(
                'osascript', '-e', script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                parts = stdout.decode().strip().split('|')
                if len(parts) == 2:
                    return {
                        'id': parts[1],
                        'title': parts[0],
                        'pid': int(parts[1]) if parts[1].isdigit() else None,
                        'app': parts[0]
                    }
        except Exception as e:
            logger.debug(f"Get active window failed: {e}")
        return None
    
    async def list_windows(self) -> List[Dict[str, Any]]:
        """List all visible windows."""
        script = '''
        tell application "System Events"
            set windowList to {}
            repeat with proc in (every application process whose visible is true)
                try
                    repeat with w in (every window of proc)
                        set end of windowList to {name of w, id of w, name of proc, id of proc}
                    end repeat
                end try
            end repeat
            return windowList
        end tell
        '''
        try:
            proc = await asyncio.create_subprocess_exec(
                'osascript', '-e', script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                # Parse AppleScript list output
                return self._parse_window_list(stdout.decode())
        except Exception as e:
            logger.debug(f"List windows failed: {e}")
        return []
    
    def _parse_window_list(self, output: str) -> List[Dict[str, Any]]:
        """Parse AppleScript window list output."""
        windows = []
        # Simple parsing - in practice would use more robust parsing
        return windows
    
    async def focus_window(self, window_id: str) -> bool:
        """Focus a specific window."""
        script = f'''
        tell application "System Events"
            set frontmost of process id {window_id} to true
        end tell
        '''
        try:
            proc = await asyncio.create_subprocess_exec(
                'osascript', '-e', script,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
            await proc.communicate()
            return proc.returncode == 0
        except Exception as e:
            logger.debug(f"Focus window failed: {e}")
            return False
    
    async def send_keys(self, keys: str, target_window: Optional[str] = None) -> bool:
        """Send keystrokes to a window."""
        # Convert key notation to AppleScript
        key_map = {
            'ctrl': 'control down',
            'alt': 'option down',
            'shift': 'shift down',
            'cmd': 'command down',
            'super': 'command down',
            'return': 'return',
            'enter': 'return',
            'tab': 'tab',
            'space': 'space',
            'escape': 'escape',
        }
        
        keys_lower = keys.lower()
        modifiers = []
        key = keys_lower
        
        for mod, apple_mod in key_map.items():
            if keys_lower.startswith(mod + '+'):
                modifiers.append(apple_mod)
                key = keys_lower[len(mod)+1:]
        
        modifier_str = ' using {' + ', '.join(modifiers) + '}' if modifiers else ''
        
        script = f'tell application "System Events" to keystroke "{key}"{modifier_str}'
        
        try:
            proc = await asyncio.create_subprocess_exec(
                'osascript', '-e', script,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
            await proc.communicate()
            return proc.returncode == 0
        except Exception as e:
            logger.error(f"Send keys failed: {e}")
            return False
    
    async def drag_drop_file(self, file_path: Path, target_window: str) -> bool:
        """Drag and drop a file to a window."""
        # macOS drag-drop via AppleScript is complex
        # Fallback to open file dialog simulation
        return await self.send_keys('cmd+o', target_window)
    
    async def take_screenshot(self, region: Optional[tuple] = None) -> Optional[bytes]:
        """Take a screenshot."""
        try:
            args = ['screencapture', '-x', '-t', 'png', '-']
            if region:
                x, y, w, h = region
                args.extend(['-R', f'{x},{y},{w},{h}'])
            
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                return stdout
        except Exception as e:
            logger.debug(f"Screenshot failed: {e}")
        return None
    
    async def show_notification(self, title: str, message: str, image_path: Optional[Path] = None) -> bool:
        """Show desktop notification."""
        script = f'display notification "{message}" with title "{title}"'
        if image_path:
            script += f' sound name "default"'
        
        try:
            proc = await asyncio.create_subprocess_exec(
                'osascript', '-e', script,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
            await proc.communicate()
            return proc.returncode == 0
        except Exception as e:
            logger.debug(f"Notification failed: {e}")
        return False


class MacOSApplicationDiscovery:
    """Discover image-capable applications on macOS."""
    
    def __init__(self, config: Dict[str, Any]):
        self.config = config
    
    async def discover(self) -> List[Dict[str, Any]]:
        """Discover installed applications."""
        apps = []
        
        # Standard locations
        app_dirs = [
            Path('/Applications'),
            Path('/System/Applications'),
            Path.home() / 'Applications',
        ]
        
        known_image_apps = {
            'Preview': ['com.apple.Preview', 'Preview'],
            'Photos': ['com.apple.Photos', 'Photos'],
            'Pixelmator Pro': ['com.pixelmatorteam.pixelmatorpro', 'Pixelmator Pro'],
            'Affinity Photo': ['com.seriflabs.affinityphoto', 'Affinity Photo'],
            'Acorn': ['com.flyingmeat.acorn', 'Acorn'],
            'Sketch': ['com.bohemiancoding.sketch3', 'Sketch'],
            'Figma': ['com.figma.Desktop', 'Figma'],
            'Adobe Photoshop': ['com.adobe.Photoshop', 'Photoshop'],
            'GIMP': ['org.gimp.GIMP', 'GIMP'],
            'Krita': ['org.kde.krita', 'Krita'],
            'Inkscape': ['org.inkscape.Inkscape', 'Inkscape'],
            'Blender': ['org.blenderfoundation.blender', 'Blender'],
            'VS Code': ['com.microsoft.VSCode', 'Code'],
            'Sublime Text': ['com.sublimetext.4', 'Sublime Text'],
            'TextEdit': ['com.apple.TextEdit', 'TextEdit'],
            'Pages': ['com.apple.iWork.Pages', 'Pages'],
            'Keynote': ['com.apple.iWork.Keynote', 'Keynote'],
            'Numbers': ['com.apple.iWork.Numbers', 'Numbers'],
            'Microsoft Word': ['com.microsoft.Word', 'Word'],
            'Microsoft PowerPoint': ['com.microsoft.Powerpoint', 'PowerPoint'],
            'Firefox': ['org.mozilla.firefox', 'Firefox'],
            'Chrome': ['com.google.Chrome', 'Chrome'],
            'Safari': ['com.apple.Safari', 'Safari'],
            'Edge': ['com.microsoft.edgemac', 'Edge'],
            'Obsidian': ['md.obsidian', 'Obsidian'],
            'Notion': ['notion.id', 'Notion'],
            'Discord': ['com.hnc.Discord', 'Discord'],
            'Slack': ['com.tinyspeck.slackmacgap', 'Slack'],
            'Telegram': ['ru.keepcoder.Telegram', 'Telegram'],
        }
        
        for app_dir in app_dirs:
            if not app_dir.exists():
                continue
            
            for app_path in app_dir.glob('*.app'):
                name = app_path.stem
                bundle_id = known_image_apps.get(name, [None, name])[0] or f"unknown.{name.lower()}"
                
                apps.append({
                    'name': name,
                    'executable': name,
                    'path': app_path,
                    'bundle_id': bundle_id,
                    'categories': [],
                    'mime_types': [],
                })
        
        return apps


async def create_macos_adapter(config: Dict[str, Any]) -> MacOSAdapter:
    """Factory function to create macOS adapter."""
    adapter = MacOSAdapter(config)
    await adapter.initialize()
    return adapter