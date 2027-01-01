"""
Image management for Maui Goomba Virus (MGV) Automation.
"""
from __future__ import annotations

import base64
import hashlib
import io
import mimetypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from PIL import Image
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

from importlib import resources as importlib_resources

from ..core.types import ImageInfo
from ..utils.logging import get_logger

logger = get_logger(__name__)


@dataclass
class ImageValidationResult:
    """Result of image validation."""
    valid: bool
    error: str | None = None
    info: ImageInfo | None = None


class ImageManager:
    """Manages source image loading, validation, and format conversion."""

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self._source_image: ImageInfo | None = None
        self._image_cache: dict[str, bytes] = {}
        self._source_mtime: float = 0.0

    def _get_default_image_path(self) -> Path | None:
        """Get the path to the bundled default image."""
        # Try importlib.resources first (works for installed packages)
        try:
            with importlib_resources.as_file(
                importlib_resources.files('src.mgv.assets').joinpath('default.webp')
            ) as path:
                return Path(path)
        except (ImportError, AttributeError, FileNotFoundError, ModuleNotFoundError):
            pass
        # Fallback: relative to this module (dev mode)
        here = Path(__file__).resolve()
        candidate = here.parent.parent / 'mgv' / 'assets' / 'default.webp'
        if candidate.exists():
            return candidate
        # Fallback: relative to current working directory (dev mode)
        cwd_candidate = Path('src/mgv/assets/default.webp')
        if cwd_candidate.exists():
            return cwd_candidate
        return None

    def load_source_image(self, path: str | None = None) -> ImageValidationResult:
        """Load and validate the source image."""
        # If no path provided and no source_path in config, try bundled default
        source_path = path or self.config.get('source_path', '')
        if not source_path:
            default_path = self._get_default_image_path()
            if default_path:
                logger.info(f"Using bundled default image: {default_path}")
                image_path = default_path
            else:
                return ImageValidationResult(
                    valid=False,
                    error="No source image path provided and no bundled default image found"
                )
        else:
            image_path = Path(source_path).expanduser()

        if not image_path.exists():
            return ImageValidationResult(
                valid=False,
                error=f"Image file not found: {image_path}"
            )

        # Check file size
        max_size = self.config.get('max_size_mb', 50) * 1024 * 1024
        file_size = image_path.stat().st_size
        if max_size > 0 and file_size > max_size:
            return ImageValidationResult(
                valid=False,
                error=f"Image too large: {file_size} bytes (max {max_size})"
            )

        # Check format
        allowed_formats = [f.lower() for f in self.config.get('allowed_formats', [])]
        suffix = image_path.suffix.lower().lstrip('.')
        if allowed_formats and suffix not in allowed_formats:
            return ImageValidationResult(
                valid=False,
                error=f"Unsupported format: {suffix}. Allowed: {allowed_formats}"
            )

        # Load and validate with PIL if available
        width, height = 0, 0
        mime_type = mimetypes.guess_type(str(image_path))[0] or 'application/octet-stream'

        if PIL_AVAILABLE:
            try:
                with Image.open(image_path) as img:
                    width, height = img.size
                    # Verify it's a valid image
                    img.verify()
            except Exception as e:
                return ImageValidationResult(
                    valid=False,
                    error=f"Invalid image file: {e}"
                )

        # Calculate checksum
        checksum = self._calculate_checksum(image_path)

        # Generate data URL
        data_url = self._generate_data_url(image_path, mime_type)

        self._source_image = ImageInfo(
            path=image_path,
            format=suffix,
            size_bytes=file_size,
            width=width,
            height=height,
            mime_type=mime_type,
            data_url=data_url,
            checksum=checksum
        )

        try:
            self._source_mtime = image_path.stat().st_mtime
        except OSError:
            self._source_mtime = 0.0

        logger.info(f"Loaded source image: {image_path} ({width}x{height}, {file_size} bytes)")
        return ImageValidationResult(valid=True, info=self._source_image)

    def reload_if_changed(self) -> bool:
        """Reload the source image when it changed on disk.

        Long-running sessions should pick up user edits to the source file
        instead of persisting a stale image forever. Returns True when a
        reload happened (and succeeded).
        """
        if not self._source_image:
            return False

        path = self._source_image.path
        try:
            stat = path.stat()
        except OSError:
            logger.warning(f"Source image disappeared: {path}")
            return False

        if stat.st_mtime == self._source_mtime and stat.st_size == self._source_image.size_bytes:
            return False

        logger.info(f"Source image changed on disk, reloading: {path}")
        self._image_cache.clear()
        result = self.load_source_image(str(path))
        return result.valid

    def _calculate_checksum(self, path: Path) -> str:
        """Calculate SHA256 checksum of image file."""
        sha256 = hashlib.sha256()
        with open(path, 'rb') as f:
            for chunk in iter(lambda: f.read(8192), b''):
                sha256.update(chunk)
        return sha256.hexdigest()

    def _generate_data_url(self, path: Path, mime_type: str) -> str:
        """Generate data URL for the image."""
        with open(path, 'rb') as f:
            encoded = base64.b64encode(f.read()).decode('ascii')
        return f"data:{mime_type};base64,{encoded}"

    def get_source_image(self) -> ImageInfo | None:
        """Get the loaded source image info."""
        return self._source_image

    def get_image_data(self) -> bytes | None:
        """Get raw image bytes."""
        if not self._source_image:
            return None

        cache_key = self._source_image.checksum
        if cache_key is not None and cache_key in self._image_cache:
            return self._image_cache[cache_key]

        try:
            with open(self._source_image.path, 'rb') as f:
                data = f.read()
            if cache_key is not None:
                self._image_cache[cache_key] = data
            return data
        except Exception as e:
            logger.error(f"Failed to read image data: {e}")
            return None

    def get_image_data_for_mime(self, mime_type: str) -> bytes | None:
        """Get image data converted to specific MIME type."""
        if not PIL_AVAILABLE or not self._source_image:
            return self.get_image_data()

        cache_key = f"{self._source_image.checksum}:{mime_type}"
        if cache_key in self._image_cache:
            return self._image_cache[cache_key]

        try:
            with Image.open(self._source_image.path) as img:
                # Convert if needed
                if mime_type == 'image/png' and img.format != 'PNG':
                    output = io.BytesIO()
                    img.save(output, format='PNG')
                    data = output.getvalue()
                elif mime_type == 'image/jpeg' and img.format != 'JPEG':
                    # JPEG has no alpha channel: composite onto white for any
                    # mode that can carry transparency (RGBA, LA, P with
                    # transparency info, etc.).
                    jpeg_source: Any = img
                    if img.mode not in ('RGB', 'L'):
                        rgba = img.convert('RGBA')
                        background = Image.new('RGB', rgba.size, (255, 255, 255))
                        background.paste(rgba, mask=rgba.split()[-1])
                        jpeg_source = background
                    output = io.BytesIO()
                    jpeg_source.save(output, format='JPEG', quality=95)
                    data = output.getvalue()
                else:
                    # Return original
                    return self.get_image_data()

                self._image_cache[cache_key] = data
                return data
        except Exception as e:
            logger.error(f"Failed to convert image to {mime_type}: {e}")
            return self.get_image_data()

    def create_thumbnail(self, max_size: tuple[int, int] = (256, 256)) -> bytes | None:
        """Create a thumbnail of the source image."""
        if not PIL_AVAILABLE or not self._source_image:
            return None

        cache_key = f"{self._source_image.checksum}:thumb:{max_size[0]}x{max_size[1]}"
        if cache_key in self._image_cache:
            return self._image_cache[cache_key]

        try:
            with Image.open(self._source_image.path) as img:
                img.thumbnail(max_size, Image.Resampling.LANCZOS)
                output = io.BytesIO()
                img.save(output, format='PNG')
                data = output.getvalue()
                self._image_cache[cache_key] = data
                return data
        except Exception as e:
            logger.error(f"Failed to create thumbnail: {e}")
            return None

    def clear_cache(self) -> None:
        """Clear image cache."""
        self._image_cache.clear()

    @property
    def is_loaded(self) -> bool:
        """Check if source image is loaded."""
        return self._source_image is not None


def create_image_manager(config: dict[str, Any]) -> ImageManager:
    """Factory function to create ImageManager."""
    return ImageManager(config)
