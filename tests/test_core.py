"""
Tests for core types and functionality.
"""
from __future__ import annotations
import pytest
from pathlib import Path
from datetime import datetime

from src.core.types import (
    Platform, DestinationType, InteractionMethod,
    ApplicationCapability, ActionStatus, ImageInfo,
    Destination, AutomationAction, TimingConfig, SessionStats
)


class TestEnums:
    """Test enum values."""
    
    def test_platform_values(self):
        assert Platform.LINUX.value == "linux"
        assert Platform.MACOS.value == "darwin"
        assert Platform.WINDOWS.value == "win32"
    
    def test_destination_types(self):
        assert DestinationType.CLIPBOARD.value == "clipboard"
        assert DestinationType.APPLICATION.value == "application"
        assert DestinationType.BROWSER.value == "browser"
        assert DestinationType.FILE_SYSTEM.value == "file_system"
    
    def test_interaction_methods(self):
        assert InteractionMethod.CLIPBOARD_PASTE.value == "clipboard_paste"
        assert InteractionMethod.DATA_URL.value == "data_url"
        assert InteractionMethod.FILE_WRITE.value == "file_write"


class TestImageInfo:
    """Test ImageInfo dataclass."""
    
    def test_image_info_creation(self):
        img = ImageInfo(
            path=Path("/tmp/test.png"),
            format="png",
            size_bytes=1024,
            width=100,
            height=100,
            mime_type="image/png"
        )
        # On Windows, Path expands to C:/tmp/test.png, so compare resolved paths
        assert img.path.name == "test.png"
        assert img.path.suffix == ".png"
        assert img.format == "png"
        assert img.size_bytes == 1024
    
    def test_path_expansion(self):
        img = ImageInfo(
            path="~/test.png",
            format="png",
            size_bytes=100,
            width=10,
            height=10,
            mime_type="image/png"
        )
        assert img.path.is_absolute()


class TestDestination:
    """Test Destination dataclass."""
    
    def test_destination_creation(self):
        dest = Destination(
            id="test_1",
            name="Test Destination",
            type=DestinationType.CLIPBOARD,
            capabilities={ApplicationCapability.IMAGE_PASTE},
            preferred_methods=[InteractionMethod.CLIPBOARD_PASTE],
            confidence=0.8
        )
        assert dest.id == "test_1"
        assert dest.confidence == 0.8
        assert dest.enabled is True
        assert dest.excluded is False
    
    def test_success_rate(self):
        dest = Destination(id="test", name="Test")
        assert dest.success_rate == 0.0
        
        dest.success_count = 5
        dest.failure_count = 5
        assert dest.success_rate == 0.5
        
        dest.success_count = 10
        dest.failure_count = 0
        assert dest.success_rate == 1.0
    
    def test_can_use_method(self):
        # Test with empty preferred_methods (allows all)
        dest = Destination(id="test", name="Test")
        assert dest.can_use_method(InteractionMethod.CLIPBOARD_PASTE) is True
        assert dest.can_use_method(InteractionMethod.FILE_WRITE) is True
        assert dest.can_use_method(InteractionMethod.DATA_URL) is True
        
        # Test with specific preferred_methods (only allows those)
        dest = Destination(
            id="test",
            name="Test",
            preferred_methods=[InteractionMethod.CLIPBOARD_PASTE, InteractionMethod.DATA_URL]
        )
        assert dest.can_use_method(InteractionMethod.CLIPBOARD_PASTE) is True
        assert dest.can_use_method(InteractionMethod.DATA_URL) is True
        assert dest.can_use_method(InteractionMethod.FILE_WRITE) is False
        
        dest.preferred_methods = [InteractionMethod.CLIPBOARD_PASTE]
        assert dest.can_use_method(InteractionMethod.CLIPBOARD_PASTE) is True
        assert dest.can_use_method(InteractionMethod.DATA_URL) is False


class TestAutomationAction:
    """Test AutomationAction dataclass."""
    
    def test_action_creation(self):
        action = AutomationAction(
            destination=None,
            method=InteractionMethod.CLIPBOARD_PASTE,
            status=ActionStatus.PENDING
        )
        assert action.status == ActionStatus.PENDING
        assert action.duration is None
    
    def test_duration_calculation(self):
        action = AutomationAction()
        action.started_at = datetime(2024, 1, 1, 12, 0, 0)
        action.completed_at = datetime(2024, 1, 1, 12, 0, 5)
        assert action.duration == 5.0


class TestTimingConfig:
    """Test TimingConfig."""
    
    def test_default_timing(self):
        timing = TimingConfig()
        assert timing.min_delay == 2.0
        assert timing.normal_min == 5.0
        assert timing.normal_max == 20.0
    
    def test_get_next_delay(self):
        timing = TimingConfig(
            min_delay=1.0,
            normal_min=2.0,
            normal_max=3.0,
            long_min=10.0,
            long_max=20.0,
            long_probability=0.0,
            jitter=0.0,
            randomize=False
        )
        delay = timing.get_next_delay()
        assert 2.0 <= delay <= 3.0
    
    def test_jitter(self):
        timing = TimingConfig(
            normal_min=10.0,
            normal_max=10.0,
            jitter=0.5,
            randomize=True,
            long_probability=0.0
        )
        delays = [timing.get_next_delay() for _ in range(100)]
        # With 50% jitter, should vary between 5 and 15
        assert all(5.0 <= d <= 15.0 for d in delays)


class TestSessionStats:
    """Test SessionStats."""
    
    def test_stats_creation(self):
        stats = SessionStats()
        assert stats.total_actions == 0
        assert stats.success_rate == 0.0
    
    def test_success_rate(self):
        stats = SessionStats()
        stats.total_actions = 10
        stats.successful_actions = 7
        stats.failed_actions = 3
        assert stats.success_rate == 0.7
    
    def test_duration(self):
        stats = SessionStats()
        stats.started_at = datetime(2024, 1, 1, 12, 0, 0)
        stats.stopped_at = datetime(2024, 1, 1, 12, 1, 0)
        assert stats.duration == 60.0


if __name__ == '__main__':
    pytest.main([__file__, '-v'])