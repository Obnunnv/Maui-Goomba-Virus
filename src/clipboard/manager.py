"""
Clipboard management for Relentless Image Persistence Automation.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import platform
import shutil
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.types import ImageInfo, Platform
from ..utils.logging import get_logger
from ..utils.subprocess import CommandTimeoutError, run_cmd

logger = get_logger(__name__)

# How many times to retry a clipboard write when another application is
# holding the clipboard (contention is common on desktops).
CONTENTION_RETRIES = 3
CONTENTION_RETRY_DELAY = 0.15

# Clipboard tools must answer quickly; a hanging backend (e.g. wl-copy
# without a compositor) is treated as unavailable, not retried.
CLIPBOARD_TIMEOUT = 10.0


class ClipboardTimeoutError(RuntimeError):
    """The clipboard backend hung and was killed; retrying will not help."""


# platform.system() values mapped to the Platform enum. Note the Windows
# enum value is "win32" while platform.system() reports "Windows" - a direct
# Platform(system) lookup silently failed on Windows.
_SYSTEM_TO_PLATFORM = {
    'linux': Platform.LINUX,
    'darwin': Platform.MACOS,
    'windows': Platform.WINDOWS,
    'win32': Platform.WINDOWS,
}


@dataclass
class ClipboardCapabilities:
    """Capabilities of the clipboard system."""
    supports_images: bool = False
    supports_history: bool = False
    max_size_mb: int = 0
    formats: list[str] = field(default_factory=list)


class ClipboardManager:
    """Cross-platform clipboard management."""

    def __init__(self, config: dict[str, Any]):
        self.config = config
        system = platform.system().lower()
        self._platform = _SYSTEM_TO_PLATFORM.get(system, Platform.UNKNOWN)
        self._capabilities: ClipboardCapabilities | None = None
        self._last_content: bytes | None = None
        self._last_mime: str | None = None
        self._monitor_task: asyncio.Task | None = None
        self._callbacks: list[Callable[[bytes, str], Awaitable[None]]] = []

    async def initialize(self) -> bool:
        """Initialize clipboard manager and detect capabilities."""
        self._capabilities = await self._detect_capabilities()
        logger.debug(f"Clipboard capabilities: images={self._capabilities.supports_images}, "
                     f"history={self._capabilities.supports_history}")

        if self.config.get('monitor', True) and self._capabilities.supports_images:
            await self.start_monitoring()

        return self._capabilities.supports_images

    async def _detect_capabilities(self) -> ClipboardCapabilities:
        """Detect clipboard capabilities for current platform."""
        if self._platform == Platform.LINUX:
            return await self._detect_linux_capabilities()
        if self._platform == Platform.MACOS:
            return await self._detect_macos_capabilities()
        if self._platform == Platform.WINDOWS:
            return await self._detect_windows_capabilities()
        return ClipboardCapabilities()

    async def _detect_linux_capabilities(self) -> ClipboardCapabilities:
        """Detect Linux clipboard capabilities."""
        caps = ClipboardCapabilities()

        if shutil.which('xclip'):
            caps.supports_images = True
            caps.formats.extend(['image/png', 'image/jpeg', 'image/bmp'])
            caps.max_size_mb = max(caps.max_size_mb, 100)  # X11 typical limit

        if shutil.which('wl-copy'):
            caps.supports_images = True
            for fmt in ('image/png', 'image/jpeg'):
                if fmt not in caps.formats:
                    caps.formats.append(fmt)
            caps.max_size_mb = max(caps.max_size_mb, 100)

        # Clipboard history tools
        history_tools = ['cliphist', 'clipman', 'copyq', 'gpaste-client']
        caps.supports_history = any(shutil.which(t) for t in history_tools)

        return caps

    async def _detect_macos_capabilities(self) -> ClipboardCapabilities:
        """Detect macOS clipboard capabilities."""
        caps = ClipboardCapabilities()

        # macOS supports images via osascript (PNG/TIFF pasteboard types)
        caps.supports_images = shutil.which('osascript') is not None
        caps.formats = ['image/png', 'image/jpeg', 'image/tiff', 'image/gif', 'image/bmp']
        caps.max_size_mb = 100

        history_tools = ['maccy', 'copyq', 'flycut', 'clipy']
        caps.supports_history = any(shutil.which(t) for t in history_tools)

        return caps

    async def _detect_windows_capabilities(self) -> ClipboardCapabilities:
        """Detect Windows clipboard capabilities."""
        caps = ClipboardCapabilities()

        # Windows supports images via PowerShell/.NET
        caps.supports_images = shutil.which('powershell') is not None or shutil.which('pwsh') is not None
        caps.formats = ['image/png', 'image/jpeg', 'image/bmp', 'image/gif']
        caps.max_size_mb = 100

        # Windows 10+ has clipboard history
        try:
            import sys
            if sys.platform == 'win32' and sys.getwindowsversion().build >= 17763:
                caps.supports_history = True
        except (AttributeError, OSError):
            pass

        return caps

    @property
    def capabilities(self) -> ClipboardCapabilities | None:
        """Get detected clipboard capabilities."""
        return self._capabilities

    @property
    def platform(self) -> Platform:
        """Get current platform."""
        return self._platform

    @property
    def last_content(self) -> bytes | None:
        """Bytes most recently written to the clipboard."""
        return self._last_content

    async def _run_clipboard_cmd(self, args, input_data=None, capture_stdout=True):
        """Run a clipboard command with the short clipboard timeout.

        Translates backend hangs into ClipboardTimeoutError so callers can
        distinguish "busy clipboard, retry" from "broken backend, give up".
        """
        try:
            return await run_cmd(
                args,
                input_data=input_data,
                timeout=CLIPBOARD_TIMEOUT,
                capture_stdout=capture_stdout,
            )
        except CommandTimeoutError as e:
            raise ClipboardTimeoutError(str(e)) from e

    async def set_image(self, image: ImageInfo) -> bool:
        """Set image to clipboard."""
        try:
            image_data = image.data_url
            if not image_data:
                logger.error("No image data available")
                return False

            # Extract raw bytes from the data URL (or bare base64).
            if image_data.startswith('data:'):
                header, _, b64_data = image_data.partition(',')
                if not b64_data:
                    logger.error("Malformed data URL: no payload")
                    return False
                # Validate the declared mime type matches the image if possible.
                if 'base64' not in header:
                    logger.warning(f"Data URL missing base64 marker: {header[:40]}")
                image_bytes = base64.b64decode(b64_data)
            else:
                image_bytes = base64.b64decode(image_data)

            success = await self._set_image_with_retry(image_bytes, image.mime_type)

            if success:
                self._last_content = image_bytes
                self._last_mime = image.mime_type
                logger.debug(f"Image set to clipboard ({len(image_bytes)} bytes)")

            return success
        except (ValueError, binascii.Error) as e:
            logger.error(f"Failed to decode image data: {e}")
            return False
        except Exception as e:
            logger.error(f"Failed to set clipboard image: {e}")
            return False

    async def _set_image_with_retry(self, image_bytes: bytes, mime_type: str) -> bool:
        """Set the clipboard image, retrying on contention from other apps.

        A backend timeout is final: retrying a hung tool (wl-copy without a
        compositor, for example) would only multiply the hang.
        """
        last_error = ""
        for attempt in range(CONTENTION_RETRIES):
            if attempt > 0:
                await asyncio.sleep(CONTENTION_RETRY_DELAY * attempt)
            try:
                success = await self._set_image_platform(image_bytes, mime_type)
            except ClipboardTimeoutError as e:
                logger.error(f"Clipboard backend hung, giving up: {e}")
                return False
            except Exception as e:
                success = False
                last_error = str(e)
            if success:
                return True
            logger.debug(f"Clipboard write attempt {attempt + 1} failed"
                         + (f": {last_error}" if last_error else ""))
        logger.error(f"Clipboard write failed after {CONTENTION_RETRIES} attempts")
        return False

    async def _set_image_platform(self, image_bytes: bytes, mime_type: str) -> bool:
        """Platform-specific image clipboard setting."""
        if self._platform == Platform.LINUX:
            return await self._set_image_linux(image_bytes, mime_type)
        if self._platform == Platform.MACOS:
            return await self._set_image_macos(image_bytes, mime_type)
        if self._platform == Platform.WINDOWS:
            return await self._set_image_windows(image_bytes, mime_type)
        logger.error(f"No clipboard implementation for platform {self._platform}")
        return False

    async def _set_image_linux(self, image_bytes: bytes, mime_type: str) -> bool:
        """Set image on Linux clipboard (X11 then Wayland)."""
        # Try xclip first (X11)
        if shutil.which('xclip'):
            returncode, _, _ = await self._run_clipboard_cmd(
                ['xclip', '-selection', 'clipboard', '-t', mime_type, '-i', '-'],
                input_data=image_bytes,
            )
            if returncode == 0:
                return True
            logger.debug("xclip clipboard set failed")

        # Try wl-copy (Wayland)
        if shutil.which('wl-copy'):
            returncode, _, _ = await self._run_clipboard_cmd(
                ['wl-copy', '--type', mime_type],
                input_data=image_bytes,
            )
            if returncode == 0:
                return True
            logger.debug("wl-copy clipboard set failed")

        return False

    async def _set_image_macos(self, image_bytes: bytes, mime_type: str) -> bool:
        """Set image on macOS clipboard.

        Supports multiple pasteboard types based on MIME type:
        - PNG: «class PNGf»
        - JPEG: «class JPEG»
        - TIFF: «class TIFF»
        - BMP: «class BMPf»

        Non-PNG images are converted with Pillow when available.
        The temp path is escaped before interpolation into the AppleScript source.
        """
        # Map MIME types to pasteboard types and file extensions
        pasteboard_map = {
            'image/png': ('PNGf', 'png'),
            'image/jpeg': ('JPEG', 'jpg'),
            'image/tiff': ('TIFF', 'tiff'),
            'image/bmp': ('BMPf', 'bmp'),
        }

        pasteboard_type, suffix = pasteboard_map.get(mime_type, ('PNGf', 'png'))
        data_to_write = image_bytes

        # Convert if needed (e.g., JPEG -> JPEG for better quality, or non-supported -> PNG)
        if mime_type not in pasteboard_map:
            if mime_type == 'image/gif':
                # GIF -> PNG (animation lost, but better than nothing)
                converted = self._convert_to_png(image_bytes)
                if converted is not None:
                    data_to_write = converted
                    pasteboard_type, suffix = 'PNGf', 'png'
            elif (converted := self._convert_to_png(image_bytes)) is not None:
                data_to_write = converted
                pasteboard_type, suffix = 'PNGf', 'png'
            else:
                logger.warning(f"Cannot convert {mime_type} to supported format; clipboard set may fail")

        temp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=f'.{suffix}', delete=False) as f:
                f.write(data_to_write)
                temp_path = f.name

            escaped = temp_path.replace('\\', '\\\\').replace('"', '\\"')
            script = (
                'set theFile to POSIX file "' + escaped + '"\n'
                f'set theImage to read theFile as «class {pasteboard_type}»\n'
                'set the clipboard to theImage'
            )
            returncode, _, stderr = await self._run_clipboard_cmd(['osascript', '-e', script])
            if returncode != 0:
                logger.debug(f"osascript clipboard set failed: {stderr.decode(errors='replace')[:200]}")
            return returncode == 0
        finally:
            if temp_path:
                try:
                    Path(temp_path).unlink(missing_ok=True)
                except OSError:
                    pass

    @staticmethod
    def _convert_to_png(image_bytes: bytes) -> bytes | None:
        """Convert arbitrary image bytes to PNG using Pillow, if available."""
        try:
            import io

            from PIL import Image
            with Image.open(io.BytesIO(image_bytes)) as img:
                output = io.BytesIO()
                png_source = img.convert('RGBA') if img.mode not in ('RGB', 'RGBA') else img
                png_source.save(output, format='PNG')
                return output.getvalue()
        except Exception as e:
            logger.debug(f"PNG conversion failed: {e}")
            return None

    async def _set_image_windows(self, image_bytes: bytes, mime_type: str) -> bool:
        """Set image on Windows clipboard via PowerShell/.NET.

        The base64 payload is passed through a file to avoid command-line
        length limits and quoting issues for large images.
        """
        powershell = shutil.which('pwsh') or shutil.which('powershell')
        if not powershell:
            logger.error("No PowerShell available for Windows clipboard")
            return False

        b64 = base64.b64encode(image_bytes).decode('ascii')
        temp_b64: str | None = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', suffix='.b64', delete=False) as f:
                f.write(b64)
                temp_b64 = f.name

            # Read base64 from the temp file: avoids argv length limits and
            # any quoting/injection concerns with the payload.
            ps_script = (
                "$ErrorActionPreference = 'Stop'\n"
                "Add-Type -AssemblyName System.Windows.Forms\n"
                "Add-Type -AssemblyName System.Drawing\n"
                f"$b64 = (Get-Content -Raw '{temp_b64}').Trim()\n"
                "$bytes = [Convert]::FromBase64String($b64)\n"
                "$stream = New-Object System.IO.MemoryStream(,$bytes)\n"
                "$image = [System.Drawing.Image]::FromStream($stream)\n"
                "$apartment = [System.Threading.Thread]::CurrentThread\n"
                "try {\n"
                "    [System.Windows.Forms.Clipboard]::SetImage($image)\n"
                "} finally {\n"
                "    $image.Dispose()\n"
                "}\n"
            )
            returncode, _, stderr = await self._run_clipboard_cmd([powershell, '-NoProfile', '-Command', ps_script])
            if returncode != 0:
                logger.debug(f"Windows clipboard set failed: {stderr.decode(errors='replace')[:200]}")
            return returncode == 0
        except OSError as e:
            logger.debug(f"Windows clipboard failed: {e}")
            return False
        finally:
            if temp_b64:
                try:
                    Path(temp_b64).unlink(missing_ok=True)
                except OSError:
                    pass

    async def get_image(self) -> bytes | None:
        """Get image from clipboard."""
        if self._platform == Platform.LINUX:
            return await self._get_image_linux()
        if self._platform == Platform.MACOS:
            return await self._get_image_macos()
        if self._platform == Platform.WINDOWS:
            return await self._get_image_windows()
        return None

    async def _get_image_linux(self) -> bytes | None:
        """Get image from Linux clipboard."""
        if shutil.which('xclip'):
            returncode, stdout, _ = await self._run_clipboard_cmd(
                ['xclip', '-selection', 'clipboard', '-t', 'TARGETS', '-o']
            )
            if returncode == 0:
                targets = stdout.decode(errors='replace').strip().split('\n')
                # Prefer PNG
                for target in ('image/png', 'image/jpeg', 'image/bmp'):
                    if target in targets:
                        returncode, stdout, _ = await self._run_clipboard_cmd(
                            ['xclip', '-selection', 'clipboard', '-t', target, '-o']
                        )
                        if returncode == 0 and stdout:
                            return stdout
            # xclip exists but clipboard has no image (or X error): fall through.

        if shutil.which('wl-paste'):
            returncode, stdout, _ = await self._run_clipboard_cmd(
                ['wl-paste', '--type', 'image/png']
            )
            if returncode == 0 and stdout:
                return stdout

        return None

    async def _get_image_macos(self) -> bytes | None:
        """Get image from macOS clipboard, trying multiple pasteboard types."""
        # Try multiple pasteboard types in order of preference
        pasteboard_types = ['PNGf', 'TIFF', 'JPEG', 'BMPf', 'GIFf']
        for pb_type in pasteboard_types:
            script = (
                'try\n'
                f'    set imgData to the clipboard as «class {pb_type}»\n'
                '    return imgData\n'
                'on error\n'
                '    return missing value\n'
                'end try'
            )
            returncode, stdout, _ = await self._run_clipboard_cmd(['osascript', '-e', script])
            if returncode == 0:
                output = stdout
                if output and output != b'missing value':
                    logger.debug(f"Got image from clipboard as {pb_type} ({len(output)} bytes)")
                    return output
        return None

    async def _get_image_windows(self) -> bytes | None:
        """Get image from Windows clipboard."""
        powershell = shutil.which('pwsh') or shutil.which('powershell')
        if not powershell:
            return None
        ps_script = (
            "$ErrorActionPreference = 'Stop'\n"
            "Add-Type -AssemblyName System.Windows.Forms\n"
            "Add-Type -AssemblyName System.Drawing\n"
            "if ([System.Windows.Forms.Clipboard]::ContainsImage()) {\n"
            "    $img = [System.Windows.Forms.Clipboard]::GetImage()\n"
            "    try {\n"
            "        $stream = New-Object System.IO.MemoryStream\n"
            "        $img.Save($stream, [System.Drawing.Imaging.ImageFormat]::Png)\n"
            "        [Convert]::ToBase64String($stream.ToArray())\n"
            "    } finally {\n"
            "        $img.Dispose()\n"
            "    }\n"
            "}\n"
        )
        returncode, stdout, _ = await self._run_clipboard_cmd([powershell, '-NoProfile', '-Command', ps_script])
        if returncode == 0:
            output = stdout.decode(errors='replace').strip()
            if output:
                try:
                    return base64.b64decode(output)
                except ValueError:
                    logger.debug("Windows clipboard returned invalid base64")
        return None

    async def verify_clipboard(self, expected_checksum: str) -> bool:
        """Verify the clipboard contains the expected image.

        Exact byte comparison is attempted first. Clipboards and pasteboards
        may re-encode data (for example JPEG -> PNG on macOS), so when the
        exact checksum differs and Pillow is available we fall back to a
        perceptual-free structural check (dimensions + raw pixel hash).
        """
        if not self.config.get('verify_clipboard', True):
            return True

        current = await self.get_image()
        if not current:
            return False

        actual = hashlib.sha256(current).hexdigest()
        if actual == expected_checksum:
            return True

        # Fallback: compare decoded pixel content when possible.
        expected_bytes = self._last_content
        if expected_bytes is None:
            return False
        return self._pixel_data_equal(expected_bytes, current)

    @staticmethod
    def _pixel_data_equal(a: bytes, b: bytes) -> bool:
        """Compare two encoded images by decoded size and pixel hash."""
        try:
            import hashlib as _hashlib
            import io

            from PIL import Image

            def signature(data: bytes) -> tuple | None:
                with Image.open(io.BytesIO(data)) as img:
                    rgba = img.convert('RGBA')
                    pixel_hash = _hashlib.sha256(rgba.tobytes()).hexdigest()
                    return rgba.size, pixel_hash

            return signature(a) == signature(b)
        except Exception as e:
            logger.debug(f"Pixel comparison unavailable: {e}")
            return False

    async def clear(self) -> bool:
        """Clear clipboard."""
        if self._platform == Platform.LINUX:
            cleared = False
            if shutil.which('xclip'):
                returncode, _, _ = await self._run_clipboard_cmd(
                    ['xclip', '-selection', 'clipboard', '-i', '/dev/null']
                )
                cleared = cleared or returncode == 0
            if shutil.which('wl-copy'):
                returncode, _, _ = await self._run_clipboard_cmd(['wl-copy', '--clear'])
                cleared = cleared or returncode == 0
            return cleared
        if self._platform == Platform.MACOS:
            returncode, _, _ = await self._run_clipboard_cmd(['osascript', '-e', 'set the clipboard to ""'])
            return returncode == 0
        if self._platform == Platform.WINDOWS:
            powershell = shutil.which('pwsh') or shutil.which('powershell')
            if not powershell:
                return False
            ps_script = (
                "Add-Type -AssemblyName System.Windows.Forms\n"
                "[System.Windows.Forms.Clipboard]::Clear()\n"
            )
            returncode, _, _ = await self._run_clipboard_cmd([powershell, '-NoProfile', '-Command', ps_script])
            return returncode == 0
        return False

    async def start_monitoring(self) -> None:
        """Start clipboard monitoring."""
        if self._monitor_task and not self._monitor_task.done():
            return
        if not (self._capabilities and self._capabilities.supports_images):
            logger.debug("Clipboard monitoring skipped: no image-capable clipboard tool")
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
        """Monitor clipboard for changes with error backoff."""
        last_checksum: str | None = None
        interval = float(self.config.get('check_interval', 1.0))
        consecutive_errors = 0

        while True:
            try:
                await asyncio.sleep(interval)
                current = await self.get_image()
                consecutive_errors = 0
                if current:
                    checksum = hashlib.sha256(current).hexdigest()
                    if checksum != last_checksum:
                        last_checksum = checksum
                        for callback in list(self._callbacks):
                            try:
                                await callback(current, checksum)
                            except Exception as e:
                                logger.debug(f"Clipboard callback error: {e}")
            except asyncio.CancelledError:
                break
            except Exception as e:
                consecutive_errors += 1
                logger.debug(f"Clipboard monitor error: {e}")
                # Back off exponentially (bounded) while errors persist so a
                # broken clipboard tool cannot spin the CPU.
                backoff = min(interval * (2 ** min(consecutive_errors, 6)), 30.0)
                try:
                    await asyncio.sleep(backoff)
                except asyncio.CancelledError:
                    break

    def add_callback(self, callback: Callable[[bytes, str], Awaitable[None]]) -> None:
        """Add clipboard change callback."""
        self._callbacks.append(callback)

    def remove_callback(self, callback: Callable[[bytes, str], Awaitable[None]]) -> None:
        """Remove clipboard change callback."""
        if callback in self._callbacks:
            self._callbacks.remove(callback)

    async def cleanup(self) -> None:
        """Cleanup clipboard manager."""
        await self.stop_monitoring()
        if self.config.get('clear_on_stop', False):
            await self.clear()
