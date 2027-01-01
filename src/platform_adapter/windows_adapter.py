"""
Windows platform adapter for Relentless Image Persistence Automation.
"""
from __future__ import annotations
import asyncio
import subprocess
import shutil
import os
import json
from pathlib import Path
from typing import Optional, List, Dict, Any

from ..core.types import (
    Platform, PlatformAdapter, Destination, InteractionMethod,
    ApplicationCapability, AutomationAction, ActionStatus, ImageInfo
)
from ..utils.logging import get_logger
from ..clipboard.manager import ClipboardManager


logger = get_logger(__name__)


def _decode(raw: bytes) -> str:
    """Decode subprocess output tolerantly.

    PowerShell writes console text in the OEM/ANSI codepage, so window titles
    frequently contain bytes that are not valid UTF-8. Strict decoding would
    raise and silently disable window enumeration/pasting.
    """
    return raw.decode(errors='replace')


class WindowsAdapter(PlatformAdapter):
    """Windows platform adapter using PowerShell and UI Automation."""

    # CREATE_NO_WINDOW prevents a console window from flashing and stealing
    # foreground focus, which would redirect SendKeys/paste to the wrong window.
    _CREATE_NO_WINDOW = 0x08000000

    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self._platform_config = config.get('platform', {}).get('windows', {})
        self._clipboard: Optional[ClipboardManager] = None
        self._initialized = False

    async def _run_powershell(
        self,
        script: str,
        stdout: int = asyncio.subprocess.DEVNULL,
        stderr: int = asyncio.subprocess.DEVNULL,
    ):
        """Run a PowerShell script as a headless subprocess (no window flash)."""
        return await asyncio.create_subprocess_exec(
            'powershell', '-NoProfile', '-NonInteractive', '-Command', script,
            stdout=stdout,
            stderr=stderr,
            creationflags=self._CREATE_NO_WINDOW,
        )
    
    @property
    def platform(self) -> Platform:
        return Platform.WINDOWS
    
    async def initialize(self) -> bool:
        """Initialize Windows adapter."""
        # Check for PowerShell
        if not shutil.which('powershell') and not shutil.which('pwsh'):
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
            self._clipboard = None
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
        """Simulate paste operation (Ctrl+V)."""
        try:
            ps_script = '''
            Add-Type -AssemblyName System.Windows.Forms
            [System.Windows.Forms.SendKeys]::SendWait("^v")
            '''
            proc = await self._run_powershell(ps_script)
            await proc.communicate()
            return proc.returncode == 0
        except Exception as e:
            logger.error(f"Paste failed: {e}")
            return False
    
    async def get_active_window(self) -> Optional[Dict[str, Any]]:
        """Get active window info."""
        ps_script = '''
        Add-Type @"
        using System;
        using System.Runtime.InteropServices;
        using System.Text;
        public class Win32 {
            [DllImport("user32.dll")]
            public static extern IntPtr GetForegroundWindow();
            [DllImport("user32.dll")]
            public static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int count);
            [DllImport("user32.dll")]
            public static extern int GetWindowTextLength(IntPtr hWnd);
            [DllImport("user32.dll", SetLastError = true)]
            public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
            [DllImport("user32.dll", CharSet = CharSet.Auto)]
            public static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);
        }
"@
        $hWnd = [Win32]::GetForegroundWindow()
        $length = [Win32]::GetWindowTextLength($hWnd)
        $sb = New-Object System.Text.StringBuilder($length + 1)
        [Win32]::GetWindowText($hWnd, $sb, $sb.Capacity) | Out-Null
        $title = $sb.ToString()
        $procId = 0
        [Win32]::GetWindowThreadProcessId($hWnd, [ref]$procId) | Out-Null
        $cb = New-Object System.Text.StringBuilder(256)
        [Win32]::GetClassName($hWnd, $cb, 256) | Out-Null
        # Use a delimiter unlikely to appear in window titles
        Write-Output ("{0}\u001F{1}\u001F{2}\u001F{3}" -f $title, $hWnd, $procId, $cb.ToString())
        '''
        try:
            proc = await asyncio.create_subprocess_exec(
                'powershell', '-NoProfile', '-Command', ps_script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                output = _decode(stdout).strip()
                # Split by Unicode Unit Separator (U+001F)
                parts = output.split('\u001f')
                if len(parts) >= 4:
                    return {
                        'id': parts[1],
                        'title': parts[0],
                        'pid': int(parts[2]) if parts[2].isdigit() else None,
                        'class': parts[3],
                    }
        except Exception as e:
            logger.debug(f"Get active window failed: {e}")
        return None
    
    async def list_windows(self) -> List[Dict[str, Any]]:
        """List all visible windows."""
        ps_script = '''
        Add-Type @"
        using System;
        using System.Collections.Generic;
        using System.Runtime.InteropServices;
        using System.Text;

        public class Win32 {
            [DllImport("user32.dll")]
            public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
            [DllImport("user32.dll")]
            public static extern bool IsWindowVisible(IntPtr hWnd);
            [DllImport("user32.dll")]
            public static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int count);
            [DllImport("user32.dll")]
            public static extern int GetWindowTextLength(IntPtr hWnd);
            [DllImport("user32.dll", SetLastError = true)]
            public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
            [DllImport("user32.dll", CharSet = CharSet.Auto)]
            public static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);
            public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

            public static List<string> windows = new List<string>();

            public static bool Callback(IntPtr hWnd, IntPtr lParam) {
                if (IsWindowVisible(hWnd)) {
                    int length = GetWindowTextLength(hWnd);
                    if (length > 0) {
                        StringBuilder sb = new StringBuilder(length + 1);
                        GetWindowText(hWnd, sb, sb.Capacity);
                        string title = sb.ToString();
                        uint procId = 0;
                        GetWindowThreadProcessId(hWnd, out procId);
                        StringBuilder cb = new StringBuilder(256);
                        GetClassName(hWnd, cb, 256);
                        // Escape delimiters inside fields, join with unit separator
                        string t = title.Replace("\\u001F", " ");
                        string c = cb.ToString().Replace("\\u001F", " ");
                        windows.Add(t + "\\u001F" + hWnd.ToString() + "\\u001F" + ((int)procId).ToString() + "\\u001F" + c);
                    }
                }
                return true;
            }

            public static List<string> GetWindows() {
                windows.Clear();
                EnumWindows(Callback, IntPtr.Zero);
                return windows;
            }
        }
"@

[Win32]::GetWindows() | ForEach-Object { $_ }
        '''
        try:
            proc = await asyncio.create_subprocess_exec(
                'powershell', '-NoProfile', '-Command', ps_script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                windows = []
                for line in _decode(stdout).splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    parts = line.split('\u001f')
                    if len(parts) >= 4:
                        windows.append({
                            'id': parts[1],
                            'title': parts[0],
                            'pid': int(parts[2]) if parts[2].isdigit() else None,
                            'class': parts[3],
                        })
                return windows
        except Exception as e:
            logger.debug(f"List windows failed: {e}")
        return []
    
    async def focus_window(self, window_id: str) -> bool:
        """Focus a specific window."""
        ps_script = f'''
        Add-Type @"
        using System;
        using System.Runtime.InteropServices;
        public class Win32 {{
            [DllImport("user32.dll")]
            public static extern bool SetForegroundWindow(IntPtr hWnd);
            [DllImport("user32.dll")]
            public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
        }}
"@
        $hWnd = [IntPtr]::new({window_id})
        [Win32]::ShowWindow($hWnd, 5)  # SW_SHOW
        [Win32]::SetForegroundWindow($hWnd)
        '''
        try:
            proc = await self._run_powershell(ps_script)
            await proc.communicate()
            return proc.returncode == 0
        except Exception as e:
            logger.debug(f"Focus window failed: {e}")
            return False
    
    async def send_keys(self, keys: str, target_window: Optional[str] = None) -> bool:
        """Send keystrokes to a window."""
        if target_window:
            await self.focus_window(target_window)
            await asyncio.sleep(0.05)
        
        # Convert to SendKeys format
        sendkeys = self._convert_to_sendkeys(keys)
        
        ps_script = f'''
        Add-Type -AssemblyName System.Windows.Forms
        [System.Windows.Forms.SendKeys]::SendWait("{sendkeys}")
        '''
        try:
            proc = await self._run_powershell(ps_script)
            await proc.communicate()
            return proc.returncode == 0
        except Exception as e:
            logger.error(f"Send keys failed: {e}")
            return False
    
    def _convert_to_sendkeys(self, keys: str) -> str:
        """Convert key notation to SendKeys format."""
        key_map = {
            'ctrl': '^',
            'alt': '%',
            'shift': '+',
            'win': '^',  # Windows key not directly supported
            'return': '{ENTER}',
            'enter': '{ENTER}',
            'tab': '{TAB}',
            'space': ' ',
            'escape': '{ESC}',
            'esc': '{ESC}',
            'up': '{UP}',
            'down': '{DOWN}',
            'left': '{LEFT}',
            'right': '{RIGHT}',
            'f1': '{{F1}}', 'f2': '{{F2}}', 'f3': '{{F3}}', 'f4': '{{F4}}',
            'f5': '{{F5}}', 'f6': '{{F6}}', 'f7': '{{F7}}', 'f8': '{{F8}}',
            'f9': '{{F9}}', 'f10': '{{F10}}', 'f11': '{{F11}}', 'f12': '{{F12}}',
        }
        
        parts = keys.lower().split('+')
        result = ''
        for part in parts[:-1]:
            if part in key_map:
                result += key_map[part]
        
        last = parts[-1]
        if last in key_map:
            result += key_map[last]
        else:
            result += last
        
        return result
    
    async def drag_drop_file(self, file_path: Path, target_window: str) -> bool:
        """Drag and drop a file to a window (simulated via open dialog)."""
        return await self.send_keys('ctrl+o', target_window)
    
    async def take_screenshot(self, region: Optional[tuple] = None) -> Optional[bytes]:
        """Take a screenshot."""
        ps_script = '''
        Add-Type -AssemblyName System.Drawing
        Add-Type -AssemblyName System.Windows.Forms
        $screen = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
        $bitmap = New-Object System.Drawing.Bitmap($screen.Width, $screen.Height)
        $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
        $graphics.CopyFromScreen(0, 0, 0, 0, $bitmap.Size)
        $stream = New-Object System.IO.MemoryStream
        $bitmap.Save($stream, [System.Drawing.Imaging.ImageFormat]::Png)
        [Convert]::ToBase64String($stream.ToArray())
        '''
        try:
            proc = await asyncio.create_subprocess_exec(
                'powershell', '-NoProfile', '-Command', ps_script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                import base64
                return base64.b64decode(stdout.decode().strip())
        except Exception as e:
            logger.debug(f"Screenshot failed: {e}")
        return None
    
    async def show_notification(self, title: str, message: str, image_path: Optional[Path] = None) -> bool:
        """Show desktop notification."""
        ps_script = f'''
        [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
        $template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
        $textNodes = $template.GetElementsByTagName("text")
        $textNodes.Item(0).AppendChild($template.CreateTextNode("{title}")) | Out-Null
        $textNodes.Item(1).AppendChild($template.CreateTextNode("{message}")) | Out-Null
        $toast = New-Object Windows.UI.Notifications.ToastNotification($template)
        [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("RelentlessImagePersistence").Show($toast)
        '''
        try:
            proc = await asyncio.create_subprocess_exec(
                'powershell', '-NoProfile', '-Command', ps_script,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
            await proc.communicate()
            return proc.returncode == 0
        except Exception as e:
            logger.debug(f"Notification failed: {e}")
        return False


class WindowsApplicationDiscovery:
    """Discover image-capable applications on Windows."""
    
    def __init__(self, config: Dict[str, Any]):
        self.config = config
    
    async def discover(self) -> List[Dict[str, Any]]:
        """Discover installed applications."""
        apps = []
        
        # Query registry for installed apps
        ps_script = '''
        Get-ItemProperty HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\* |
        Select-Object DisplayName, DisplayVersion, InstallLocation, ExecutablePath |
        Where-Object { $_.DisplayName -and $_.ExecutablePath } |
        ConvertTo-Json -Compress
        '''
        try:
            proc = await asyncio.create_subprocess_exec(
                'powershell', '-NoProfile', '-Command', ps_script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                installed = json.loads(_decode(stdout))
                # ConvertTo-Json yields a single object (dict) when exactly one
                # app matches; normalize to a list.
                if isinstance(installed, dict):
                    installed = [installed]
                for app in installed:
                    if app.get('ExecutablePath'):
                        apps.append({
                            'name': app['DisplayName'],
                            'executable': Path(app['ExecutablePath']).name,
                            'path': Path(app['ExecutablePath']),
                            'version': app.get('DisplayVersion'),
                            'categories': [],
                            'mime_types': [],
                        })
        except Exception as e:
            logger.debug(f"Registry discovery failed: {e}")
        
        # Add known image applications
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
        
        program_files = [Path(os.environ.get('ProgramFiles', 'C:\\Program Files')),
                        Path(os.environ.get('ProgramFiles(x86)', 'C:\\Program Files (x86)'))]

        # Walk each Program Files tree once instead of once per known app
        # (rglob per app name previously walked the whole tree ~20 times).
        found: dict = {}
        for pf in program_files:
            if not pf.exists():
                continue
            try:
                for exe_path in pf.rglob('*.exe'):
                    name = exe_path.name.lower()
                    if name in known_apps and name not in found:
                        found[name] = exe_path
            except (PermissionError, OSError):
                continue

        for exe_name, display_name in known_apps.items():
            exe_path = found.get(exe_name.lower())
            if exe_path and exe_path.is_file():
                apps.append({
                    'name': display_name,
                    'executable': exe_name,
                    'path': exe_path,
                    'categories': [],
                    'mime_types': [],
                })

        return apps


async def create_windows_adapter(config: Dict[str, Any]) -> WindowsAdapter:
    """Factory function to create Windows adapter."""
    adapter = WindowsAdapter(config)
    await adapter.initialize()
    return adapter