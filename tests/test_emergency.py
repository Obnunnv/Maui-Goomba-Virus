"""
Tests for Emergency Revert System.
"""
from __future__ import annotations
import asyncio
import json
import tempfile
from pathlib import Path
from typing import Any, Dict

import pytest

from src.emergency.trigger import TriggerDetector, create_trigger_detector, TriggerMatch
from src.emergency.state import (
    StateManager,
    SystemState,
    ClipboardState,
    WindowState,
    ApplicationState,
    RestoreOperation,
    RestoreResult,
    PlatformStateHandler,
    create_state_manager,
)
from src.emergency.manager import EmergencyRevertManager, EmergencyRevertReport, create_emergency_revert_manager
from src.utils.platform import get_current_platform
from src.core.types import Platform


class TestTriggerDetector:
    """Test trigger phrase detection."""
    
    def test_exact_match(self):
        """Test exact phrase match."""
        detector = create_trigger_detector()
        match = detector.check_text("arthur gamboa")
        assert match is not None
        assert match.matched_text == "arthur gamboa"
    
    def test_uppercase(self):
        """Test uppercase match."""
        detector = create_trigger_detector()
        match = detector.check_text("ARTHUR GAMBOA")
        assert match is not None
    
    def test_mixed_case(self):
        """Test mixed case match."""
        detector = create_trigger_detector()
        match = detector.check_text("Arthur Gamboa")
        assert match is not None
    
    def test_multiple_spaces(self):
        """Test multiple spaces between words."""
        detector = create_trigger_detector()
        match = detector.check_text("arthur    gamboa")
        assert match is not None
    
    def test_tab_separator(self):
        """Test tab separator."""
        detector = create_trigger_detector()
        match = detector.check_text("arthur\tgamboa")
        assert match is not None
    
    def test_newline_separator(self):
        """Test newline separator."""
        detector = create_trigger_detector()
        match = detector.check_text("arthur\ngamboa")
        assert match is not None
    
    def test_in_text(self):
        """Test phrase embedded in text."""
        detector = create_trigger_detector()
        match = detector.check_text("Please help arthur gamboa now")
        assert match is not None
    
    def test_no_false_positive_partial(self):
        """Test no match for partial phrase."""
        detector = create_trigger_detector()
        match = detector.check_text("arthur")
        assert match is None
        match = detector.check_text("gamboa")
        assert match is None
        match = detector.check_text("arthurgamboa")  # no space
        assert match is None
    
    def test_no_false_positive_similar(self):
        """Test no match for similar phrases."""
        detector = create_trigger_detector()
        match = detector.check_text("arthur gameboa")
        assert match is None
        match = detector.check_text("arthur gabmoa")
        assert match is None
    
    def test_streaming_input(self):
        """Test streaming input across chunks."""
        detector = create_trigger_detector()
        
        # First chunk - partial
        match = detector.add_input("Please help ")
        assert match is None
        
        # Second chunk - completes trigger
        match = detector.add_input("arthur gamboa")
        assert match is not None
        assert detector.is_triggered
    
    def test_reset(self):
        """Test detector reset."""
        detector = create_trigger_detector()
        detector.add_input("arthur gamboa")
        assert detector.is_triggered
        
        detector.reset()
        assert not detector.is_triggered
        
        match = detector.check_text("arthur gamboa")
        assert match is not None


class TestSystemState:
    """Test system state serialization."""
    
    def test_system_state_creation(self):
        """Test creating a system state."""
        state = SystemState()
        assert state.snapshot_id is not None
        assert state.platform == get_current_platform()
    
    def test_system_state_json_roundtrip(self):
        """Test JSON serialization/deserialization."""
        state = SystemState()
        state.clipboard = ClipboardState(
            has_image=True,
            image_format='png',
            text_content='test text'
        )
        state.window = WindowState(
            active_window_id='0x1234',
            active_window_title='Test Window',
            active_window_pid=12345
        )
        state.application = ApplicationState(
            focused_app_pid=12345,
            focused_app_name='Test App',
            temp_files=['/tmp/file1.txt', '/tmp/file2.txt']
        )
        state.metadata = {'test': 'value'}
        
        json_str = state.to_json()
        restored = SystemState.from_json(json_str)
        
        assert restored.snapshot_id == state.snapshot_id
        assert restored.platform == state.platform
        assert restored.clipboard.has_image == state.clipboard.has_image
        assert restored.clipboard.image_format == state.clipboard.image_format
        assert restored.clipboard.text_content == state.clipboard.text_content
        assert restored.window.active_window_id == state.window.active_window_id
        assert restored.window.active_window_title == state.window.active_window_title
        assert restored.application.focused_app_name == state.application.focused_app_name
        assert restored.application.temp_files == state.application.temp_files
        assert restored.metadata == state.metadata


class TestStateManager:
    """Test state manager operations."""
    
    @pytest.fixture
    def config(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            yield {
                'emergency': {
                    'enabled': True,
                    'auto_snapshot': True,
                    'snapshot_interval': 1,
                    'max_snapshots': 5,
                    'snapshot_dir': tmpdir,
                    'report_dir': tmpdir,
                }
            }
    
    @pytest.fixture
    def state_manager(self, config):
        return create_state_manager(config)
    
    @pytest.mark.asyncio
    async def test_capture_snapshot(self, state_manager):
        """Test capturing a snapshot."""
        snapshot = await state_manager.capture_snapshot("Test snapshot")
        
        assert isinstance(snapshot, SystemState)
        assert snapshot.metadata.get('description') == "Test snapshot"
        assert len(state_manager.get_snapshots()) == 1
    
    @pytest.mark.asyncio
    async def test_multiple_snapshots(self, state_manager):
        """Test multiple snapshots with limit."""
        for i in range(10):
            await state_manager.capture_snapshot(f"Snapshot {i}")
        
        # Should be limited to max_snapshots (5)
        snapshots = state_manager.get_snapshots()
        assert len(snapshots) == 5
        
        # Should have the last 5
        assert snapshots[0].metadata.get('description') == "Snapshot 5"
        assert snapshots[-1].metadata.get('description') == "Snapshot 9"
    
    @pytest.mark.asyncio
    async def test_restore_latest_no_snapshots(self, state_manager):
        """Test restore with no snapshots."""
        operations = await state_manager.restore_latest()
        
        assert len(operations) == 1
        assert operations[0].result == RestoreResult.SKIPPED
        assert "No snapshots" in operations[0].error
    
    @pytest.mark.asyncio
    async def test_clear_snapshots(self, state_manager):
        """Test clearing snapshots."""
        await state_manager.capture_snapshot("Test")
        assert len(state_manager.get_snapshots()) == 1
        
        state_manager.clear_snapshots()
        assert len(state_manager.get_snapshots()) == 0


class MockEngine:
    """Mock engine for testing."""
    def __init__(self):
        self._state = type('State', (), {'running': False})()
        self._scheduler = None
        self._discovery = None
    
    async def emergency_stop(self):
        pass
    
    def get_state(self):
        return self._state


class MockAdapter:
    """Mock platform adapter."""
    async def get_active_window(self):
        return {'id': '0x1234', 'title': 'Test', 'pid': 1234}
    
    async def list_windows(self):
        return []
    
    async def focus_window(self, window_id):
        return True


class MockClipboard:
    """Mock clipboard manager."""
    async def get_image(self):
        return b'fake_image_data'
    
    async def _set_image_windows(self, data, mime):
        return True
    
    async def stop_monitoring(self):
        pass
    
    async def cleanup(self):
        pass


class TestEmergencyRevertManager:
    """Test emergency revert manager."""
    
    @pytest.fixture
    def config(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            yield {
                'emergency': {
                    'enabled': True,
                    'trigger_phrase': 'arthur gamboa',
                    'auto_snapshot': False,
                    'snapshot_interval': 1,
                    'max_snapshots': 5,
                    'snapshot_dir': tmpdir,
                    'report_dir': tmpdir,
                    'confirm_manual': False,
                }
            }
    
    @pytest.fixture
    def engine(self):
        return MockEngine()
    
    @pytest.fixture
    def adapter(self):
        return MockAdapter()
    
    @pytest.fixture
    def clipboard(self):
        return MockClipboard()
    
    @pytest.fixture
    async def manager(self, config, engine, adapter, clipboard):
        manager = EmergencyRevertManager(config, engine, adapter, clipboard)
        await manager.initialize()
        yield manager
        await manager.cleanup()
    
    @pytest.mark.asyncio
    async def test_initialization(self, manager):
        """Test manager initialization."""
        assert manager.state_manager is not None
        assert manager.trigger_detector is not None
        assert not manager._triggered
    
    @pytest.mark.asyncio
    async def test_manual_trigger(self, manager):
        """Test manual trigger via API."""
        result = manager.manual_trigger("arthur gamboa")
        assert result is True
        assert manager._triggered
    
    @pytest.mark.asyncio
    async def test_manual_trigger_case_insensitive(self, manager):
        """Test manual trigger with different cases."""
        result = manager.manual_trigger("ARTHUR GAMBOA")
        assert result is True
    
    @pytest.mark.asyncio
    async def test_manual_trigger_with_spaces(self, manager):
        """Test manual trigger with extra spaces."""
        result = manager.manual_trigger("arthur    gamboa")
        assert result is True
    
    @pytest.mark.asyncio
    async def test_check_input(self, manager):
        """Test check_input method."""
        result = manager.check_input("help arthur gamboa please")
        assert result is True
    
    @pytest.mark.asyncio
    async def test_emergency_revert(self, manager):
        """Test full emergency revert."""
        report = await manager.emergency_revert()
        
        assert isinstance(report, EmergencyRevertReport)
        assert report.trigger_detected
        assert report.shutdown_complete
        assert report.shutdown_time > 0
        assert report.total_restoration_time > 0
    
    @pytest.mark.asyncio
    async def test_get_status(self, manager):
        """Test get_status method."""
        status = manager.get_status()
        
        assert status['enabled'] is True
        assert status['triggered'] is False
        assert status['platform'] == get_current_platform().value
        assert 'snapshots_available' in status
    
    @pytest.mark.asyncio
    async def test_callback_registration(self, manager):
        """Test emergency callback registration."""
        called = False
        
        async def callback(report):
            nonlocal called
            called = True
        
        manager.register_emergency_callback(callback)
        await manager.emergency_revert()
        
        assert called


class TestEmergencyRevertReport:
    """Test emergency revert report."""
    
    def test_report_creation(self):
        """Test creating a report."""
        report = EmergencyRevertReport()
        
        assert report.trigger_detected is False
        assert report.shutdown_complete is False
        assert report.restoration_operations == []
    
    def test_report_json(self):
        """Test report JSON serialization."""
        report = EmergencyRevertReport(
            trigger_detected=True,
            shutdown_complete=True,
            shutdown_time=1.5,
            total_restoration_time=2.0,
            errors=["Test error"]
        )
        
        json_str = report.to_json()
        data = json.loads(json_str)
        
        assert data['trigger_detected'] is True
        assert data['shutdown_complete'] is True
        assert data['shutdown_time'] == 1.5
        assert data['total_restoration_time'] == 2.0
        assert data['errors'] == ["Test error"]


class TestTriggerPatternVariations:
    """Test various trigger phrase patterns."""
    
    @pytest.mark.parametrize("text,should_match", [
        ("arthur gamboa", True),
        ("ARTHUR GAMBOA", True),
        ("Arthur Gamboa", True),
        ("ArThUr GaMbOa", True),
        ("arthur    gamboa", True),
        ("arthur\tgamboa", True),
        ("arthur\ngamboa", True),
        ("  arthur gamboa  ", True),
        ("help arthur gamboa now", True),
        ("ARTHUR   GAMBOA", True),
        ("arthur", False),
        ("gamboa", False),
        ("arthurgamboa", False),
        ("arthur gameboa", False),
        ("arthur gabmoa", False),
        ("", False),
        ("   ", False),
    ])
    def test_pattern_matching(self, text, should_match):
        """Test pattern matching for various inputs."""
        detector = create_trigger_detector()
        match = detector.check_text(text)
        
        if should_match:
            assert match is not None, f"Expected match for: '{text}'"
        else:
            assert match is None, f"Expected no match for: '{text}'"


class TestRestoreOperation:
    """Test restore operation tracking."""
    
    def test_restore_operation_creation(self):
        """Test creating a restore operation."""
        op = RestoreOperation(
            name="test_op",
            description="Test operation",
            result=RestoreResult.SUCCESS,
            details={'key': 'value'}
        )
        
        assert op.name == "test_op"
        assert op.result == RestoreResult.SUCCESS
    
    def test_restore_operation_to_dict(self):
        """Test restore operation serialization."""
        op = RestoreOperation(
            name="test_op",
            description="Test operation",
            result=RestoreResult.FAILED,
            error="Test error",
            details={'key': 'value'}
        )
        
        data = op.to_dict()
        
        assert data['name'] == "test_op"
        assert data['result'] == "failed"
        assert data['error'] == "Test error"
        assert data['details'] == {'key': 'value'}


if __name__ == '__main__':
    pytest.main([__file__, '-v'])