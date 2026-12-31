"""
Tests for destination registry.
"""
from __future__ import annotations
import pytest
from datetime import datetime, timedelta

from src.core.types import (
    Destination, DestinationType, InteractionMethod,
    ApplicationCapability, ImageInfo
)
from src.registry.destination_registry import DestinationRegistry, DestinationStats


class TestDestinationRegistry:
    """Test DestinationRegistry."""
    
    @pytest.fixture
    def registry(self):
        return DestinationRegistry({'discovery': {'cache_enabled': False}})
    
    @pytest.fixture
    def sample_destinations(self):
        return [
            Destination(
                id="clipboard_1",
                name="Clipboard",
                type=DestinationType.CLIPBOARD,
                capabilities={ApplicationCapability.IMAGE_PASTE},
                preferred_methods=[InteractionMethod.CLIPBOARD_PASTE],
                confidence=1.0
            ),
            Destination(
                id="app_1",
                name="Text Editor",
                type=DestinationType.APPLICATION,
                application_name="Code",
                capabilities={ApplicationCapability.IMAGE_PASTE},
                preferred_methods=[InteractionMethod.CLIPBOARD_PASTE],
                confidence=0.8
            ),
            Destination(
                id="browser_1",
                name="Browser Tab",
                type=DestinationType.BROWSER,
                capabilities={ApplicationCapability.EMBED_DISPLAY},
                preferred_methods=[InteractionMethod.DATA_URL],
                confidence=0.9
            ),
        ]
    
    def test_register_destinations(self, registry, sample_destinations):
        for dest in sample_destinations:
            registry.register(dest)
        
        assert len(registry.get_all()) == 3
        assert registry.get("clipboard_1") is not None
    
    def test_unregister(self, registry, sample_destinations):
        registry.register(sample_destinations[0])
        assert registry.unregister("clipboard_1") is True
        assert registry.get("clipboard_1") is None
        assert registry.unregister("nonexistent") is False
    
    def test_get_by_type(self, registry, sample_destinations):
        for dest in sample_destinations:
            registry.register(dest)
        
        clipboards = registry.get_by_type(DestinationType.CLIPBOARD)
        assert len(clipboards) == 1
        assert clipboards[0].id == "clipboard_1"
        
        apps = registry.get_by_type(DestinationType.APPLICATION)
        assert len(apps) == 1
    
    def test_enable_disable_exclude(self, registry, sample_destinations):
        registry.register(sample_destinations[0])
        
        # Disable
        registry.disable_destination("clipboard_1")
        assert registry.get("clipboard_1").enabled is False
        assert len(registry.get_enabled_destinations()) == 0
        
        # Enable
        registry.enable_destination("clipboard_1")
        assert registry.get("clipboard_1").enabled is True
        assert len(registry.get_enabled_destinations()) == 1
        
        # Exclude
        registry.exclude_destination("clipboard_1", "User requested")
        assert registry.get("clipboard_1").excluded is True
        assert len(registry.get_enabled_destinations()) == 0
    
    def test_record_result(self, registry, sample_destinations):
        registry.register(sample_destinations[0])
        
        registry.record_result("clipboard_1", InteractionMethod.CLIPBOARD_PASTE, True, 1.5)
        registry.record_result("clipboard_1", InteractionMethod.CLIPBOARD_PASTE, True, 2.0)
        registry.record_result("clipboard_1", InteractionMethod.CLIPBOARD_PASTE, False, 0.5)
        
        stats = registry.get_stats("clipboard_1")
        assert stats.total_attempts == 3
        assert stats.successful_attempts == 2
        assert stats.failed_attempts == 1
        assert stats.success_rate == pytest.approx(2/3)
        assert stats.average_duration == pytest.approx(4.0/3)
    
    def test_select_destination(self, registry, sample_destinations):
        for dest in sample_destinations:
            registry.register(dest)
        
        # Should select something
        selected = registry.select_destination()
        assert selected is not None
        assert selected.id in ["clipboard_1", "app_1", "browser_1"]
    
    def test_select_excludes_recent(self, registry, sample_destinations):
        for dest in sample_destinations:
            registry.register(dest)
        
        # Mark clipboard as recently used
        registry._recent_destinations = ["clipboard_1"]  # Access private for test
        
        selected = registry.select_destination(exclude_ids={"clipboard_1"})
        assert selected is not None
        assert selected.id != "clipboard_1"
    
    def test_get_summary(self, registry, sample_destinations):
        for dest in sample_destinations:
            registry.register(dest)
        
        registry.disable_destination("app_1")
        registry.exclude_destination("browser_1")
        
        summary = registry.get_summary()
        assert summary['total_destinations'] == 3
        assert summary['enabled_destinations'] == 1  # Only clipboard
        assert 'clipboard' in summary['by_type']


class TestDestinationStats:
    """Test DestinationStats."""
    
    def test_record_attempt(self):
        stats = DestinationStats(destination_id="test")
        
        stats.record_attempt(InteractionMethod.CLIPBOARD_PASTE, True, 1.0)
        stats.record_attempt(InteractionMethod.CLIPBOARD_PASTE, True, 2.0)
        stats.record_attempt(InteractionMethod.DATA_URL, False, 0.5)
        
        assert stats.total_attempts == 3
        assert stats.successful_attempts == 2
        assert stats.failed_attempts == 1
        assert stats.methods_tried['clipboard_paste'] == 2
        assert stats.methods_tried['data_url'] == 1
        assert stats.methods_succeeded['clipboard_paste'] == 2
        assert stats.consecutive_failures == 1
    
    def test_is_reliable(self):
        stats = DestinationStats(destination_id="test")
        
        # Not enough attempts
        assert stats.is_reliable is False
        
        # Enough attempts but low success rate
        for _ in range(5):
            stats.record_attempt(InteractionMethod.CLIPBOARD_PASTE, False, 1.0)
        assert stats.is_reliable is False
        
        # High success rate
        stats = DestinationStats(destination_id="test2")
        for _ in range(10):
            stats.record_attempt(InteractionMethod.CLIPBOARD_PASTE, True, 1.0)
        assert stats.is_reliable is True
    
    def test_get_best_method(self):
        stats = DestinationStats(destination_id="test")
        
        stats.record_attempt(InteractionMethod.CLIPBOARD_PASTE, True, 1.0)
        stats.record_attempt(InteractionMethod.CLIPBOARD_PASTE, True, 1.0)
        stats.record_attempt(InteractionMethod.DATA_URL, True, 1.0)
        stats.record_attempt(InteractionMethod.FILE_WRITE, False, 1.0)
        
        best = stats.get_best_method()
        assert best == InteractionMethod.CLIPBOARD_PASTE


if __name__ == '__main__':
    pytest.main([__file__, '-v'])