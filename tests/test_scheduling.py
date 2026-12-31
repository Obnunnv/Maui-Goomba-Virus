"""
Tests for scheduling engine.
"""
from __future__ import annotations
import pytest
import asyncio
from unittest.mock import AsyncMock, MagicMock
from datetime import datetime

from src.core.types import (
    TimingConfig, Destination, DestinationType, InteractionMethod,
    ApplicationCapability, ActionStatus, AutomationAction, ImageInfo
)
from src.scheduling.engine import SchedulingEngine, SchedulerState, ActionExecutor
from src.registry.destination_registry import DestinationRegistry


class MockProvider:
    """Mock destination provider."""
    def __init__(self):
        self.destination_type = DestinationType.CLIPBOARD
    
    async def execute(self, destination, image, method):
        action = AutomationAction(
            destination=destination,
            method=method,
            image=image,
            status=ActionStatus.SUCCESS
        )
        return action


@pytest.fixture
def timing_config():
    return TimingConfig(
        min_delay=0.01,
        normal_min=0.01,
        normal_max=0.02,
        long_min=0.1,
        long_max=0.2,
        long_probability=0.0,
        jitter=0.0,
        randomize=False
    )


@pytest.fixture
def registry():
    reg = DestinationRegistry({'discovery': {'cache_enabled': False}})
    dest = Destination(
        id="test_dest",
        name="Test Destination",
        type=DestinationType.CLIPBOARD,
        capabilities={ApplicationCapability.IMAGE_PASTE},
        preferred_methods=[InteractionMethod.CLIPBOARD_PASTE],
        confidence=1.0
    )
    reg.register(dest)
    return reg


@pytest.fixture
def image():
    return ImageInfo(
        path="/tmp/test.png",
        format="png",
        size_bytes=1000,
        width=100,
        height=100,
        mime_type="image/png",
        data_url="data:image/png;base64,test"
    )


@pytest.fixture
def executor(registry):
    provider = MockProvider()
    config = {'core': {}, 'scheduling': {'pause_on_user_activity': False}}
    return ActionExecutor([provider], registry, config)


class TestSchedulingEngine:
    """Test SchedulingEngine."""
    
    @pytest.mark.asyncio
    async def test_start_stop(self, timing_config, registry, executor, image):
        config = {'core': {}, 'scheduling': {'pause_on_user_activity': False}}
        engine = SchedulingEngine(timing_config, registry, executor.execute, config)
        engine.set_current_image(image)
        
        assert engine.state == SchedulerState.STOPPED
        
        await engine.start()
        assert engine.state == SchedulerState.RUNNING
        
        await asyncio.sleep(0.05)  # Let it run a bit
        
        await engine.stop()
        assert engine.state == SchedulerState.STOPPED
    
    @pytest.mark.asyncio
    async def test_pause_resume(self, timing_config, registry, executor, image):
        config = {'core': {}, 'scheduling': {'pause_on_user_activity': False}}
        engine = SchedulingEngine(timing_config, registry, executor.execute, config)
        engine.set_current_image(image)
        
        await engine.start()
        assert engine.state == SchedulerState.RUNNING
        
        await engine.pause()
        assert engine.state == SchedulerState.PAUSED
        
        await engine.resume()
        assert engine.state == SchedulerState.RUNNING
        
        await engine.stop()
    
    @pytest.mark.asyncio
    async def test_max_actions(self, timing_config, registry, executor, image):
        config = {'core': {'max_actions_per_session': 3}, 'scheduling': {'pause_on_user_activity': False}}
        engine = SchedulingEngine(timing_config, registry, executor.execute, config)
        engine.set_current_image(image)
        
        await engine.start()
        
        # Wait for actions to complete
        while engine._actions_this_session < 3:
            await asyncio.sleep(0.01)
        
        await asyncio.sleep(0.05)
        await engine.stop()
        
        assert engine._actions_this_session == 3
    
    @pytest.mark.asyncio
    async def test_action_execution(self, timing_config, registry, executor, image):
        config = {'core': {}, 'scheduling': {'pause_on_user_activity': False}}
        engine = SchedulingEngine(timing_config, registry, executor.execute, config)
        engine.set_current_image(image)
        
        await engine.start()
        await asyncio.sleep(0.05)
        await engine.stop()
        
        # Check history
        actions = engine.get_recent_actions()
        assert len(actions) > 0
        assert actions[0].action.status == ActionStatus.SUCCESS
    
    @pytest.mark.asyncio
    async def test_session_stats(self, timing_config, registry, executor, image):
        config = {'core': {}, 'scheduling': {'pause_on_user_activity': False}}
        engine = SchedulingEngine(timing_config, registry, executor.execute, config)
        engine.set_current_image(image)
        
        await engine.start()
        await asyncio.sleep(0.05)
        await engine.stop()
        
        stats = engine.get_session_stats()
        assert stats['actions_executed'] > 0
        assert stats['success_rate'] == 1.0


class TestActionExecutor:
    """Test ActionExecutor."""
    
    @pytest.mark.asyncio
    async def test_dry_run(self, registry, image):
        provider = MockProvider()
        executor = ActionExecutor([provider], registry, {'core': {'dry_run': True}})
        
        dest = registry.get_all()[0]
        action = await executor.execute(dest, InteractionMethod.CLIPBOARD_PASTE, image)
        
        assert action.status == ActionStatus.SUCCESS
        assert action.metadata.get('dry_run') is True
    
    @pytest.mark.asyncio
    async def test_normal_execution(self, registry, image):
        provider = MockProvider()
        executor = ActionExecutor([provider], registry, {'core': {'dry_run': False}})
        
        dest = registry.get_all()[0]
        action = await executor.execute(dest, InteractionMethod.CLIPBOARD_PASTE, image)
        
        assert action.status == ActionStatus.SUCCESS
    
    @pytest.mark.asyncio
    async def test_no_provider(self, registry, image):
        executor = ActionExecutor([], registry, {})
        
        dest = Destination(
            id="unknown",
            name="Unknown",
            type=DestinationType.CUSTOM,
            capabilities=set(),
            preferred_methods=[]
        )
        
        action = await executor.execute(dest, InteractionMethod.CUSTOM, image)
        
        assert action.status == ActionStatus.FAILED
        assert 'No provider' in action.error


if __name__ == '__main__':
    pytest.main([__file__, '-v'])