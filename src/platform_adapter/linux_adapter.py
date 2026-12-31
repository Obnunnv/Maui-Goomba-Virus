"""
Linux platform adapter for Relentless Image Persistence Automation.

Uses X11 tools (xdotool/wmctrl/xprop) with Wayland fallbacks (wl-copy and
wl-clipboard where available). All external commands go through the
cancellation-safe subprocess helper so emergency stop never leaks processes.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
from pathlib import Path
from typing import Any

from ..clipboard.manager import ClipboardManager
from ..core.types import (
    ImageInfo,
    Platform,
    PlatformAdapter,
)
from ..utils.logging import get_logger
from ..utils.subprocess import run_cmd

logger = get_logger(__name__)


class LinuxAdapter(PlatformAdapter):
    """Linux platform adapter using X11/Wayland tools."""

    # Genuine drag-and-drop synthesis is not implemented (xdotool cannot do
    # X11 drag operations reliably); providers must not offer it.
    supports_drag_drop = False

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self._platform_config = config.get('platform', {}).get('linux', {}) or {}
        self._clipboard: ClipboardManager | None = None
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

    async def get_clipboard_image(self) -> bytes | None:
        """Get image from clipboard."""
        if self._clipboard:
            return await self._clipboard.get_image()
        return None

    async def set_clipboard_image(self, image_data: bytes, mime_type: str) -> bool:
        """Set image to clipboard."""
        if self._clipboard:
            import base64
            import hashlib
            checksum = hashlib.sha256(image_data).hexdigest()
            data_url = f"data:{mime_type};base64,{base64.b64encode(image_data).decode()}"
            img = ImageInfo(
                path=Path("clipboard"),
                format=mime_type.rsplit('/', maxsplit=1)[-1],
                size_bytes=len(image_data),
                width=0,
                height=0,
                mime_type=mime_type,
                data_url=data_url,
                checksum=checksum
            )
            return await self._clipboard.set_image(img)
        return False

    async def paste(self, target_window: str | None = None) -> bool:
        """Simulate paste operation (Ctrl+V)."""
        if not shutil.which('xdotool'):
            logger.error("xdotool not available for paste")
            return False

        try:
            if target_window:
                await self.focus_window(target_window)
                await asyncio.sleep(0.1)

            returncode, _, _ = await run_cmd(['xdotool', 'key', 'ctrl+v'])
            return returncode == 0
        except Exception as e:
            logger.error(f"Paste failed: {e}")
            return False

    async def get_active_window(self) -> dict[str, Any] | None:
        """Get active window info."""
        if not shutil.which('xdotool'):
            return None

        try:
            returncode, stdout, _ = await run_cmd(['xdotool', 'getactivewindow'])
            if returncode != 0:
                return None

            window_id = stdout.decode(errors='replace').strip()
            if not window_id:
                return None

            return await self._get_window_info(window_id)
        except Exception as e:
            logger.debug(f"Get active window failed: {e}")
            return None

    async def _get_window_info(self, window_id: str) -> dict[str, Any] | None:
        """Get detailed window information."""
        try:
            # Get window name
            returncode, stdout, _ = await run_cmd(['xdotool', 'getwindowname', window_id])
            name = stdout.decode(errors='replace').strip() if returncode == 0 else "Unknown"

            # Get window PID
            returncode, stdout, _ = await run_cmd(['xdotool', 'getwindowpid', window_id])
            pid_text = stdout.decode(errors='replace').strip() if returncode == 0 else ""
            pid = int(pid_text) if pid_text.isdigit() else None

            # Get window class
            wm_class = ""
            if shutil.which('xprop'):
                returncode, stdout, _ = await run_cmd(['xprop', '-id', window_id, 'WM_CLASS'])
                if returncode == 0:
                    match = re.search(r'WM_CLASS\(STRING\) = "([^"]+)"', stdout.decode(errors='replace'))
                    if match:
                        wm_class = match.group(1)

            return {
                'id': window_id,
                'title': name,
                'pid': pid,
                'class': wm_class,
                'desktop': await self._get_window_desktop(window_id),
            }
        except Exception as e:
            logger.debug(f"Get window info failed: {e}")
            return None

    async def _get_window_desktop(self, window_id: str) -> int:
        """Get window desktop number."""
        try:
            if not shutil.which('xprop'):
                return 0
            returncode, stdout, _ = await run_cmd(['xprop', '-id', window_id, '_NET_WM_DESKTOP'])
            if returncode == 0:
                match = re.search(r'_NET_WM_DESKTOP.*= (\d+)', stdout.decode(errors='replace'))
                if match:
                    return int(match.group(1))
        except Exception:
            pass
        return 0

    async def list_windows(self) -> list[dict[str, Any]]:
        """List all visible windows via wmctrl."""
        if not shutil.which('wmctrl'):
            return []

        try:
            returncode, stdout, _ = await run_cmd(['wmctrl', '-l', '-x'])
            if returncode != 0:
                return []

            windows = []
            for line in stdout.decode(errors='replace').strip().split('\n'):
                if not line:
                    continue
                parts = line.split(None, 4)
                if len(parts) >= 4:
                    window_id, desktop, wm_class, host = parts[:4]
                    title = parts[4] if len(parts) >= 5 else ""
                    windows.append({
                        'id': window_id,
                        'desktop': int(desktop) if desktop.lstrip('-').isdigit() else 0,
                        'class': wm_class,
                        'host': host,
                        'title': title,
                        'pid': None,  # wmctrl doesn't provide PID
                    })
            return windows
        except Exception as e:
            logger.debug(f"List windows failed: {e}")
            return []

    async def focus_window(self, window_id: str) -> bool:
        """Focus a specific window (xdotool, wmctrl fallback)."""
        if shutil.which('xdotool'):
            returncode, _, _ = await run_cmd(
                ['xdotool', 'windowactivate', '--sync', window_id]
            )
            if returncode == 0:
                return True
            logger.debug("xdotool windowactivate failed, trying wmctrl")

        if shutil.which('wmctrl'):
            # wmctrl expects decimal or hex window id; normalize.
            wid = window_id
            try:
                wid = hex(int(window_id, 16))
            except (ValueError, TypeError):
                wid = window_id
            returncode, _, _ = await run_cmd(['wmctrl', '-i', '-a', wid])
            return returncode == 0

        return False

    async def send_keys(self, keys: str, target_window: str | None = None) -> bool:
        """Send keystrokes to a window."""
        if not shutil.which('xdotool'):
            return False

        try:
            if target_window:
                await self.focus_window(target_window)
                await asyncio.sleep(0.05)

            key_args = self._parse_keys(keys)

            returncode, _, _ = await run_cmd(['xdotool', 'key', *key_args])
            return returncode == 0
        except Exception as e:
            logger.error(f"Send keys failed: {e}")
            return False

    def _parse_keys(self, keys: str) -> list[str]:
        """Parse key string into xdotool arguments."""
        keys = keys.lower().replace(' ', '')
        parts = keys.split('+')
        result = []
        for part in parts:
            if part in ('ctrl', 'control'):
                result.append('ctrl')
            elif part in ('alt', 'option'):
                result.append('alt')
            elif part == 'shift':
                result.append('shift')
            elif part in ('super', 'win', 'cmd', 'meta'):
                result.append('super')
            else:
                result.append(part)
        return result

    async def drag_drop_file(self, file_path: Path, target_window: str) -> bool:
        """Drag and drop a file to a window.

        X11 drag-and-drop synthesis is not reliably possible with xdotool,
        so this reports unsupported instead of pretending. Use ``open_file``
        (FILE_WRITE method) to display an image with its default application.
        """
        logger.debug("Genuine X11 drag-and-drop is not supported; use open_file()")
        return False

    async def open_file(self, file_path: Path, app: str = "") -> bool:
        """Open a file with the default application (xdg-open / gio / open).

        When ``app`` is given, xdg-open is asked to use it (``-a``); other
        mechanisms cannot select an application and are used as fallbacks.
        """
        if app and shutil.which('xdg-open'):
            returncode, _, stderr = await run_cmd(['xdg-open', '-a', app, str(file_path)])
            if returncode == 0:
                return True
            logger.debug(f"xdg-open -a {app} failed for {file_path}: "
                         f"{stderr.decode(errors='replace')[:120]}")

        for cmd in (['xdg-open', str(file_path)], ['gio', 'open', str(file_path)],
                    ['open', str(file_path)]):
            if shutil.which(cmd[0]):
                returncode, _, _ = await run_cmd(cmd)
                if returncode == 0:
                    return True
                logger.debug(f"{cmd[0]} failed for {file_path}")
        logger.error("No open-file mechanism available (xdg-open/gio/open)")
        return False

    async def take_screenshot(self, region: tuple[int, int, int, int] | None = None) -> bytes | None:
        """Take a screenshot using the first available tool."""
        tools = [
            ['maim', '-'],                      # outputs PNG to stdout
            ['scrot', '-'],                     # outputs to stdout
            ['import', '-window', 'root', 'png:-'],  # ImageMagick to stdout
            ['gnome-screenshot', '-f', '-'],    # some builds support stdout
        ]

        for cmd in tools:
            if shutil.which(cmd[0]):
                try:
                    returncode, stdout, _ = await run_cmd(cmd, capture_stdout=True)
                    if returncode == 0 and stdout and stdout[:4] == b'\x89PNG':
                        return stdout
                    logger.debug(f"{cmd[0]} did not produce PNG output")
                except Exception:
                    continue

        return None

    async def show_notification(self, title: str, message: str, image_path: Path | None = None) -> bool:
        """Show desktop notification via notify-send."""
        if shutil.which('notify-send'):
            try:
                args = ['notify-send', '--hint', 'int:transient:0', title, message]
                if image_path and image_path.exists():
                    args.extend(['-i', str(image_path)])

                returncode, _, _ = await run_cmd(args)
                return returncode == 0
            except Exception as e:
                logger.debug(f"Notification failed: {e}")

        return False

    def get_display_info(self) -> dict[str, Any]:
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

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self._cache: dict[str, Any] = {}

    async def discover(self) -> list[dict[str, Any]]:
        """Discover installed applications that can handle images."""
        applications = []

        # Discover from .desktop files
        applications.extend(await self._discover_desktop_files())

        # Discover from common paths
        applications.extend(await self._discover_common_paths())

        # Deduplicate
        seen = set()
        unique = []
        for app in applications:
            key = (app.get('name', ''), app.get('executable', ''))
            if key not in seen:
                seen.add(key)
                unique.append(app)

        return unique

    async def _discover_desktop_files(self) -> list[dict[str, Any]]:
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

            try:
                entries = list(desktop_dir.glob('*.desktop'))
            except OSError:
                continue

            for desktop_file in entries:
                try:
                    app_info = self._parse_desktop_file(desktop_file)
                    if app_info and self._supports_images(app_info, image_categories, image_mime_types):
                        apps.append(app_info)
                except Exception:
                    continue

        return apps

    def _parse_desktop_file(self, path: Path) -> dict[str, Any] | None:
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
            with open(path, encoding='utf-8', errors='replace') as f:
                for line in f:
                    line = line.strip()
                    if line.startswith('Name=') and not line.startswith('Name['):
                        info['name'] = line[5:]
                    elif line.startswith('Exec='):
                        info['exec'] = line[5:]
                        # Extract executable name (strip field codes like %f, %U)
                        exec_cmd = line[5:].split()[0] if line[5:].split() else ''
                        exec_cmd = re.sub(r'%[fFuUdDnNickvm]', '', exec_cmd)
                        info['executable'] = Path(exec_cmd).name
                    elif line.startswith('TryExec='):
                        info['try_exec'] = line[8:]
                    elif line.startswith('Categories='):
                        info['categories'] = [c.strip() for c in line[11:].split(';') if c.strip()]
                    elif line.startswith('MimeType='):
                        info['mime_types'] = [m.strip() for m in line[9:].split(';') if m.strip()]
                    elif line.startswith('Version='):
                        info['version'] = line[8:]
        except (OSError, UnicodeDecodeError):
            return None

        if not info['name'] or not info['executable']:
            return None

        return info

    def _supports_images(
        self,
        app_info: dict[str, Any],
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
            'nomacs', 'xviewer', 'mirage', 'geeqie', 'nsxiv', 'qimgv',
        }

        if app_info['executable'].lower() in known_image_apps:
            return True

        # Check name
        name_lower = app_info['name'].lower()
        image_keywords = ['image', 'photo', 'picture', 'graphic', 'draw', 'paint', 'edit', 'view']
        if any(kw in name_lower for kw in image_keywords):
            return True

        return False

    async def _discover_common_paths(self) -> list[dict[str, Any]]:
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


async def create_linux_adapter(config: dict[str, Any]) -> LinuxAdapter:
    """Factory function to create Linux adapter."""
    adapter = LinuxAdapter(config)
    await adapter.initialize()
    return adapter
