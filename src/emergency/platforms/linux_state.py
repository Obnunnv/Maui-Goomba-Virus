"""
Linux-specific state capture and restoration for emergency revert.

Supports both X11 and Wayland environments.
"""
from __future__ import annotations
import asyncio
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from ...core.types import Platform
from ...clipboard.manager import ClipboardManager
from ...utils.logging import get_logger
from ..state import (
    PlatformStateHandler,
    ClipboardState,
    WindowState,
    ApplicationState,
    RestoreOperation,
    RestoreResult,
)


logger = get_logger(__name__)


class LinuxStateHandler(PlatformStateHandler):
    """Linux implementation of platform state handler."""
    
    def __init__(self, clipboard: ClipboardManager):
        self._clipboard = clipboard
        self._saved_clipboard_text: Optional[str] = None
        self._display_server: Optional[str] = None
        self._detect_display_server()
    
    def _detect_display_server(self) -> None:
        """Detect if running on X11 or Wayland."""
        if os.environ.get('WAYLAND_DISPLAY'):
            self._display_server = 'wayland'
        elif os.environ.get('DISPLAY'):
            self._display_server = 'x11'
        else:
            self._display_server = 'unknown'
    
    def _has_xclip(self) -> bool:
        return shutil.which('xclip') is not None
    
    def _has_xsel(self) -> bool:
        return shutil.which('xsel') is not None
    
    def _has_wl_clipboard(self) -> bool:
        return shutil.which('wl-copy') is not None and shutil.which('wl-paste') is not None
    
    def _has_wmctrl(self) -> bool:
        return shutil.which('wmctrl') is not None
    
    def _has_xdotool(self) -> bool:
        return shutil.which('xdotool') is not None
    
    async def capture_clipboard_state(self) -> ClipboardState:
        """Capture current Linux clipboard state."""
        state = ClipboardState(platform=Platform.LINUX)
        
        try:
            # Try to get image from clipboard
            image_data = await self._clipboard.get_image()
            if image_data:
                state.has_image = True
                state.image_data = image_data
                state.image_format = 'png'
            
            # Get text from clipboard
            if self._display_server == 'wayland' and self._has_wl_clipboard():
                proc = await asyncio.create_subprocess_exec(
                    'wl-paste', '--type', 'text/plain',
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL
                )
                stdout, _ = await proc.communicate()
                if proc.returncode == 0:
                    text = stdout.decode(errors='replace').strip()
                    if text:
                        state.text_content = text
                        self._saved_clipboard_text = text
            elif self._display_server == 'x11':
                # Try xclip
                if self._has_xclip():
                    proc = await asyncio.create_subprocess_exec(
                        'xclip', '-selection', 'clipboard', '-o',
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL
                    )
                    stdout, _ = await proc.communicate()
                    if proc.returncode == 0:
                        text = stdout.decode(errors='replace').strip()
                        if text:
                            state.text_content = text
                            self._saved_clipboard_text = text
                # Try xsel as fallback
                elif self._has_xsel():
                    proc = await asyncio.create_subprocess_exec(
                        'xsel', '-b',
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.DEVNULL
                    )
                    stdout, _ = await proc.communicate()
                    if proc.returncode == 0:
                        text = stdout.decode(errors='replace').strip()
                        if text:
                            state.text_content = text
                            self._saved_clipboard_text = text
        
        except Exception as e:
            logger.debug(f"Failed to capture Linux clipboard state: {e}")
        
        return state
    
    async def restore_clipboard_state(self, state: ClipboardState) -> RestoreOperation:
        """Restore Linux clipboard state."""
        if not state.has_image and not state.text_content:
            return RestoreOperation(
                name="restore_clipboard",
                description="No clipboard state to restore",
                result=RestoreResult.SKIPPED,
            )
        
        errors = []
        
        try:
            # Restore image if present
            if state.has_image and state.image_data:
                if self._display_server == 'wayland' and self._has_wl_clipboard():
                    proc = await asyncio.create_subprocess_exec(
                        'wl-copy', '--type', f'image/{state.image_format or "png"}',
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.PIPE
                    )
                    _, stderr = await proc.communicate(state.image_data)
                    if proc.returncode != 0:
                        errors.append(f"wl-copy failed: {stderr.decode(errors='replace')}")
                elif self._display_server == 'x11' and self._has_xclip():
                    proc = await asyncio.create_subprocess_exec(
                        'xclip', '-selection', 'clipboard', '-t', f'image/{state.image_format or "png"}',
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.PIPE
                    )
                    _, stderr = await proc.communicate(state.image_data)
                    if proc.returncode != 0:
                        errors.append(f"xclip failed: {stderr.decode(errors='replace')}")
                else:
                    errors.append("No clipboard tool available for images")
            
            # Restore text if present
            if state.text_content:
                if self._display_server == 'wayland' and self._has_wl_clipboard():
                    proc = await asyncio.create_subprocess_exec(
                        'wl-copy', '--type', 'text/plain',
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.PIPE
                    )
                    _, stderr = await proc.communicate(state.text_content.encode('utf-8'))
                    if proc.returncode != 0:
                        errors.append(f"wl-copy text failed: {stderr.decode(errors='replace')}")
                elif self._display_server == 'x11' and self._has_xclip():
                    proc = await asyncio.create_subprocess_exec(
                        'xclip', '-selection', 'clipboard',
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.PIPE
                    )
                    _, stderr = await proc.communicate(state.text_content.encode('utf-8'))
                    if proc.returncode != 0:
                        errors.append(f"xclip text failed: {stderr.decode(errors='replace')}")
                elif self._display_server == 'x11' and self._has_xsel():
                    proc = await asyncio.create_subprocess_exec(
                        'xsel', '-b', '-i',
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.PIPE
                    )
                    _, stderr = await proc.communicate(state.text_content.encode('utf-8'))
                    if proc.returncode != 0:
                        errors.append(f"xsel text failed: {stderr.decode(errors='replace')}")
                else:
                    errors.append("No clipboard tool available for text")
        
        except Exception as e:
            errors.append(f"Exception during clipboard restore: {e}")
        
        return RestoreOperation(
            name="restore_clipboard",
            description=f"Restore Linux ({self._display_server}) clipboard contents",
            result=RestoreResult.SUCCESS if not errors else RestoreResult.FAILED,
            error="; ".join(errors) if errors else None,
        )
    
    async def capture_window_state(self) -> WindowState:
        """Capture current Linux window state."""
        state = WindowState()
        
        try:
            if self._display_server == 'x11' and self._has_wmctrl():
                # Get active window via xprop (the previous stray
                # `wmctrl -a -i` call here spawned an unawaited subprocess that
                # could activate a window as a side effect).
                proc = await asyncio.create_subprocess_exec(
                    'xprop', '-root', '_NET_ACTIVE_WINDOW',
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL
                )
                stdout, _ = await proc.communicate()
                if proc.returncode == 0:
                    output = stdout.decode(errors='replace').strip()
                    # Format: _NET_ACTIVE_WINDOW(WINDOW): window id # 0x123456
                    if '0x' in output:
                        win_id = output.split('0x')[-1].strip()
                        state.active_window_id = '0x' + win_id
                        
                        # Get window title
                        proc = await asyncio.create_subprocess_exec(
                            'xprop', '-id', state.active_window_id, '_NET_WM_NAME',
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.DEVNULL
                        )
                        stdout, _ = await proc.communicate()
                        if proc.returncode == 0:
                            # Parse: _NET_WM_NAME(UTF8_STRING) = "Title"
                            title_out = stdout.decode(errors='replace').strip()
                            if '=' in title_out:
                                title = title_out.split('=', 1)[1].strip().strip('"')
                                state.active_window_title = title
                        
                        # Get window PID
                        proc = await asyncio.create_subprocess_exec(
                            'xprop', '-id', state.active_window_id, '_NET_WM_PID',
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.DEVNULL
                        )
                        stdout, _ = await proc.communicate()
                        if proc.returncode == 0:
                            pid_out = stdout.decode(errors='replace').strip()
                            if '=' in pid_out:
                                pid = pid_out.split('=')[1].strip()
                                if pid.isdigit():
                                    state.active_window_pid = int(pid)
                
                # Get all window positions using wmctrl
                proc = await asyncio.create_subprocess_exec(
                    'wmctrl', '-l', '-G',
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL
                )
                stdout, _ = await proc.communicate()
                if proc.returncode == 0:
                    for line in stdout.decode(errors='replace').strip().split('\n'):
                        parts = line.split()
                        if len(parts) >= 7:
                            win_id = parts[0]
                            # Desktop, X, Y, Width, Height, Host, Title...
                            try:
                                x, y, w, h = int(parts[2]), int(parts[3]), int(parts[4]), int(parts[5])
                                state.window_positions[win_id] = {
                                    'x': x,
                                    'y': y,
                                    'width': w,
                                    'height': h,
                                    'title': ' '.join(parts[6:]),
                                }
                            except (ValueError, IndexError):
                                pass
        
        except Exception as e:
            logger.debug(f"Failed to capture Linux window state: {e}")
        
        return state
    
    async def restore_window_state(self, state: WindowState) -> RestoreOperation:
        """Restore Linux window state."""
        if not state.active_window_id and not state.window_positions:
            return RestoreOperation(
                name="restore_window_state",
                description="No window state to restore",
                result=RestoreResult.SKIPPED,
            )
        
        errors = []
        restored = 0
        
        try:
            if self._display_server != 'x11' or not (self._has_wmctrl() and self._has_xdotool()):
                return RestoreOperation(
                    name="restore_window_state",
                    description="Window restoration only supported on X11 with wmctrl/xdotool",
                    result=RestoreResult.NOT_SUPPORTED,
                    error=f"Display server: {self._display_server}, wmctrl: {self._has_wmctrl()}, xdotool: {self._has_xdotool()}",
                )
            
            # Restore active window focus
            if state.active_window_id:
                proc = await asyncio.create_subprocess_exec(
                    'wmctrl', '-i', '-a', state.active_window_id,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE
                )
                _, stderr = await proc.communicate()
                if proc.returncode == 0:
                    restored += 1
                else:
                    errors.append(f"Failed to activate window: {stderr.decode(errors='replace')}")
            
            # Restore window positions
            for win_id, pos in state.window_positions.items():
                try:
                    x = pos.get('x', 0)
                    y = pos.get('y', 0)
                    w = pos.get('width', -1)
                    h = pos.get('height', -1)
                    
                    proc = await asyncio.create_subprocess_exec(
                        'wmctrl', '-i', '-r', win_id, '-e', f'0,{x},{y},{w},{h}',
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.PIPE
                    )
                    _, stderr = await proc.communicate()
                    if proc.returncode == 0:
                        restored += 1
                    else:
                        errors.append(f"Failed to position window {win_id}: {stderr.decode(errors='replace')}")
                except Exception as e:
                    errors.append(f"Window {win_id}: {e}")
        
        except Exception as e:
            errors.append(f"Exception during window restore: {e}")
        
        return RestoreOperation(
            name="restore_window_state",
            description=f"Restore Linux window focus and {len(state.window_positions)} positions",
            result=RestoreResult.SUCCESS if not errors else (RestoreResult.PARTIAL if restored > 0 else RestoreResult.FAILED),
            error="; ".join(errors) if errors else None,
            details={'restored': restored, 'total': len(state.window_positions) + (1 if state.active_window_id else 0)}
        )
    
    async def capture_application_state(self) -> ApplicationState:
        """Capture Linux application state."""
        state = ApplicationState()
        
        try:
            if self._display_server == 'x11' and self._has_wmctrl():
                # Get active window info
                proc = await asyncio.create_subprocess_exec(
                    'xprop', '-root', '_NET_ACTIVE_WINDOW',
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL
                )
                stdout, _ = await proc.communicate()
                if proc.returncode == 0:
                    output = stdout.decode(errors='replace').strip()
                    if '0x' in output:
                        win_id = '0x' + output.split('0x')[-1].strip()
                        
                        # Get PID
                        proc = await asyncio.create_subprocess_exec(
                            'xprop', '-id', win_id, '_NET_WM_PID',
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.DEVNULL
                        )
                        stdout, _ = await proc.communicate()
                        if proc.returncode == 0:
                            pid_out = stdout.decode(errors='replace').strip()
                            if '=' in pid_out:
                                pid = pid_out.split('=')[1].strip()
                                if pid.isdigit():
                                    state.focused_app_pid = int(pid)
                        
                        # Get window class (application name)
                        proc = await asyncio.create_subprocess_exec(
                            'xprop', '-id', win_id, 'WM_CLASS',
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.DEVNULL
                        )
                        stdout, _ = await proc.communicate()
                        if proc.returncode == 0:
                            class_out = stdout.decode(errors='replace').strip()
                            # WM_CLASS(STRING) = "instance", "class"
                            if '=' in class_out:
                                parts = class_out.split('=', 1)[1].strip().split(',')
                                if len(parts) >= 2:
                                    state.focused_app_name = parts[1].strip().strip('"')
        
        except Exception as e:
            logger.debug(f"Failed to capture Linux application state: {e}")
        
        return state
    
    async def restore_application_state(self, state: ApplicationState) -> RestoreOperation:
        """Restore Linux application state."""
        if not state.focused_app_pid:
            return RestoreOperation(
                name="restore_application_state",
                description="No application state to restore",
                result=RestoreResult.SKIPPED,
            )
        
        if self._display_server != 'x11' or not self._has_wmctrl():
            return RestoreOperation(
                name="restore_application_state",
                description="Application restoration only supported on X11 with wmctrl",
                result=RestoreResult.NOT_SUPPORTED,
            )
        
        try:
            # Find window with matching PID and activate it
            proc = await asyncio.create_subprocess_exec(
                'wmctrl', '-l', '-p',
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                for line in stdout.decode(errors='replace').strip().split('\n'):
                    parts = line.split()
                    if len(parts) >= 3:
                        win_id = parts[0]
                        pid = parts[2]
                        if pid == str(state.focused_app_pid):
                            proc = await asyncio.create_subprocess_exec(
                                'wmctrl', '-i', '-a', win_id,
                                stdout=asyncio.subprocess.DEVNULL,
                                stderr=asyncio.subprocess.PIPE
                            )
                            _, stderr = await proc.communicate()
                            return RestoreOperation(
                                name="restore_application_state",
                                description=f"Restore focus to {state.focused_app_name or 'application'}",
                                result=RestoreResult.SUCCESS if proc.returncode == 0 else RestoreResult.FAILED,
                                error=stderr.decode(errors='replace') if proc.returncode != 0 else None,
                            )
        
        except Exception as e:
            return RestoreOperation(
                name="restore_application_state",
                description="Restore application focus",
                result=RestoreResult.FAILED,
                error=str(e),
            )
        
        return RestoreOperation(
            name="restore_application_state",
            description="Application window not found",
            result=RestoreResult.SKIPPED,
        )


def create_linux_state_handler(clipboard: ClipboardManager) -> LinuxStateHandler:
    """Create Linux state handler."""
    return LinuxStateHandler(clipboard)