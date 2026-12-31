"""
Tests for image management.
"""
from __future__ import annotations
import pytest
import tempfile
from pathlib import Path
from PIL import Image

from src.image.manager import ImageManager, ImageValidationResult


class TestImageManager:
    """Test ImageManager."""
    
    @pytest.fixture
    def test_image(self):
        """Create a test image."""
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as f:
            img = Image.new('RGB', (100, 100), color='red')
            img.save(f, 'PNG')
            yield Path(f.name)
        Path(f.name).unlink(missing_ok=True)
    
    @pytest.fixture
    def config(self):
        """Test configuration."""
        return {
            'source_path': '',
            'allowed_formats': ['png', 'jpg', 'jpeg'],
            'max_size_mb': 10,
            'copy_on_startup': True,
            'verify_clipboard': True
        }
    
    def test_load_valid_image(self, test_image, config):
        config['source_path'] = str(test_image)
        manager = ImageManager(config)
        
        result = manager.load_source_image()
        
        assert result.valid is True
        assert result.info is not None
        assert result.info.path == test_image
        assert result.info.width == 100
        assert result.info.height == 100
        assert result.info.format == 'png'
        assert result.info.mime_type == 'image/png'
        assert result.info.data_url is not None
        assert result.info.data_url.startswith('data:image/png;base64,')
        assert result.info.checksum is not None
    
    def test_load_nonexistent_image(self, config):
        config['source_path'] = '/nonexistent/path/image.png'
        manager = ImageManager(config)
        
        result = manager.load_source_image()
        
        assert result.valid is False
        assert 'not found' in result.error.lower()
    
    def test_load_invalid_format(self, config):
        with tempfile.NamedTemporaryFile(suffix='.txt', delete=False) as f:
            f.write(b'not an image')
            txt_path = Path(f.name)
        
        try:
            config['source_path'] = str(txt_path)
            manager = ImageManager(config)
            
            result = manager.load_source_image()
            
            assert result.valid is False
        finally:
            txt_path.unlink(missing_ok=True)
    
    def test_size_limit(self, test_image, config):
        config['source_path'] = str(test_image)
        config['max_size_mb'] = 0.0001  # Very small limit
        
        manager = ImageManager(config)
        result = manager.load_source_image()
        
        assert result.valid is False
        assert 'too large' in result.error.lower()
    
    def test_get_image_data(self, test_image, config):
        config['source_path'] = str(test_image)
        manager = ImageManager(config)
        manager.load_source_image()
        
        data = manager.get_image_data()
        
        assert data is not None
        assert len(data) > 0
        # Should be cached
        data2 = manager.get_image_data()
        assert data is data2
    
    def test_clear_cache(self, test_image, config):
        config['source_path'] = str(test_image)
        manager = ImageManager(config)
        manager.load_source_image()
        manager.get_image_data()
        
        manager.clear_cache()
        
        # Next call should re-read
        data = manager.get_image_data()
        assert data is not None
    
    def test_is_loaded(self, test_image, config):
        config['source_path'] = str(test_image)
        manager = ImageManager(config)
        
        assert manager.is_loaded is False
        
        manager.load_source_image()
        
        assert manager.is_loaded is True


if __name__ == '__main__':
    pytest.main([__file__, '-v'])