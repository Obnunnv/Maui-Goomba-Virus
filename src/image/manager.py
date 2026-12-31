"""
Image management for Relentless Image Persistence Automation.
"""
from __future__ import annotations
import hashlib
import mimetypes
import base64
from pathlib import Path
from typing import Optional, Tuple, Dict, Any
from dataclasses import dataclass
import io

try:
    from PIL import Image
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

from ..core.types import ImageInfo
from ..utils.logging import get_logger


logger = get_logger(__name__)


@dataclass
class ImageValidationResult:
    """Result of image validation."""
    valid: bool
    error: Optional[str] = None
    info: Optional[ImageInfo] = None


class ImageManager:
    """Manages source image loading, validation, and format conversion."""
    
    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self._source_image: Optional[ImageInfo] = None
        self._image_cache: Dict[str, bytes] = {}
    
    def load_source_image(self, path: Optional[str] = None) -> ImageValidationResult:
        """Load and validate the source image."""
        image_path = Path(path or self.config.get('source_path', '')).expanduser()
        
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
        
        logger.info(f"Loaded source image: {image_path} ({width}x{height}, {file_size} bytes)")
        return ImageValidationResult(valid=True, info=self._source_image)
    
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
    
    def get_source_image(self) -> Optional[ImageInfo]:
        """Get the loaded source image info."""
        return self._source_image
    
    def get_image_data(self) -> Optional[bytes]:
        """Get raw image bytes."""
        if not self._source_image:
            return None
        
        cache_key = self._source_image.checksum
        if cache_key in self._image_cache:
            return self._image_cache[cache_key]
        
        try:
            with open(self._source_image.path, 'rb') as f:
                data = f.read()
            self._image_cache[cache_key] = data
            return data
        except Exception as e:
            logger.error(f"Failed to read image data: {e}")
            return None
    
    def get_image_data_for_mime(self, mime_type: str) -> Optional[bytes]:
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
                    # Handle transparency
                    if img.mode in ('RGBA', 'LA', 'P'):
                        background = Image.new('RGB', img.size, (255, 255, 255))
                        background.paste(img, mask=img.split()[-1] if img.mode == 'RGBA' else None)
                        img = background
                    output = io.BytesIO()
                    img.save(output, format='JPEG', quality=95)
                    data = output.getvalue()
                else:
                    # Return original
                    return self.get_image_data()
                
                self._image_cache[cache_key] = data
                return data
        except Exception as e:
            logger.error(f"Failed to convert image to {mime_type}: {e}")
            return self.get_image_data()
    
    def create_thumbnail(self, max_size: Tuple[int, int] = (256, 256)) -> Optional[bytes]:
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


def create_image_manager(config: Dict[str, Any]) -> ImageManager:
    """Factory function to create ImageManager."""
    return ImageManager(config)