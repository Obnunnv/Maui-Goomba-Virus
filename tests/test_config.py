"""
Tests for configuration management.
"""
from __future__ import annotations
import pytest
import tempfile
import yaml
from pathlib import Path

from src.config.manager import ConfigManager, load_config, CoreConfig, ImageConfig


class TestConfigManager:
    """Test ConfigManager."""
    
    def test_load_default_config(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "test.yaml"
            user_path = Path(tmpdir) / "nonexistent.yaml"
            config_data = {
                'core': {'min_delay': 3.0, 'log_level': 'DEBUG'},
                'image': {'source_path': '/tmp/test.png'}
            }
            with open(config_path, 'w') as f:
                yaml.dump(config_data, f)
            
            manager = ConfigManager(config_path, user_path)
            config = manager.load()
            
            assert config['core']['min_delay'] == 3.0
            assert config['core']['log_level'] == 'DEBUG'
            assert config['image']['source_path'] == '/tmp/test.png'
    
    def test_user_config_override(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            default_path = Path(tmpdir) / "default.yaml"
            user_path = Path(tmpdir) / "user.yaml"
            
            default_data = {'core': {'min_delay': 2.0, 'normal_delay_min': 5.0}}
            user_data = {'core': {'min_delay': 5.0}}  # Override only min_delay
            
            with open(default_path, 'w') as f:
                yaml.dump(default_data, f)
            with open(user_path, 'w') as f:
                yaml.dump(user_data, f)
            
            manager = ConfigManager(default_path, user_path)
            config = manager.load()
            
            assert config['core']['min_delay'] == 5.0  # Overridden
            assert config['core']['normal_delay_min'] == 5.0  # Preserved from default
    
    def test_get_set_dot_notation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "test.yaml"
            user_path = Path(tmpdir) / "nonexistent.yaml"
            with open(config_path, 'w') as f:
                yaml.dump({'core': {'min_delay': 2.0}}, f)
            
            manager = ConfigManager(config_path, user_path)
            manager.load()
            
            assert manager.get('core.min_delay') == 2.0
            assert manager.get('core.nonexistent', 'default') == 'default'
            
            manager.set('core.min_delay', 10.0)
            assert manager.get('core.min_delay') == 10.0
            
            manager.set('new.nested.value', 'test')
            assert manager.get('new.nested.value') == 'test'
    
    def test_typed_config_objects(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "test.yaml"
            user_path = Path(tmpdir) / "nonexistent.yaml"
            with open(config_path, 'w') as f:
                yaml.dump({
                    'core': {'min_delay': 3.0, 'normal_delay_min': 10.0},
                    'image': {'source_path': '/tmp/img.png', 'max_size_mb': 25}
                }, f)
            
            manager = ConfigManager(config_path, user_path)
            manager.load()
            
            core = manager.core
            assert isinstance(core, CoreConfig)
            assert core.min_delay == 3.0
            
            image = manager.image
            assert isinstance(image, ImageConfig)
            assert image.max_size_mb == 25
    
    def test_timing_config(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "test.yaml"
            user_path = Path(tmpdir) / "nonexistent.yaml"
            with open(config_path, 'w') as f:
                yaml.dump({
                    'core': {
                        'min_delay': 1.0,
                        'normal_delay_min': 5.0,
                        'normal_delay_max': 15.0,
                        'long_delay_min': 30.0,
                        'long_delay_max': 60.0,
                        'long_delay_probability': 0.2
                    },
                    'scheduling': {'jitter': 0.5, 'randomize': True}
                }, f)
            
            manager = ConfigManager(config_path, user_path)
            manager.load()
            
            timing = manager.get_timing_config()
            assert timing.min_delay == 1.0
            assert timing.jitter == 0.5
            assert timing.randomize is True
    
    def test_validation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "test.yaml"
            user_path = Path(tmpdir) / "nonexistent.yaml"
            with open(config_path, 'w') as f:
                yaml.dump({
                    'core': {'min_delay': -1, 'normal_delay_min': 20, 'normal_delay_max': 10}
                }, f)
            
            manager = ConfigManager(config_path, user_path)
            manager.load()
            errors = manager.validate()
            
            assert any('min_delay must be >= 0' in e for e in errors)
            assert any('normal_delay_min must be <= normal_delay_max' in e for e in errors)


if __name__ == '__main__':
    pytest.main([__file__, '-v'])