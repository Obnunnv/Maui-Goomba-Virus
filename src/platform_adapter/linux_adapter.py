"""
Linux platform adapter for Relentless Image Persistence Automation.
"""
from __future__ import annotations
import asyncio
import subprocess
import shutil
import os
import re
from pathlib import Path
from typing import Optional, List, Dict, Any, Tuple
import json

from ..core.types import (
    Platform, PlatformAdapter, Destination, InteractionMethod,
    ApplicationCapability, AutomationAction, ActionStatus, ImageInfo
)
from ..utils.logging import get_logger
from ..clipboard.manager import ClipboardManager
from ..config.manager import get_config_manager


logger = get_logger(__name__)


def _decode(raw: bytes) -> str:
    """Decode subprocess output tolerantly (window titles may be non-UTF-8)."""
    return raw.decode(errors='replace')


class LinuxAdapter(PlatformAdapter):
    """Linux platform adapter using X11/Wayland tools."""
    
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self._platform_config = config.get('platform', {}).get('linux', {})
        self._clipboard: Optional[ClipboardManager] = None
        self._initialized = False
        self._display = os.environ.get('DISPLAY', ':0')
        self._wayland = os.environ.get('WAYLAND_DISPLAY') is not None
        self._desktop_env = self._detect_desktop_env()
    
    @property
    def platform(self) -> Platform:
        return Platform.LINUX
    
    def _detect_desktop_env(self) -> str:
        """Detect desktop environment."""
        de = os.environ.get('XDG_CURRENT_DESKTOP', '').lower()
        if not de:
            de = os.environ.get('DESKTOP_SESSION', '').lower()
        return de or 'unknown'
    
    async def initialize(self) -> bool:
        """Initialize Linux adapter."""
        # Check required tools
        required = []
        if self._platform_config.get('use_xdotool', True):
            required.append('xdotool')
        if self._platform_config.get('use_xclip', True):
            required.append('xclip')
        if self._platform_config.get('use_wmctrl', True):
            required.append('wmctrl')
        
        missing = [tool for tool in required if not shutil.which(tool)]
        if missing:
            logger.warning(f"Missing tools: {missing}. Some features may not work.")
        
        # Initialize clipboard
        self._clipboard = ClipboardManager(self.config.get('clipboard', {}))
        await self._clipboard.initialize()
        
        self._initialized = True
        logger.info(f"Linux adapter initialized (DE: {self._desktop_env}, Wayland: {self._wayland})")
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
            # Create temporary ImageInfo for clipboard
            import hashlib
            checksum = hashlib.sha256(image_data).hexdigest()
            import base64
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
        """Simulate paste operation (Ctrl+V)."""
        if not shutil.which('xdotool'):
            logger.error("xdotool not available for paste")
            return False
        
        try:
            if target_window:
                await self.focus_window(target_window)
                await asyncio.sleep(0.1)
            
            proc = await asyncio.create_subprocess_exec(
                'xdotool', 'key', 'ctrl+v',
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
        if not shutil.which('xdotool'):
            return None
        
        try:
            # Get active window ID
            proc = await asyncio.create_subprocess_exec(
                'xdotool', 'getactivewindow',
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode != 0:
                return None
            
            window_id = _decode(stdout).strip()
            if not window_id:
                return None
            
            # Get window info
            return await self._get_window_info(window_id)
        except Exception as e:
            logger.debug(f"Get active window failed: {e}")
            return None
    
    async def _get_window_info(self, window_id: str) -> Optional[Dict[str, Any]]:
        """Get detailed window information."""
        try:
            # Get window name
            proc = await asyncio.create_subprocess_exec(
                'xdotool', 'getwindowname', window_id,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            name = _decode(stdout).strip() if proc.returncode == 0 else "Unknown"
            
            # Get window PID
            proc = await asyncio.create_subprocess_exec(
                'xdotool', 'getwindowpid', window_id,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            pid = int(_decode(stdout).strip()) if proc.returncode == 0 and _decode(stdout).strip().isdigit() else None
            
            # Get window class
            proc = await asyncio.create_subprocess_exec(
                'xprop', '-id', window_id, 'WM_CLASS',
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            wm_class = ""
            if proc.returncode == 0:
                match = re.search(r'WM_CLASS\(STRING\) = "([^"]+)"', _decode(stdout))
                if match:
                    wm_class = match.group(1)
            
            return {
                'id': window_id,
                'title': name,
                'pid': pid,
                'class': wm_class,
                'desktop': await self._get_window_desktop(window_id)
            }
        except Exception as e:
            logger.debug(f"Get window info failed: {e}")
            return None
    
    async def _get_window_desktop(self, window_id: str) -> int:
        """Get window desktop number."""
        try:
            proc = await asyncio.create_subprocess_exec(
                'xprop', '-id', window_id, '_NET_WM_DESKTOP',
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                match = re.search(r'_NET_WM_DESKTOP.*= (\d+)', _decode(stdout))
                if match:
                    return int(match.group(1))
        except:
            pass
        return 0
    
    async def list_windows(self) -> List[Dict[str, Any]]:
        """List all visible windows."""
        if not shutil.which('wmctrl'):
            return []
        
        try:
            proc = await asyncio.create_subprocess_exec(
                'wmctrl', '-l', '-x',
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode != 0:
                return []
            
            windows = []
            for line in _decode(stdout).strip().split('\n'):
                if not line:
                    continue
                parts = line.split(None, 4)
                if len(parts) >= 5:
                    window_id, desktop, wm_class, host, title = parts
                    windows.append({
                        'id': window_id,
                        'desktop': int(desktop) if desktop.isdigit() else 0,
                        'class': wm_class,
                        'title': title,
                        'pid': None  # wmctrl doesn't provide PID easily
                    })
            return windows
        except Exception as e:
            logger.debug(f"List windows failed: {e}")
            return []
    
    async def focus_window(self, window_id: str) -> bool:
        """Focus a specific window."""
        if not shutil.which('xdotool'):
            return False
        
        try:
            proc = await asyncio.create_subprocess_exec(
                'xdotool', 'windowactivate', '--sync', window_id,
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
        if not shutil.which('xdotool'):
            return False
        
        try:
            if target_window:
                await self.focus_window(target_window)
                await asyncio.sleep(0.05)
            
            # Parse key combinations
            key_args = self._parse_keys(keys)
            
            proc = await asyncio.create_subprocess_exec(
                'xdotool', 'key', *key_args,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
            await proc.communicate()
            return proc.returncode == 0
        except Exception as e:
            logger.error(f"Send keys failed: {e}")
            return False
    
    def _parse_keys(self, keys: str) -> List[str]:
        """Parse key string into xdotool arguments."""
        # Simple parser for common combinations
        keys = keys.lower().replace(' ', '')
        parts = keys.split('+')
        result = []
        for part in parts:
            if part in ('ctrl', 'control'):
                result.append('ctrl')
            elif part in ('alt', 'option'):
                result.append('alt')
            elif part in ('shift',):
                result.append('shift')
            elif part in ('super', 'win', 'cmd', 'meta'):
                result.append('super')
            elif len(part) == 1:
                result.append(part)
            else:
                result.append(part)
        return result
    
    async def drag_drop_file(self, file_path: Path, target_window: str) -> bool:
        """Drag and drop a file to a window (simulated)."""
        # True drag-drop is complex with xdotool, simulate with keyboard
        if not shutil.which('xdotool'):
            return False
        
        try:
            await self.focus_window(target_window)
            await asyncio.sleep(0.1)
            
            # Try Ctrl+O (open file dialog) then type path
            await self.send_keys('ctrl+o', target_window)
            await asyncio.sleep(0.3)
            
            # Type file path
            proc = await asyncio.create_subprocess_exec(
                'xdotool', 'type', '--delay', '10', str(file_path),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
            await proc.communicate()
            
            # Press Enter
            await asyncio.sleep(0.1)
            await self.send_keys('Return', target_window)
            
            return proc.returncode == 0
        except Exception as e:
            logger.error(f"Drag drop failed: {e}")
            return False
    
    async def take_screenshot(self, region: Optional[Tuple[int, int, int, int]] = None) -> Optional[bytes]:
        """Take a screenshot."""
        # Try various screenshot tools
        tools = [
            (['gnome-screenshot', '-f', '-'], {}),
            (['scrot', '-'], {}),
            (['maim', '-'], {}),
            (['import', '-window', 'root', '-'], {}),  # ImageMagick
        ]
        
        for cmd, kwargs in tools:
            if shutil.which(cmd[0]):
                try:
                    proc = await asyncio.create_subprocess_exec(
                        *cmd,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL
                    )
                    stdout, _ = await proc.communicate()
                    if proc.returncode == 0 and stdout:
                        return stdout
                except Exception:
                    continue
        
        return None
    
    async def show_notification(self, title: str, message: str, image_path: Optional[Path] = None) -> bool:
        """Show desktop notification."""
        # Try notify-send with image
        if shutil.which('notify-send'):
            try:
                args = ['notify-send', title, message]
                if image_path and image_path.exists():
                    args.extend(['-i', str(image_path)])
                
                proc = await asyncio.create_subprocess_exec(
                    *args,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL
                )
                await proc.communicate()
                return proc.returncode == 0
            except Exception as e:
                logger.debug(f"Notification failed: {e}")
        
        return False
    
    def get_display_info(self) -> Dict[str, Any]:
        """Get display information."""
        return {
            'display': self._display,
            'wayland': self._wayland,
            'desktop_env': self._desktop_env,
            'xdotool': shutil.which('xdotool') is not None,
            'xclip': shutil.which('xclip') is not None,
            'wmctrl': shutil.which('wmctrl') is not None,
            'wl_clipboard': shutil.which('wl-copy') is not None,
        }


class LinuxApplicationDiscovery:
    """Discover image-capable applications on Linux."""
    
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self._cache: Dict[str, Any] = {}
    
    async def discover(self) -> List[Dict[str, Any]]:
        """Discover installed applications that can handle images."""
        applications = []
        
        # Discover from .desktop files
        applications.extend(await self._discover_desktop_files())
        
        # Discover from common paths
        applications.extend(await self._discover_common_paths())
        
        # Discover from package manager
        applications.extend(await self._discover_package_manager())
        
        # Deduplicate
        seen = set()
        unique = []
        for app in applications:
            key = (app.get('name', ''), app.get('executable', ''))
            if key not in seen:
                seen.add(key)
                unique.append(app)
        
        return unique
    
    async def _discover_desktop_files(self) -> List[Dict[str, Any]]:
        """Discover applications from .desktop files."""
        apps = []
        desktop_dirs = [
            Path('/usr/share/applications'),
            Path('/usr/local/share/applications'),
            Path.home() / '.local/share/applications',
            Path('/var/lib/flatpak/exports/share/applications'),
            Path.home() / '.local/share/flatpak/exports/share/applications',
        ]
        
        image_categories = {
            'Graphics', 'Photography', 'ImageProcessing', 'ImageView',
            'TextEditor', 'WordProcessor', 'Office', 'Presentation',
            'IDE', 'Development', 'WebBrowser', 'Email', 'InstantMessaging',
            'NoteTaking', 'Diagram', 'VectorGraphics', 'RasterGraphics'
        }
        
        image_mime_types = {
            'image/png', 'image/jpeg', 'image/gif', 'image/bmp',
            'image/tiff', 'image/webp', 'image/x-icon', 'image/svg+xml'
        }
        
        for desktop_dir in desktop_dirs:
            if not desktop_dir.exists():
                continue
            
            for desktop_file in desktop_dir.glob('*.desktop'):
                try:
                    app_info = self._parse_desktop_file(desktop_file)
                    if app_info and self._supports_images(app_info, image_categories, image_mime_types):
                        apps.append(app_info)
                except Exception:
                    continue
        
        return apps
    
    def _parse_desktop_file(self, path: Path) -> Optional[Dict[str, Any]]:
        """Parse a .desktop file."""
        info = {
            'name': '',
            'executable': '',
            'path': path,
            'categories': [],
            'mime_types': [],
            'exec': '',
            'try_exec': '',
            'version': None,
        }
        
        try:
            with open(path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line.startswith('Name='):
                        info['name'] = line[5:]
                    elif line.startswith('Exec='):
                        info['exec'] = line[5:]
                        # Extract executable name
                        exec_cmd = line[5:].split()[0]
                        info['executable'] = Path(exec_cmd).name
                    elif line.startswith('TryExec='):
                        info['try_exec'] = line[8:]
                    elif line.startswith('Categories='):
                        info['categories'] = [c.strip() for c in line[11:].split(';') if c.strip()]
                    elif line.startswith('MimeType='):
                        info['mime_types'] = [m.strip() for m in line[9:].split(';') if m.strip()]
                    elif line.startswith('Version='):
                        info['version'] = line[8:]
        except Exception:
            return None
        
        if not info['name'] or not info['executable']:
            return None
        
        return info
    
    def _supports_images(
        self,
        app_info: Dict[str, Any],
        image_categories: set,
        image_mime_types: set
    ) -> bool:
        """Check if application supports images."""
        # Check categories
        for cat in app_info.get('categories', []):
            if cat in image_categories:
                return True
        
        # Check MIME types
        for mime in app_info.get('mime_types', []):
            if mime in image_mime_types or mime.startswith('image/'):
                return True
        
        # Check known image applications
        known_image_apps = {
            'gimp', 'krita', 'inkscape', 'blender', 'darktable', 'rawtherapee',
            'libreoffice', 'libreoffice-writer', 'libreoffice-impress', 'libreoffice-draw',
            'firefox', 'chrome', 'chromium', 'brave', 'vivaldi',
            'code', 'code-oss', 'vim', 'nvim', 'emacs', 'gedit', 'kate', 'mousepad',
            'thunderbird', 'evolution', 'geary',
            'slack', 'discord', 'telegram-desktop', 'signal',
            'obsidian', 'notion', 'joplin', 'standard-notes',
            'eog', 'feh', 'sxiv', 'mpv', 'vlc', 'gwenview', 'ristretto',
            'nomacs', 'xviewer', 'mirage', 'geeqie',
        }
        
        if app_info['executable'].lower() in known_image_apps:
            return True
        
        # Check name
        name_lower = app_info['name'].lower()
        image_keywords = ['image', 'photo', 'picture', 'graphic', 'draw', 'paint', 'edit', 'view']
        if any(kw in name_lower for kw in image_keywords):
            return True
        
        return False
    
    async def _discover_common_paths(self) -> List[Dict[str, Any]]:
        """Discover applications from common installation paths."""
        apps = []
        common_paths = {
            'gimp': '/usr/bin/gimp',
            'krita': '/usr/bin/krita',
            'inkscape': '/usr/bin/inkscape',
            'blender': '/usr/bin/blender',
            'libreoffice': '/usr/bin/libreoffice',
            'firefox': '/usr/bin/firefox',
            'chrome': '/usr/bin/google-chrome',
            'chromium': '/usr/bin/chromium',
            'code': '/usr/bin/code',
            'vim': '/usr/bin/vim',
            'gedit': '/usr/bin/gedit',
            'thunderbird': '/usr/bin/thunderbird',
        }
        
        for name, path in common_paths.items():
            p = Path(path)
            if p.exists() and os.access(p, os.X_OK):
                apps.append({
                    'name': name.capitalize(),
                    'executable': name,
                    'path': p,
                    'categories': [],
                    'mime_types': [],
                    'exec': str(p),
                })
        
        return apps
    
    async def _discover_package_manager(self) -> List[Dict[str, Any]]:
        """Discover from package manager (basic)."""
        # This would be expanded based on distribution
        return []


async def create_linux_adapter(config: Dict[str, Any]) -> LinuxAdapter:
    """Factory function to create Linux adapter."""
    adapter = LinuxAdapter(config)
    await adapter.initialize()
    return adapter