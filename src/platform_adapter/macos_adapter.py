"""
macOS platform adapter for Relentless Image Persistence Automation.

Uses osascript (AppleScript) for window management, keystrokes, clipboard
and notifications. All user-controlled strings are escaped before being
interpolated into AppleScript source.
"""
from __future__ import annotations

import asyncio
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


def escape_applescript(value: str) -> str:
    """Escape a string for safe interpolation into an AppleScript string literal.

    Handles all control characters and special characters that could break
    AppleScript string literals or allow injection.
    """
    # Order matters: backslash first to avoid double-escaping
    value = value.replace('\\', '\\\\')
    # Escape double quotes for string literals
    value = value.replace('"', '\\"')
    # Escape control characters that AppleScript interprets
    value = value.replace('\n', '\\n')   # newline
    value = value.replace('\r', '\\r')   # carriage return
    value = value.replace('\t', '\\t')   # tab
    value = value.replace('\f', '\\f')   # form feed
    value = value.replace('\b', '\\b')   # backspace
    value = value.replace('\v', '\\v')   # vertical tab
    value = value.replace('\a', '\\a')   # bell
    # Escape AppleScript special characters in string literals
    value = value.replace('\x00', '\\00')  # null
    return value


class MacOSAdapter(PlatformAdapter):
    """macOS platform adapter using osascript and native APIs."""

    # AppleScript cannot synthesize genuine drag-and-drop.
    supports_drag_drop = False

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self._platform_config = config.get('platform', {}).get('macos', {}) or {}
        self._clipboard: ClipboardManager | None = None
        self._initialized = False

    @property
    def platform(self) -> Platform:
        return Platform.MACOS

    async def initialize(self) -> bool:
        """Initialize macOS adapter."""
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
        """Simulate paste operation (Cmd+V)."""
        try:
            script = 'tell application "System Events" to keystroke "v" using command down'
            returncode, _, _ = await run_cmd(['osascript', '-e', script])
            return returncode == 0
        except Exception as e:
            logger.error(f"Paste failed: {e}")
            return False

    async def get_active_window(self) -> dict[str, Any] | None:
        """Get active window info (frontmost app + its front window)."""
        script = '''
        tell application "System Events"
            set frontApp to first application process whose frontmost is true
            set appNames to name of frontApp
            set appPid to unix id of frontApp
            set winName to ""
            try
                set winName to name of front window of frontApp
            end try
            return appNames & "|" & winName & "|" & appPid
        end tell
        '''
        try:
            returncode, stdout, _ = await run_cmd(['osascript', '-e', script])
            if returncode == 0:
                parts = stdout.decode(errors='replace').strip().split('|')
                if len(parts) >= 2:
                    app_name = parts[0]
                    win_name = parts[1] if len(parts) > 1 else ''
                    pid = parts[2] if len(parts) > 2 else ''
                    return {
                        'id': pid if pid.isdigit() else app_name,
                        'title': win_name or app_name,
                        'app': app_name,
                        'pid': int(pid) if pid.isdigit() else None,
                    }
        except Exception as e:
            logger.debug(f"Get active window failed: {e}")
        return None

    async def list_windows(self) -> list[dict[str, Any]]:
        """List visible windows of visible application processes.

        Returns detailed window information including bounds, layer, and state.
        """
        script = '''
        tell application "System Events"
            set output to ""
            repeat with proc in (every application process whose visible is true)
                try
                    set procName to name of proc
                    set procId to unix id of proc
                    set procBundle to bundle identifier of proc
                    repeat with w in (every window of proc)
                        try
                            set winName to name of w
                            set winId to id of w
                            set winBounds to position of w & "x" & size of w
                            set winLayer to value of attribute "AXLayer" of w
                            set winMinimized to value of attribute "AXMinimized" of w
                            set output to output & winName & tab & procName & tab & procId & tab & procBundle & tab & winId & tab & winBounds & tab & winLayer & tab & winMinimized & linefeed
                        end try
                    end repeat
                end try
            end repeat
            return output
        end tell
        '''
        try:
            returncode, stdout, _ = await run_cmd(['osascript', '-e', script], timeout=15.0)
            if returncode == 0:
                return self._parse_window_list(stdout.decode(errors='replace'))
        except Exception as e:
            logger.debug(f"List windows failed: {e}")
        return []

    def _parse_window_list(self, output: str) -> list[dict[str, Any]]:
        """Parse the TAB-separated AppleScript window list with extended metadata."""
        windows: list[dict[str, Any]] = []
        for line in output.splitlines():
            line = line.rstrip('\r')
            if not line:
                continue
            parts = line.split('\t')
            if len(parts) < 2:
                continue
            win_name = parts[0].strip()
            proc_name = parts[1].strip()
            proc_id = parts[2].strip() if len(parts) > 2 else ''
            proc_bundle = parts[3].strip() if len(parts) > 3 else ''
            win_id = parts[4].strip() if len(parts) > 4 else ''
            win_bounds = parts[5].strip() if len(parts) > 5 else ''
            win_layer = parts[6].strip() if len(parts) > 6 else ''
            win_minimized = parts[7].strip() if len(parts) > 7 else ''
            if not win_name and not proc_name:
                continue
            windows.append({
                'id': win_id if win_id.isdigit() else (proc_id if proc_id.isdigit() else f"{proc_name}:{win_name}"),
                'title': win_name or proc_name,
                'app': proc_name,
                'pid': int(proc_id) if proc_id.isdigit() else None,
                'bundle_id': proc_bundle or None,
                'window_id': win_id if win_id.isdigit() else None,
                'bounds': win_bounds if win_bounds else None,
                'layer': win_layer if win_layer else None,
                'minimized': win_minimized.lower() == 'true' if win_minimized else False,
                'class': proc_name,
            })
        return windows

    async def focus_window(self, window_id: str) -> bool:
        """Focus a window by process id (numeric) or activate app by name.

        Verifies that the window/app was actually focused by checking
        the active window after the focus attempt.
        """
        if str(window_id).isdigit():
            script = (
                'tell application "System Events"'
                f' to set frontmost of (first application process whose unix id is {window_id}) to true'
            )
            returncode, _, _ = await run_cmd(['osascript', '-e', script])
            if returncode != 0:
                return False
        else:
            # Fallback: treat the id as an application name.
            app_name = escape_applescript(str(window_id))
            script = f'tell application "System Events" to set frontmost of process "{app_name}" to true'
            returncode, _, _ = await run_cmd(['osascript', '-e', script])
            if returncode != 0:
                return False

        # Verify the window/app was actually focused
        await asyncio.sleep(0.1)
        active = await self.get_active_window()
        if active:
            # Check if the focused app matches
            if str(window_id).isdigit():
                return active.get('pid') == int(window_id)
            else:
                return active.get('app', '').lower() == str(window_id).lower()
        return False

    async def send_keys(self, keys: str, target_window: str | None = None) -> bool:
        """Send keystrokes to the frontmost application."""
        try:
            if target_window:
                await self.focus_window(target_window)
                await asyncio.sleep(0.1)

            key, modifiers = self._parse_keys(keys)
            key_literal = escape_applescript(key)
            modifier_str = ''
            if modifiers:
                modifier_str = ' using {' + ', '.join(modifiers) + '}'

            script = f'tell application "System Events" to keystroke "{key_literal}"{modifier_str}'
            returncode, _, stderr = await run_cmd(['osascript', '-e', script])
            if returncode != 0:
                logger.debug(f"send_keys failed: {stderr.decode(errors='replace')[:200]}")
            return returncode == 0
        except Exception as e:
            logger.error(f"Send keys failed: {e}")
            return False

    def _parse_keys(self, keys: str) -> tuple[str, list[str]]:
        """Parse 'ctrl+shift+v' into (key, [apple modifiers]).

        Supports all standard AppleScript key codes.
        """
        modifier_map = {
            'ctrl': 'control down',
            'control': 'control down',
            'alt': 'option down',
            'option': 'option down',
            'shift': 'shift down',
            'cmd': 'command down',
            'command': 'command down',
            'super': 'command down',
            'win': 'command down',
        }
        key_map = {
            # Return/Enter
            'return': 'return',
            'enter': 'return',
            # Tab
            'tab': 'tab',
            # Space
            'space': 'space',
            # Escape
            'escape': 'escape',
            'esc': 'escape',
            # Delete/Backspace
            'delete': 'delete',
            'backspace': 'delete',
            # Navigation
            'up': 'up arrow',
            'down': 'down arrow',
            'left': 'left arrow',
            'right': 'right arrow',
            'pageup': 'page up',
            'pagedown': 'page down',
            'page_up': 'page up',
            'page_down': 'page down',
            'home': 'home',
            'end': 'end',
            # Insert/Delete
            'insert': 'help',  # AppleScript uses 'help' for insert
            'clear': 'forward delete',
            # Function keys
            'f1': 'f1', 'f2': 'f2', 'f3': 'f3', 'f4': 'f4',
            'f5': 'f5', 'f6': 'f6', 'f7': 'f7', 'f8': 'f8',
            'f9': 'f9', 'f10': 'f10', 'f11': 'f11', 'f12': 'f12',
            'f13': 'f13', 'f14': 'f14', 'f15': 'f15',
            'f16': 'f16', 'f17': 'f17', 'f18': 'f18', 'f19': 'f19',
            # Numpad
            'num0': '0', 'num1': '1', 'num2': '2', 'num3': '3', 'num4': '4',
            'num5': '5', 'num6': '6', 'num7': '7', 'num8': '8', 'num9': '9',
            'num_add': '+', 'num_subtract': '-', 'num_multiply': '*', 'num_divide': '/',
            'num_enter': 'return', 'num_decimal': '.', 'num_delete': 'delete',
            # Special characters
            ',': ',', '.': '.', '/': '/', ';': ';', "'": "'",
            '[': '[', ']': ']', '\\': '\\', '`': '`', '-': '-', '=': '=',
            # Brackets/braces (AppleScript needs special handling)
            'braceleft': '{', 'braceright': '}',
            'parenleft': '(', 'parenright': ')',
        }

        parts = [p.strip().lower() for p in keys.lower().split('+') if p.strip()]
        modifiers: list[str] = []
        key = ''
        for part in parts:
            if part in modifier_map:
                mod = modifier_map[part]
                if mod not in modifiers:
                    modifiers.append(mod)
            else:
                key = key_map.get(part, part)
        return key, modifiers

    async def drag_drop_file(self, file_path: Path, target_window: str) -> bool:
        """Drag and drop is not genuinely supported on macOS via AppleScript."""
        logger.debug("macOS drag-and-drop synthesis not supported; use open_file()")
        return False

    async def open_file(self, file_path: Path, app: str = "") -> bool:
        """Open a file with its default (or specified) macOS application."""
        if not shutil.which('open'):
            return False
        cmd = ['open']
        if app:
            cmd.extend(['-a', app])
        cmd.append(str(file_path))
        returncode, _, _ = await run_cmd(cmd)
        return returncode == 0

    async def take_screenshot(
        self,
        region: tuple[int, int, int, int] | None = None,
        format: str = 'png',
    ) -> bytes | None:
        """Take a screenshot.

        Args:
            region: Optional (x, y, width, height) region to capture.
            format: Image format - 'png', 'jpg', 'tiff', 'bmp', 'pdf'.
        """
        try:
            # Validate format
            valid_formats = {'png', 'jpg', 'jpeg', 'tiff', 'bmp', 'pdf'}
            format_lower = format.lower()
            if format_lower not in valid_formats:
                logger.warning(f"Invalid screenshot format '{format}', defaulting to png")
                format_lower = 'png'

            args = ['screencapture', '-x', '-t', format_lower]
            if region:
                x, y, w, h = region
                args.extend(['-R', f'{x},{y},{w},{h}'])
            args.append('-')  # write to stdout

            returncode, stdout, _ = await run_cmd(args)
            if returncode == 0 and stdout:
                return stdout
        except Exception as e:
            logger.debug(f"Screenshot failed: {e}")
        return None

    async def show_notification(self, title: str, message: str, image_path: Path | None = None) -> bool:
        """Show desktop notification.

        Note: macOS notifications via osascript do not support embedding
        arbitrary images. The `image_path` parameter is accepted for API
        compatibility but will only append the filename to the message.
        For actual image notifications, a bundled macOS app with
        Notification Center entitlements would be required.
        """
        safe_title = escape_applescript(title)
        safe_message = escape_applescript(message)
        if image_path:
            safe_message = f"{safe_message} ({escape_applescript(image_path.name)})"

        script = f'display notification "{safe_message}" with title "{safe_title}"'

        try:
            returncode, _, stderr = await run_cmd(['osascript', '-e', script])
            if returncode != 0:
                logger.debug(f"Notification failed: {stderr.decode(errors='replace')[:200]}")
            return returncode == 0
        except Exception as e:
            logger.debug(f"Notification failed: {e}")
        return False


class MacOSApplicationDiscovery:
    """Discover image-capable applications on macOS."""

    def __init__(self, config: dict[str, Any]):
        self.config = config

    async def discover(self) -> list[dict[str, Any]]:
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

            try:
                app_paths = list(app_dir.glob('*.app'))
            except OSError:
                continue

            for app_path in app_paths:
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


async def create_macos_adapter(config: dict[str, Any]) -> MacOSAdapter:
    """Factory function to create macOS adapter."""
    adapter = MacOSAdapter(config)
    await adapter.initialize()
    return adapter
