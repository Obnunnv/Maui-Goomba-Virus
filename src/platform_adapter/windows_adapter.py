"""
Windows platform adapter for Relentless Image Persistence Automation.

Uses PowerShell for clipboard, window enumeration (Get-Process), focus
(SetForegroundWindow), keystrokes (SendKeys) and toast notifications.
User-controlled strings are escaped before PowerShell interpolation.
"""
from __future__ import annotations

import asyncio
import os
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

# SendKeys special characters that must be brace-escaped to be literal.
SENDKEYS_SPECIALS = set('+^%~(){}[]')


def powershell_escape(value: str) -> str:
    """Escape a string for a PowerShell single-quoted literal."""
    return str(value).replace("'", "''")


def _powershell() -> str | None:
    """Return the best available PowerShell executable."""
    return shutil.which('pwsh') or shutil.which('powershell')


class WindowsAdapter(PlatformAdapter):
    """Windows platform adapter using PowerShell and UI Automation."""

    # SendKeys-based drag simulation is not genuine drag-and-drop.
    supports_drag_drop = False

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self._platform_config = config.get('platform', {}).get('windows', {}) or {}
        self._clipboard: ClipboardManager | None = None
        self._initialized = False

    @property
    def platform(self) -> Platform:
        return Platform.WINDOWS

    async def initialize(self) -> bool:
        """Initialize Windows adapter."""
        if not _powershell():
            logger.error("PowerShell not found")
            return False

        # Initialize clipboard
        self._clipboard = ClipboardManager(self.config.get('clipboard', {}))
        await self._clipboard.initialize()

        self._initialized = True
        logger.info("Windows adapter initialized")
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
        ps = _powershell()
        if not ps:
            return False
        try:
            if target_window:
                await self.focus_window(target_window)
                await asyncio.sleep(0.1)

            ps_script = (
                "Add-Type -AssemblyName System.WindowsForms\n"
                "[System.Windows.Forms.SendKeys]::SendWait('^v')\n"
            )
            returncode, _, _ = await run_cmd([ps, '-NoProfile', '-Command', ps_script])
            return returncode == 0
        except Exception as e:
            logger.error(f"Paste failed: {e}")
            return False

    async def get_active_window(self) -> dict[str, Any] | None:
        """Get active window info via Get-Process (reliable, no Add-Type)."""
        ps = _powershell()
        if not ps:
            return None
        ps_script = (
            "$p = Get-Process | Where-Object { $_.MainWindowHandle -ne 0 } | "
            "Select-Object -First 1 -Property Id, MainWindowTitle, ProcessName\n"
            "if ($p) { \"$($p.MainWindowTitle)|$($p.MainWindowHandle)|$($p.Id)|$($p.ProcessName)\" }\n"
        )
        try:
            returncode, stdout, _ = await run_cmd([ps, '-NoProfile', '-Command', ps_script])
            if returncode == 0:
                line = stdout.decode(errors='replace').strip()
                if line:
                    parts = line.split('|')
                    if len(parts) >= 3:
                        return {
                            'id': parts[1],
                            'title': parts[0],
                            'pid': int(parts[2]) if parts[2].isdigit() else None,
                            'class': parts[3] if len(parts) > 3 else '',
                        }
        except Exception as e:
            logger.debug(f"Get active window failed: {e}")
        return None

    async def list_windows(self) -> list[dict[str, Any]]:
        """List visible windows via Get-Process MainWindowTitle.

        This is markedly more reliable than EnumWindows through a PowerShell
        delegate, which silently fails on many systems.
        """
        ps = _powershell()
        if not ps:
            return []
        ps_script = (
            "Get-Process | Where-Object { $_.MainWindowTitle -and $_.MainWindowHandle -ne 0 } | "
            "ForEach-Object { \"$($_.MainWindowTitle)|$($_.MainWindowHandle)|$($_.Id)|$($_.ProcessName)\" }\n"
        )
        try:
            returncode, stdout, _ = await run_cmd([ps, '-NoProfile', '-Command', ps_script], timeout=20.0)
            if returncode != 0:
                return []
            windows = []
            for line in stdout.decode(errors='replace').splitlines():
                line = line.strip()
                if not line:
                    continue
                parts = line.split('|')
                if len(parts) >= 2:
                    windows.append({
                        'id': parts[1],
                        'title': parts[0],
                        'pid': int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None,
                        'class': parts[3] if len(parts) > 3 else '',
                    })
            return windows
        except Exception as e:
            logger.debug(f"List windows failed: {e}")
            return []

    async def focus_window(self, window_id: str) -> bool:
        """Focus a window by HWND (numeric)."""
        if not str(window_id).isdigit():
            logger.debug(f"focus_window expects a numeric HWND, got {window_id!r}")
            return False

        ps = _powershell()
        if not ps:
            return False
        ps_script = f'''
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class Win32Focus {{
    [DllImport("user32.dll")]
    public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")]
    public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
}}
"@
$hWnd = [IntPtr]::new({window_id})
[Win32Focus]::ShowWindow($hWnd, 5) | Out-Null
[Win32Focus]::SetForegroundWindow($hWnd) | Out-Null
'''
        try:
            returncode, _, _ = await run_cmd([ps, '-NoProfile', '-Command', ps_script])
            return returncode == 0
        except Exception as e:
            logger.debug(f"Focus window failed: {e}")
            return False

    async def send_keys(self, keys: str, target_window: str | None = None) -> bool:
        """Send keystrokes to a window."""
        ps = _powershell()
        if not ps:
            return False
        try:
            if target_window:
                await self.focus_window(target_window)
                await asyncio.sleep(0.05)

            sendkeys = self._convert_to_sendkeys(keys)
            if sendkeys is None:
                logger.error(f"Cannot convert key specification: {keys!r}")
                return False

            # SendKeys syntax uses no single quotes; escaping them by doubling
            # is sufficient for the PowerShell single-quoted literal below.
            ps_literal = sendkeys.replace("'", "''")
            ps_script = (
                "Add-Type -AssemblyName System.Windows.Forms\n"
                f"[System.Windows.Forms.SendKeys]::SendWait('{ps_literal}')\n"
            )
            returncode, _, _ = await run_cmd([ps, '-NoProfile', '-Command', ps_script])
            return returncode == 0
        except Exception as e:
            logger.error(f"Send keys failed: {e}")
            return False

    def _convert_to_sendkeys(self, keys: str) -> str | None:
        """Convert key notation to SendKeys format.

        Returns None when the specification cannot be represented.
        """
        key_map = {
            'ctrl': '^',
            'control': '^',
            'alt': '%',
            'shift': '+',
            'return': '{ENTER}',
            'enter': '{ENTER}',
            'tab': '{TAB}',
            'space': ' ',
            'escape': '{ESC}',
            'esc': '{ESC}',
            'backspace': '{BACKSPACE}',
            'delete': '{DELETE}',
            'up': '{UP}',
            'down': '{DOWN}',
            'left': '{LEFT}',
            'right': '{RIGHT}',
            'home': '{HOME}',
            'end': '{END}',
            'pageup': '{PGUP}',
            'pagedown': '{PGDN}',
            'f1': '{F1}', 'f2': '{F2}', 'f3': '{F3}', 'f4': '{F4}',
            'f5': '{F5}', 'f6': '{F6}', 'f7': '{F7}', 'f8': '{F8}',
            'f9': '{F9}', 'f10': '{F10}', 'f11': '{F11}', 'f12': '{F12}',
            # '+' is both the modifier separator and a literal character in
            # this notation; 'plus' disambiguates the literal.
            'plus': '{+}',
        }

        parts = [p.strip().lower() for p in keys.split('+') if p.strip()]
        if not parts:
            return None

        result = ''
        # All but the last part are modifiers.
        for part in parts[:-1]:
            if part in ('win', 'meta', 'super', 'cmd'):
                # The Windows key has no SendKeys equivalent; skip it rather
                # than silently sending a wrong key.
                logger.debug("Windows-key shortcut not supported by SendKeys; ignoring modifier")
                continue
            if part in key_map:
                result += key_map[part]
            else:
                logger.debug(f"Unknown modifier {part!r}; ignoring")

        last = parts[-1]
        if last in key_map:
            result += key_map[last]
        elif len(last) == 1:
            # Literal character: brace-escape SendKeys specials.
            if last in SENDKEYS_SPECIALS:
                result += '{' + last + '}'
            else:
                result += last
        else:
            # Multi-character literal (e.g. a word): escape specials per char.
            for ch in last:
                result += ('{' + ch + '}') if ch in SENDKEYS_SPECIALS else ch

        return result

    async def drag_drop_file(self, file_path: Path, target_window: str) -> bool:
        """Drag and drop is not genuinely supported; use open_file() instead."""
        logger.debug("Windows drag-and-drop synthesis not supported; use open_file()")
        return False

    async def open_file(self, file_path: Path, app: str = "") -> bool:
        """Open a file with its default (or specified) Windows application."""
        ps = _powershell()
        if not ps:
            return False
        path_literal = powershell_escape(str(file_path))
        if app:
            app_literal = powershell_escape(app)
            ps_script = (
                "$ErrorActionPreference = 'Stop'; "
                f"Start-Process -FilePath '{app_literal}' -ArgumentList '{path_literal}'\n"
            )
        else:
            ps_script = f"$ErrorActionPreference = 'Stop'; Invoke-Item '{path_literal}'\n"
        try:
            returncode, _, stderr = await run_cmd([ps, '-NoProfile', '-Command', ps_script])
            if returncode != 0:
                logger.debug(f"open_file failed: {stderr.decode(errors='replace')[:200]}")
            return returncode == 0
        except Exception as e:
            logger.debug(f"open_file failed: {e}")
            return False

    async def take_screenshot(self, region: tuple[int, int, int, int] | None = None) -> bytes | None:
        """Take a screenshot."""
        ps = _powershell()
        if not ps:
            return None
        ps_script = '''
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Windows.Forms
$screen = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$bitmap = New-Object System.Drawing.Bitmap($screen.Width, $screen.Height)
$graphics = [System.Drawing.Graphics]::FromImage($bitmap)
try {
    $graphics.CopyFromScreen(0, 0, 0, 0, $bitmap.Size)
    $stream = New-Object System.IO.MemoryStream
    $bitmap.Save($stream, [System.Drawing.Imaging.ImageFormat]::Png)
    [Convert]::ToBase64String($stream.ToArray())
} finally {
    $graphics.Dispose()
    $bitmap.Dispose()
}
'''
        try:
            returncode, stdout, _ = await run_cmd([ps, '-NoProfile', '-Command', ps_script], timeout=30.0)
            if returncode == 0:
                import base64
                output = stdout.decode(errors='replace').strip()
                if output:
                    try:
                        return base64.b64decode(output)
                    except ValueError:
                        logger.debug("Screenshot output was not valid base64")
        except Exception as e:
            logger.debug(f"Screenshot failed: {e}")
        return None

    async def show_notification(self, title: str, message: str, image_path: Path | None = None) -> bool:
        """Show a Windows toast notification.

        Toasts require a packaged-app identity on some Windows editions;
        failures are reported (not faked as success).
        """
        ps = _powershell()
        if not ps:
            return False
        safe_title = powershell_escape(title)
        safe_message = powershell_escape(message)
        if image_path:
            safe_message = f"{safe_message} ({powershell_escape(image_path.name)})"

        ps_script = f'''
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$textNodes = $template.GetElementsByTagName("text")
$textNodes.Item(0).AppendChild($template.CreateTextNode('{safe_title}')) | Out-Null
$textNodes.Item(1).AppendChild($template.CreateTextNode('{safe_message}')) | Out-Null
$toast = New-Object Windows.UI.Notifications.ToastNotification($template)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("RelentlessImagePersistence").Show($toast)
'''
        try:
            returncode, _, stderr = await run_cmd([ps, '-NoProfile', '-Command', ps_script])
            if returncode != 0:
                logger.debug(f"Toast notification failed: {stderr.decode(errors='replace')[:200]}")
            return returncode == 0
        except Exception as e:
            logger.debug(f"Notification failed: {e}")
        return False


class WindowsApplicationDiscovery:
    """Discover image-capable applications on Windows."""

    def __init__(self, config: dict[str, Any]):
        self.config = config

    async def discover(self) -> list[dict[str, Any]]:
        """Discover installed applications."""
        apps = []

        ps = _powershell()
        if ps:
            # Query registry for installed apps (64-bit and 32-bit views).
            ps_script = '''
$ErrorActionPreference = 'SilentlyContinue'
$paths = @(
    'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',
    'HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*'
)
foreach ($path in $paths) {
    Get-ItemProperty $path |
        Where-Object { $_.DisplayName -and $_.ExecutablePath } |
        Select-Object DisplayName, DisplayVersion, ExecutablePath |
        ForEach-Object { "$($_.DisplayName)|$($_.DisplayVersion)|$($_.ExecutablePath)" }
}
'''
            try:
                returncode, stdout, _ = await run_cmd([ps, '-NoProfile', '-Command', ps_script], timeout=60.0)
                if returncode == 0:
                    seen = set()
                    for line in stdout.decode(errors='replace').splitlines():
                        parts = line.split('|')
                        if len(parts) >= 3 and parts[2] and parts[0] not in seen:
                            seen.add(parts[0])
                            apps.append({
                                'name': parts[0],
                                'executable': Path(parts[2]).name,
                                'path': Path(parts[2]),
                                'version': parts[1] or None,
                                'categories': [],
                                'mime_types': [],
                            })
            except Exception as e:
                logger.debug(f"Registry discovery failed: {e}")

        # Add known image applications from Program Files
        known_apps = {
            'mspaint.exe': 'Paint',
            'notepad.exe': 'Notepad',
            'write.exe': 'WordPad',
            'firefox.exe': 'Firefox',
            'chrome.exe': 'Chrome',
            'msedge.exe': 'Edge',
            'code.exe': 'VS Code',
            'devenv.exe': 'Visual Studio',
            'winword.exe': 'Word',
            'powerpnt.exe': 'PowerPoint',
            'excel.exe': 'Excel',
            'outlook.exe': 'Outlook',
            'teams.exe': 'Teams',
            'slack.exe': 'Slack',
            'discord.exe': 'Discord',
            'telegram.exe': 'Telegram',
            'obsidian.exe': 'Obsidian',
            'gimp-2.10.exe': 'GIMP',
            'krita.exe': 'Krita',
            'inkscape.exe': 'Inkscape',
            'blender.exe': 'Blender',
        }

        # Note: 'ProgramFiles'/'ProgramFiles(x86)' are the canonical (mixed-case)
        # Windows environment variable names; SIM112 assumes Unix conventions.
        program_files = [
            Path(os.environ.get('ProgramFiles', 'C:\\Program Files')),  # noqa: SIM112
            Path(os.environ.get('ProgramFiles(x86)', 'C:\\Program Files (x86)')),  # noqa: SIM112
            Path(os.environ.get('LOCALAPPDATA', '')),
        ]

        for pf in program_files:
            if not str(pf) or not pf.exists():
                continue
            try:
                # Bounded depth scan: program files are rarely deeper than 3 levels.
                for exe_name, display_name in known_apps.items():
                    found = False
                    for candidate in pf.glob(f'*/*/{exe_name}'):
                        if candidate.is_file():
                            apps.append({
                                'name': display_name,
                                'executable': exe_name,
                                'path': candidate,
                                'categories': [],
                                'mime_types': [],
                            })
                            found = True
                            break
                    if not found:
                        for candidate in pf.glob(f'*/{exe_name}'):
                            if candidate.is_file():
                                apps.append({
                                    'name': display_name,
                                    'executable': exe_name,
                                    'path': candidate,
                                    'categories': [],
                                    'mime_types': [],
                                })
                                break
            except OSError as e:
                logger.debug(f"Program Files scan failed for {pf}: {e}")

        return apps


async def create_windows_adapter(config: dict[str, Any]) -> WindowsAdapter:
    """Factory function to create Windows adapter."""
    adapter = WindowsAdapter(config)
    await adapter.initialize()
    return adapter
