"""
Windows-specific state capture and restoration for emergency revert.
"""
from __future__ import annotations
import asyncio
import base64
import json
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from ...core.types import Platform
from ...platform_adapter.windows_adapter import WindowsAdapter
from ...clipboard.manager import ClipboardManager
from ..state import (
    PlatformStateHandler,
    ClipboardState,
    WindowState,
    ApplicationState,
    RestoreOperation,
    RestoreResult,
)
from ...utils.logging import get_logger


logger = get_logger(__name__)


class WindowsStateHandler(PlatformStateHandler):
    """Windows implementation of platform state handler."""
    
    def __init__(self, adapter: WindowsAdapter, clipboard: ClipboardManager):
        self._adapter = adapter
        self._clipboard = clipboard
        self._saved_clipboard_text: Optional[str] = None
        self._saved_window_positions: Dict[str, Dict[str, Any]] = {}
    
    async def capture_clipboard_state(self) -> ClipboardState:
        """Capture current Windows clipboard state."""
        state = ClipboardState(platform=Platform.WINDOWS)
        
        try:
            # Try to get image from clipboard
            image_data = await self._clipboard.get_image()
            if image_data:
                state.has_image = True
                state.image_data = image_data
                state.image_format = 'png'  # Windows clipboard returns PNG
            
            # Try to get text from clipboard
            ps_script = '''
            Add-Type -AssemblyName System.Windows.Forms
            if ([System.Windows.Forms.Clipboard]::ContainsText()) {
                [System.Windows.Forms.Clipboard]::GetText()
            }
            '''
            proc = await asyncio.create_subprocess_exec(
                'powershell', '-NoProfile', '-Command', ps_script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                text = stdout.decode().strip()
                if text:
                    state.text_content = text
                    self._saved_clipboard_text = text
        
        except Exception as e:
            logger.debug(f"Failed to capture Windows clipboard state: {e}")
        
        return state
    
    async def restore_clipboard_state(self, state: ClipboardState) -> RestoreOperation:
        """Restore Windows clipboard state."""
        if not state.has_image and not state.text_content:
            return RestoreOperation(
                name="restore_clipboard",
                description="No clipboard state to restore",
                result=RestoreResult.SKIPPED,
            )
        
        errors = []

        try:
            # Restore text FIRST: SetText replaces the whole clipboard content,
            # so restoring text after the image would wipe the image.
            if state.text_content:
                ps_script = f'''
                Add-Type -AssemblyName System.Windows.Forms
                [System.Windows.Forms.Clipboard]::SetText(@"
{state.text_content}
"@)
                '''
                proc = await asyncio.create_subprocess_exec(
                    'powershell', '-NoProfile', '-Command', ps_script,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE
                )
                _, stderr = await proc.communicate()
                if proc.returncode != 0:
                    errors.append(f"Failed to restore clipboard text: {stderr.decode(errors='replace')}")

            # Restore image if present
            if state.has_image and state.image_data:
                success = await self._clipboard._set_image_windows(
                    state.image_data,
                    f"image/{state.image_format or 'png'}"
                )
                if not success:
                    errors.append("Failed to restore clipboard image")

        except Exception as e:
            errors.append(f"Exception during clipboard restore: {e}")
        
        return RestoreOperation(
            name="restore_clipboard",
            description="Restore Windows clipboard contents",
            result=RestoreResult.SUCCESS if not errors else RestoreResult.FAILED,
            error="; ".join(errors) if errors else None,
        )
    
    async def capture_window_state(self) -> WindowState:
        """Capture current Windows window state."""
        state = WindowState()
        
        try:
            # Get active window
            active = await self._adapter.get_active_window()
            if active:
                state.active_window_id = active.get('id')
                state.active_window_title = active.get('title')
                state.active_window_pid = active.get('pid')
            
            # Get all visible windows and their positions
            windows = await self._adapter.list_windows()
            for w in windows:
                win_id = w.get('id')
                if win_id:
                    # Try to get window position via PowerShell
                    pos = await self._get_window_position(win_id)
                    if pos:
                        state.window_positions[win_id] = pos
                        self._saved_window_positions[win_id] = pos
        
        except Exception as e:
            logger.debug(f"Failed to capture Windows window state: {e}")
        
        return state
    
    async def _get_window_position(self, hwnd: str) -> Optional[Dict[str, Any]]:
        """Get window position and size."""
        ps_script = f'''
        Add-Type @"
        using System;
        using System.Runtime.InteropServices;
        public class Win32 {{
            [DllImport("user32.dll")]
            public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
            [StructLayout(LayoutKind.Sequential)]
            public struct RECT {{
                public int Left, Top, Right, Bottom;
            }}
        }}
"@
        $hWnd = [IntPtr]::new({hwnd})
        $rect = New-Object Win32+RECT
        [Win32]::GetWindowRect($hWnd, [ref]$rect) | Out-Null
        Write-Output "$($rect.Left)|$($rect.Top)|$($rect.Right)|$($rect.Bottom)"
        '''
        try:
            proc = await asyncio.create_subprocess_exec(
                'powershell', '-NoProfile', '-Command', ps_script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                parts = stdout.decode().strip().split('|')
                if len(parts) == 4:
                    return {
                        'left': int(parts[0]),
                        'top': int(parts[1]),
                        'right': int(parts[2]),
                        'bottom': int(parts[3]),
                    }
        except Exception:
            pass
        return None
    
    async def restore_window_state(self, state: WindowState) -> RestoreOperation:
        """Restore Windows window state."""
        if not state.active_window_id and not state.window_positions:
            return RestoreOperation(
                name="restore_window_state",
                description="No window state to restore",
                result=RestoreResult.SKIPPED,
            )
        
        errors = []
        restored = 0
        
        try:
            # Restore active window focus
            if state.active_window_id:
                success = await self._adapter.focus_window(state.active_window_id)
                if success:
                    restored += 1
                else:
                    errors.append("Failed to restore active window focus")
            
            # Restore window positions
            for win_id, pos in state.window_positions.items():
                try:
                    success = await self._set_window_position(win_id, pos)
                    if success:
                        restored += 1
                    else:
                        errors.append(f"Failed to restore position for window {win_id}")
                except Exception as e:
                    errors.append(f"Window {win_id}: {e}")
        
        except Exception as e:
            errors.append(f"Exception during window restore: {e}")
        
        return RestoreOperation(
            name="restore_window_state",
            description=f"Restore window focus and {len(state.window_positions)} positions",
            result=RestoreResult.SUCCESS if not errors else (RestoreResult.PARTIAL if restored > 0 else RestoreResult.FAILED),
            error="; ".join(errors) if errors else None,
            details={'restored': restored, 'total': len(state.window_positions) + (1 if state.active_window_id else 0)}
        )
    
    async def _set_window_position(self, hwnd: str, pos: Dict[str, int]) -> bool:
        """Set window position and size."""
        ps_script = f'''
        Add-Type @"
        using System;
        using System.Runtime.InteropServices;
        public class Win32 {{
            [DllImport("user32.dll")]
            public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);
            [DllImport("user32.dll")]
            public static extern bool IsWindow(IntPtr hWnd);
        }}
"@
        $hWnd = [IntPtr]::new({hwnd})
        if ([Win32]::IsWindow($hWnd)) {{
            $width = {pos['right']} - {pos['left']}
            $height = {pos['bottom']} - {pos['top']}
            [Win32]::SetWindowPos($hWnd, [IntPtr]::Zero, {pos['left']}, {pos['top']}, $width, $height, 0x0040) | Out-Null
            Write-Output "OK"
        }}
        '''
        try:
            proc = await asyncio.create_subprocess_exec(
                'powershell', '-NoProfile', '-Command', ps_script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            return proc.returncode == 0 and b'OK' in stdout
        except Exception:
            return False
    
    async def capture_application_state(self) -> ApplicationState:
        """Capture Windows application state."""
        state = ApplicationState()
        
        try:
            active = await self._adapter.get_active_window()
            if active:
                state.focused_app_pid = active.get('pid')
                state.focused_app_name = active.get('title')
        
        except Exception as e:
            logger.debug(f"Failed to capture Windows application state: {e}")
        
        return state
    
    async def restore_application_state(self, state: ApplicationState) -> RestoreOperation:
        """Restore Windows application state."""
        if not state.focused_app_pid:
            return RestoreOperation(
                name="restore_application_state",
                description="No application state to restore",
                result=RestoreResult.SKIPPED,
            )
        
        # Try to restore focus to the previously focused application
        try:
            # Get windows and find one matching the PID
            windows = await self._adapter.list_windows()
            for w in windows:
                if w.get('pid') == state.focused_app_pid:
                    success = await self._adapter.focus_window(w.get('id', ''))
                    return RestoreOperation(
                        name="restore_application_state",
                        description=f"Restore focus to {state.focused_app_name or 'application'}",
                        result=RestoreResult.SUCCESS if success else RestoreResult.FAILED,
                        error=None if success else "Failed to focus application window",
                    )
        except Exception as e:
            return RestoreOperation(
                name="restore_application_state",
                description=f"Restore focus to application",
                result=RestoreResult.FAILED,
                error=str(e),
            )
        
        return RestoreOperation(
            name="restore_application_state",
            description="Application not found or not running",
            result=RestoreResult.SKIPPED,
        )


def create_windows_state_handler(
    adapter: WindowsAdapter,
    clipboard: ClipboardManager
) -> WindowsStateHandler:
    """Create Windows state handler."""
    return WindowsStateHandler(adapter, clipboard)