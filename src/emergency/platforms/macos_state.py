"""
macOS-specific state capture and restoration for emergency revert.
"""
from __future__ import annotations
import asyncio
import base64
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


class MacOSStateHandler(PlatformStateHandler):
    """macOS implementation of platform state handler."""
    
    def __init__(self, clipboard: ClipboardManager):
        self._clipboard = clipboard
        self._saved_clipboard_text: Optional[str] = None
        self._saved_window_list: List[Dict[str, Any]] = []
    
    async def capture_clipboard_state(self) -> ClipboardState:
        """Capture current macOS clipboard state."""
        state = ClipboardState(platform=Platform.MACOS)
        
        try:
            # Try to get image from clipboard
            image_data = await self._clipboard.get_image()
            if image_data:
                state.has_image = True
                state.image_data = image_data
                state.image_format = 'png'
            
            # Get text from clipboard using pbpaste
            proc = await asyncio.create_subprocess_exec(
                'pbpaste',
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
            logger.debug(f"Failed to capture macOS clipboard state: {e}")
        
        return state
    
    async def restore_clipboard_state(self, state: ClipboardState) -> RestoreOperation:
        """Restore macOS clipboard state."""
        if not state.has_image and not state.text_content:
            return RestoreOperation(
                name="restore_clipboard",
                description="No clipboard state to restore",
                result=RestoreResult.SKIPPED,
            )
        
        errors = []

        try:
            # Restore text FIRST: pbcopy replaces the whole clipboard, so
            # restoring text after the image would wipe the image.
            if state.text_content:
                proc = await asyncio.create_subprocess_exec(
                    'pbcopy',
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE
                )
                _, stderr = await proc.communicate(state.text_content.encode('utf-8'))
                if proc.returncode != 0:
                    errors.append(f"Failed to restore clipboard text: {stderr.decode(errors='replace')}")

            # Restore image if present
            if state.has_image and state.image_data:
                with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as f:
                    f.write(state.image_data)
                    temp_path = f.name

                try:
                    script = f'''
                    set theFile to POSIX file "{temp_path}"
                    set theImage to read theFile as «class PNGf»
                    set the clipboard to theImage
                    '''
                    proc = await asyncio.create_subprocess_exec(
                        'osascript', '-e', script,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.PIPE
                    )
                    _, stderr = await proc.communicate()
                    if proc.returncode != 0:
                        errors.append(f"Failed to restore clipboard image: {stderr.decode(errors='replace')}")
                finally:
                    try:
                        Path(temp_path).unlink()
                    except:
                        pass

        except Exception as e:
            errors.append(f"Exception during clipboard restore: {e}")
        
        return RestoreOperation(
            name="restore_clipboard",
            description="Restore macOS clipboard contents",
            result=RestoreResult.SUCCESS if not errors else RestoreResult.FAILED,
            error="; ".join(errors) if errors else None,
        )
    
    async def capture_window_state(self) -> WindowState:
        """Capture current macOS window state."""
        state = WindowState()
        
        try:
            # Get active window using osascript
            script = '''
            tell application "System Events"
                set frontApp to first application process whose frontmost is true
                set frontWindow to first window of frontApp
                set windowTitle to name of frontWindow
                set windowId to id of frontWindow
                set windowPid to unix id of frontApp
                return windowTitle & "|" & windowId & "|" & windowPid
            end tell
            '''
            proc = await asyncio.create_subprocess_exec(
                'osascript', '-e', script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                parts = stdout.decode().strip().split('|')
                if len(parts) >= 3:
                    state.active_window_title = parts[0]
                    state.active_window_id = parts[1]
                    state.active_window_pid = int(parts[2]) if parts[2].isdigit() else None
            
            # Get all window positions (limited on macOS without accessibility)
            script = '''
            tell application "System Events"
                set windowList to {}
                repeat with proc in (application processes whose background only is false)
                    try
                        repeat with w in windows of proc
                            set windowInfo to name of w & "|" & id of w & "|" & unix id of proc
                            set end of windowList to windowInfo
                        end repeat
                    end try
                end repeat
                return windowList
            end tell
            '''
            proc = await asyncio.create_subprocess_exec(
                'osascript', '-e', script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                lines = stdout.decode().strip().split(', ')
                for line in lines:
                    parts = line.split('|')
                    if len(parts) >= 3:
                        win_id = parts[1]
                        state.window_positions[win_id] = {
                            'title': parts[0],
                            'pid': int(parts[2]) if parts[2].isdigit() else None,
                        }
        
        except Exception as e:
            logger.debug(f"Failed to capture macOS window state: {e}")
        
        return state
    
    async def restore_window_state(self, state: WindowState) -> RestoreOperation:
        """Restore macOS window state."""
        if not state.active_window_id and not state.window_positions:
            return RestoreOperation(
                name="restore_window_state",
                description="No window state to restore",
                result=RestoreResult.SKIPPED,
            )
        
        errors = []
        restored = 0
        
        try:
            # On macOS, we can try to activate the application
            if state.active_window_pid:
                script = f'''
                tell application "System Events"
                    set targetProc to first application process whose unix id is {state.active_window_pid}
                    set frontmost of targetProc to true
                end tell
                '''
                proc = await asyncio.create_subprocess_exec(
                    'osascript', '-e', script,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE
                )
                _, stderr = await proc.communicate()
                if proc.returncode == 0:
                    restored += 1
                else:
                    errors.append(f"Failed to activate application: {stderr.decode()}")
            
            # Window positioning requires accessibility permissions
            # We can't reliably restore positions without them
        
        except Exception as e:
            errors.append(f"Exception during window restore: {e}")
        
        return RestoreOperation(
            name="restore_window_state",
            description="Restore macOS window focus",
            result=RestoreResult.SUCCESS if not errors else (RestoreResult.PARTIAL if restored > 0 else RestoreResult.FAILED),
            error="; ".join(errors) if errors else None,
            details={'restored': restored}
        )
    
    async def capture_application_state(self) -> ApplicationState:
        """Capture macOS application state."""
        state = ApplicationState()
        
        try:
            script = '''
            tell application "System Events"
                set frontApp to first application process whose frontmost is true
                return name of frontApp & "|" & unix id of frontApp
            end tell
            '''
            proc = await asyncio.create_subprocess_exec(
                'osascript', '-e', script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0:
                parts = stdout.decode().strip().split('|')
                if len(parts) >= 2:
                    state.focused_app_name = parts[0]
                    state.focused_app_pid = int(parts[1]) if parts[1].isdigit() else None
        
        except Exception as e:
            logger.debug(f"Failed to capture macOS application state: {e}")
        
        return state
    
    async def restore_application_state(self, state: ApplicationState) -> RestoreOperation:
        """Restore macOS application state."""
        if not state.focused_app_pid:
            return RestoreOperation(
                name="restore_application_state",
                description="No application state to restore",
                result=RestoreResult.SKIPPED,
            )
        
        try:
            script = f'''
            tell application "System Events"
                set targetProc to first application process whose unix id is {state.focused_app_pid}
                set frontmost of targetProc to true
            end tell
            '''
            proc = await asyncio.create_subprocess_exec(
                'osascript', '-e', script,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE
            )
            _, stderr = await proc.communicate()
            
            return RestoreOperation(
                name="restore_application_state",
                description=f"Restore focus to {state.focused_app_name or 'application'}",
                result=RestoreResult.SUCCESS if proc.returncode == 0 else RestoreResult.FAILED,
                error=stderr.decode() if proc.returncode != 0 else None,
            )
        except Exception as e:
            return RestoreOperation(
                name="restore_application_state",
                description="Restore application focus",
                result=RestoreResult.FAILED,
                error=str(e),
            )


def create_macos_state_handler(clipboard: ClipboardManager) -> MacOSStateHandler:
    """Create macOS state handler."""
    return MacOSStateHandler(clipboard)