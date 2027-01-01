"""
Clipboard management for Relentless Image Persistence Automation.
"""
from __future__ import annotations
import asyncio
import subprocess
import shutil
import base64
import hashlib
import tempfile
from pathlib import Path
from typing import Optional, List, Dict, Any
from dataclasses import dataclass

from ..core.types import Platform, ImageInfo
from ..utils.platform import get_current_platform
from ..utils.logging import get_logger


logger = get_logger(__name__)


def _decode(raw: bytes) -> str:
    """Decode subprocess output tolerantly (clipboard text may be non-UTF-8)."""
    return raw.decode(errors='replace')


@dataclass
class ClipboardCapabilities:
    """Capabilities of the clipboard system."""
    supports_images: bool = False
    supports_history: bool = False
    max_size_mb: int = 0
    formats: List[str] = None
    
    def __post_init__(self):
        if self.formats is None:
            self.formats = []


class ClipboardManager:
    """Cross-platform clipboard management."""
    
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self._platform = get_current_platform()
        self._capabilities: Optional[ClipboardCapabilities] = None
        self._last_content: Optional[bytes] = None
        self._monitor_task: Optional[asyncio.Task] = None
        self._callbacks: List[callable] = []
    
    async def initialize(self) -> bool:
        """Initialize clipboard manager and detect capabilities."""
        self._capabilities = await self._detect_capabilities()
        logger.info(f"Clipboard capabilities: {self._capabilities}")
        
        if self.config.get('monitor', True):
            await self.start_monitoring()
        
        return self._capabilities.supports_images
    
    async def _detect_capabilities(self) -> ClipboardCapabilities:
        """Detect clipboard capabilities for current platform."""
        caps = ClipboardCapabilities()
        
        if self._platform == Platform.LINUX:
            caps = await self._detect_linux_capabilities()
        elif self._platform == Platform.MACOS:
            caps = await self._detect_macos_capabilities()
        elif self._platform == Platform.WINDOWS:
            caps = await self._detect_windows_capabilities()
        
        return caps
    
    async def _detect_linux_capabilities(self) -> ClipboardCapabilities:
        """Detect Linux clipboard capabilities."""
        caps = ClipboardCapabilities()
        
        # Check for xclip
        if shutil.which('xclip'):
            caps.supports_images = True
            caps.formats.extend(['image/png', 'image/jpeg', 'image/bmp'])
            caps.max_size_mb = 100  # X11 typical limit
        
        # Check for wl-copy (Wayland)
        if shutil.which('wl-copy'):
            caps.supports_images = True
            caps.formats.extend(['image/png', 'image/jpeg'])
            caps.max_size_mb = max(caps.max_size_mb, 100)
        
        # Check for clipboard history (cliphist, clipman, etc.)
        history_tools = ['cliphist', 'clipman', 'copyq', 'gpaste-client']
        caps.supports_history = any(shutil.which(t) for t in history_tools)
        
        return caps
    
    async def _detect_macos_capabilities(self) -> ClipboardCapabilities:
        """Detect macOS clipboard capabilities."""
        caps = ClipboardCapabilities()
        
        # macOS always supports images via pbcopy/osascript
        caps.supports_images = True
        caps.formats = ['image/png', 'image/jpeg', 'image/tiff', 'image/gif', 'image/bmp']
        caps.max_size_mb = 100
        
        # Check for clipboard history tools
        history_tools = ['maccy', 'copyq', 'flycut', 'clipy']
        caps.supports_history = any(shutil.which(t) for t in history_tools)
        
        return caps
    
    async def _detect_windows_capabilities(self) -> ClipboardCapabilities:
        """Detect Windows clipboard capabilities."""
        caps = ClipboardCapabilities()
        
        # Windows supports images via PowerShell/.NET
        caps.supports_images = True
        caps.formats = ['image/png', 'image/jpeg', 'image/bmp', 'image/gif']
        caps.max_size_mb = 100
        
        # Windows 10+ has clipboard history
        try:
            import sys
            if sys.getwindowsversion().build >= 17763:  # Windows 10 1809+
                caps.supports_history = True
        except:
            pass
        
        return caps
    
    @property
    def capabilities(self) -> Optional[ClipboardCapabilities]:
        """Get detected clipboard capabilities."""
        return self._capabilities
    
    @property
    def platform(self) -> Platform:
        """Get current platform."""
        return self._platform
    
    async def set_image(self, image: ImageInfo) -> bool:
        """Set image to clipboard."""
        try:
            image_data = image.data_url
            if not image_data:
                logger.error("No image data available")
                return False
            
            # Extract base64 data
            if image_data.startswith('data:'):
                _, b64_data = image_data.split(',', 1)
                image_bytes = base64.b64decode(b64_data)
            else:
                image_bytes = base64.b64decode(image_data)
            
            success = await self._set_image_platform(image_bytes, image.mime_type)
            
            if success:
                self._last_content = image_bytes
                logger.debug(f"Image set to clipboard ({len(image_bytes)} bytes)")
            
            return success
        except Exception as e:
            logger.error(f"Failed to set clipboard image: {e}")
            return False
    
    async def _set_image_platform(self, image_bytes: bytes, mime_type: str) -> bool:
        """Platform-specific image clipboard setting."""
        if self._platform == Platform.LINUX:
            return await self._set_image_linux(image_bytes, mime_type)
        elif self._platform == Platform.MACOS:
            return await self._set_image_macos(image_bytes, mime_type)
        elif self._platform == Platform.WINDOWS:
            return await self._set_image_windows(image_bytes, mime_type)
        return False
    
    async def _set_image_linux(self, image_bytes: bytes, mime_type: str) -> bool:
        """Set image on Linux clipboard."""
        # Try xclip first
        if shutil.which('xclip'):
            try:
                proc = await asyncio.create_subprocess_exec(
                    'xclip', '-selection', 'clipboard', '-t', mime_type,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL
                )
                await proc.communicate(input=image_bytes)
                if proc.returncode == 0:
                    return True
            except Exception as e:
                logger.debug(f"xclip failed: {e}")
        
        # Try wl-copy (Wayland)
        if shutil.which('wl-copy'):
            try:
                proc = await asyncio.create_subprocess_exec(
                    'wl-copy', '--type', mime_type,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL
                )
                await proc.communicate(input=image_bytes)
                if proc.returncode == 0:
                    return True
            except Exception as e:
                logger.debug(f"wl-copy failed: {e}")
        
        return False
    
    async def _set_image_macos(self, image_bytes: bytes, mime_type: str) -> bool:
        """Set image on macOS clipboard."""
        import tempfile

        # AppleScript can only read PNG data as «class PNGf» - convert any
        # other format to PNG first (PIL is a hard dependency of this app).
        if mime_type != 'image/png':
            try:
                from PIL import Image
                import io
                img = Image.open(io.BytesIO(image_bytes))
                buf = io.BytesIO()
                img.save(buf, format='PNG')
                image_bytes = buf.getvalue()
            except Exception as e:
                logger.debug(f"PNG conversion failed for macOS clipboard: {e}")
                return False

        # Write to temp file and use osascript
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as f:
            f.write(image_bytes)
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
                stderr=asyncio.subprocess.DEVNULL
            )
            await proc.communicate()
            return proc.returncode == 0
        finally:
            try:
                Path(temp_path).unlink()
            except:
                pass
    
    async def _set_image_windows(self, image_bytes: bytes, mime_type: str) -> bool:
        """Set image on Windows clipboard."""
        # Use PowerShell with .NET
        import base64
        import tempfile
        b64 = base64.b64encode(image_bytes).decode()
        
        # Use single $ for PowerShell variables (no special meaning in f-strings)
        # Use [System.IO.MemoryStream]::new() to properly handle byte array
        ps_script = f'''
        Add-Type -AssemblyName System.Windows.Forms
        Add-Type -AssemblyName System.Drawing
        $bytes = [Convert]::FromBase64String("{b64}")
        $stream = [System.IO.MemoryStream]::new($bytes)
        $image = [System.Drawing.Image]::FromStream($stream)
        [System.Windows.Forms.Clipboard]::SetImage($image)
        '''
        
        try:
            # For large base64 strings, write to temp file to avoid command line length limit
            if len(ps_script) > 8000:  # Conservative limit for command line
                with tempfile.NamedTemporaryFile(mode='w', suffix='.ps1', delete=False) as f:
                    f.write(ps_script)
                    temp_path = f.name
                try:
                    proc = await asyncio.create_subprocess_exec(
                        'powershell', '-NoProfile', '-File', temp_path,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL
                    )
                    await proc.communicate()
                    return proc.returncode == 0
                finally:
                    import os
                    try:
                        os.unlink(temp_path)
                    except:
                        pass
            else:
                proc = await asyncio.create_subprocess_exec(
                    'powershell', '-NoProfile', '-Command', ps_script,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL
                )
                await proc.communicate()
                return proc.returncode == 0
        except Exception as e:
            logger.debug(f"Windows clipboard failed: {e}")
            return False
    
    async def get_image(self) -> Optional[bytes]:
        """Get image from clipboard."""
        if self._platform == Platform.LINUX:
            return await self._get_image_linux()
        elif self._platform == Platform.MACOS:
            return await self._get_image_macos()
        elif self._platform == Platform.WINDOWS:
            return await self._get_image_windows()
        return None
    
    async def _get_image_linux(self) -> Optional[bytes]:
        """Get image from Linux clipboard."""
        if shutil.which('xclip'):
            try:
                proc = await asyncio.create_subprocess_exec(
                    'xclip', '-selection', 'clipboard', '-t', 'TARGETS', '-o',
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL
                )
                stdout, _ = await proc.communicate()
                if proc.returncode == 0:
                    targets = _decode(stdout).strip().split('\n')
                    # Prefer PNG
                    for target in ['image/png', 'image/jpeg', 'image/bmp']:
                        if target in targets:
                            proc = await asyncio.create_subprocess_exec(
                                'xclip', '-selection', 'clipboard', '-t', target, '-o',
                                stdout=asyncio.subprocess.PIPE,
                                stderr=asyncio.subprocess.DEVNULL
                            )
                            stdout, _ = await proc.communicate()
                            if proc.returncode == 0 and stdout:
                                return stdout
            except Exception as e:
                logger.debug(f"xclip get failed: {e}")
        
        if shutil.which('wl-paste'):
            try:
                proc = await asyncio.create_subprocess_exec(
                    'wl-paste', '--type', 'image/png',
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL
                )
                stdout, _ = await proc.communicate()
                if proc.returncode == 0 and stdout:
                    return stdout
            except Exception as e:
                logger.debug(f"wl-paste failed: {e}")
        
        return None
    
    async def _get_image_macos(self) -> Optional[bytes]:
        """Get image from macOS clipboard."""
        import tempfile

        # Returning raw clipboard data through osascript's stdout mangles
        # binary bytes (stdout is text). Have AppleScript write the PNG to a
        # temp file and read the bytes from there instead.
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as f:
                temp_path = f.name

            script = f'''
            try
                set pngData to the clipboard as «class PNGf»
                set outFile to POSIX file "{temp_path}"
                set refNum to open for access outFile with write permission
                try
                    set eof of refNum to 0
                    write pngData to refNum
                on error errMsg
                    close access refNum
                    error errMsg
                end try
                close access refNum
                return "OK"
            on error
                return "NOIMAGE"
            end try
            '''
            proc = await asyncio.create_subprocess_exec(
                'osascript', '-e', script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
            stdout, _ = await proc.communicate()
            if proc.returncode == 0 and _decode(stdout).strip() == 'OK':
                data = Path(temp_path).read_bytes()
                return data if data else None
        except Exception as e:
            logger.debug(f"macOS clipboard get failed: {e}")
        finally:
            if temp_path:
                try:
                    Path(temp_path).unlink(missing_ok=True)
                except Exception:
                    pass
        return None
    
    async def _get_image_windows(self) -> Optional[bytes]:
        """Get image from Windows clipboard."""
        ps_script = '''
        Add-Type -AssemblyName System.Windows.Forms
        Add-Type -AssemblyName System.Drawing
        if ([System.Windows.Forms.Clipboard]::ContainsImage()) {
            $img = [System.Windows.Forms.Clipboard]::GetImage()
            $stream = New-Object System.IO.MemoryStream
            $img.Save($stream, [System.Drawing.Imaging.ImageFormat]::Png)
            [Convert]::ToBase64String($stream.ToArray())
        }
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
                if output:
                    import base64
                    return base64.b64decode(output)
        except Exception as e:
            logger.debug(f"Windows clipboard get failed: {e}")
        return None
    
    async def verify_clipboard(self, expected_checksum: str) -> bool:
        """Verify clipboard contains expected image."""
        if not self.config.get('verify_clipboard', True):
            return True
        
        current = await self.get_image()
        if not current:
            return False
        
        import hashlib
        actual = hashlib.sha256(current).hexdigest()
        return actual == expected_checksum
    
    async def clear(self) -> bool:
        """Clear clipboard."""
        if self._platform == Platform.LINUX:
            if shutil.which('xclip'):
                await asyncio.create_subprocess_exec(
                    'xclip', '-selection', 'clipboard', '/dev/null',
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL
                )
                return True
        elif self._platform == Platform.MACOS:
            await asyncio.create_subprocess_exec(
                'osascript', '-e', 'set the clipboard to ""',
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
            return True
        elif self._platform == Platform.WINDOWS:
            ps_script = 'Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.Clipboard]::Clear()'
            await asyncio.create_subprocess_exec(
                'powershell', '-NoProfile', '-Command', ps_script,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
            return True
        return False
    
    async def start_monitoring(self) -> None:
        """Start clipboard monitoring."""
        if self._monitor_task and not self._monitor_task.done():
            return
        
        self._monitor_task = asyncio.create_task(self._monitor_loop())
        logger.debug("Clipboard monitoring started")
    
    async def stop_monitoring(self) -> None:
        """Stop clipboard monitoring."""
        if self._monitor_task:
            self._monitor_task.cancel()
            try:
                await self._monitor_task
            except asyncio.CancelledError:
                pass
            self._monitor_task = None
        logger.debug("Clipboard monitoring stopped")
    
    async def _monitor_loop(self) -> None:
        """Monitor clipboard for changes."""
        last_checksum = None
        interval = self.config.get('check_interval', 1.0)
        
        while True:
            try:
                await asyncio.sleep(interval)
                current = await self.get_image()
                if current:
                    import hashlib
                    checksum = hashlib.sha256(current).hexdigest()
                    if checksum != last_checksum:
                        last_checksum = checksum
                        for callback in self._callbacks:
                            try:
                                await callback(current, checksum)
                            except Exception as e:
                                logger.debug(f"Clipboard callback error: {e}")
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"Clipboard monitor error: {e}")
    
    def add_callback(self, callback: callable) -> None:
        """Add clipboard change callback."""
        self._callbacks.append(callback)
    
    def remove_callback(self, callback: callable) -> None:
        """Remove clipboard change callback."""
        if callback in self._callbacks:
            self._callbacks.remove(callback)
    
    async def cleanup(self) -> None:
        """Cleanup clipboard manager."""
        await self.stop_monitoring()
        if self.config.get('clear_on_stop', False):
            await self.clear()