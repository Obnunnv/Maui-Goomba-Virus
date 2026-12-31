"""
Destination registry for Relentless Image Persistence Automation.
"""
from __future__ import annotations
import json
import asyncio
import threading
from pathlib import Path
from typing import List, Dict, Any, Optional, Set
from datetime import datetime
from dataclasses import dataclass, field, asdict

from ..core.types import Destination, DestinationType, InteractionMethod, ApplicationCapability
from ..utils.logging import get_logger


logger = get_logger(__name__)


@dataclass
class DestinationStats:
    """Statistics for a destination."""
    destination_id: str
    total_attempts: int = 0
    successful_attempts: int = 0
    failed_attempts: int = 0
    last_used: Optional[datetime] = None
    last_success: Optional[datetime] = None
    last_failure: Optional[datetime] = None
    consecutive_failures: int = 0
    average_duration: float = 0.0
    methods_tried: Dict[str, int] = field(default_factory=dict)
    methods_succeeded: Dict[str, int] = field(default_factory=dict)
    
    @property
    def success_rate(self) -> float:
        if self.total_attempts == 0:
            return 0.0
        return self.successful_attempts / self.total_attempts
    
    @property
    def is_reliable(self) -> bool:
        return self.success_rate > 0.5 and self.total_attempts >= 3
    
    def record_attempt(self, method: InteractionMethod, success: bool, duration: float) -> None:
        """Record an attempt."""
        self.total_attempts += 1
        self.last_used = datetime.now()
        
        method_key = method.value
        self.methods_tried[method_key] = self.methods_tried.get(method_key, 0) + 1
        
        if success:
            self.successful_attempts += 1
            self.last_success = datetime.now()
            self.consecutive_failures = 0
            self.methods_succeeded[method_key] = self.methods_succeeded.get(method_key, 0) + 1
        else:
            self.failed_attempts += 1
            self.last_failure = datetime.now()
            self.consecutive_failures += 1
        
        # Update average duration
        self.average_duration = (
            (self.average_duration * (self.total_attempts - 1) + duration) / self.total_attempts
        )
    
    def get_best_method(self) -> Optional[InteractionMethod]:
        """Get the most successful method for this destination."""
        if not self.methods_succeeded:
            return None
        
        best_method = max(self.methods_succeeded.items(), key=lambda x: x[1])[0]
        return InteractionMethod(best_method)


class DestinationRegistry:
    """Registry for managing discovered destinations."""
    
    def __init__(self, config: Dict[str, Any]):
        self._config = config
        self._destinations: Dict[str, Destination] = {}
        self._stats: Dict[str, DestinationStats] = {}
        self._lock = threading.RLock()
        self._cache_path = Path(config.get('discovery', {}).get('cache_path', 
            '~/.local/share/relentless-image-persistence/discovered_apps.json')).expanduser()
        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
    
    def register(self, destination: Destination) -> None:
        """Register a destination."""
        with self._lock:
            self._destinations[destination.id] = destination
            if destination.id not in self._stats:
                self._stats[destination.id] = DestinationStats(destination_id=destination.id)
            logger.debug(f"Registered destination: {destination.name} ({destination.id})")
    
    def unregister(self, destination_id: str) -> bool:
        """Unregister a destination."""
        with self._lock:
            if destination_id in self._destinations:
                del self._destinations[destination_id]
                logger.debug(f"Unregistered destination: {destination_id}")
                return True
            return False
    
    def get(self, destination_id: str) -> Optional[Destination]:
        """Get a destination by ID."""
        with self._lock:
            return self._destinations.get(destination_id)
    
    def get_all(self, enabled_only: bool = True) -> List[Destination]:
        """Get all destinations."""
        with self._lock:
            dests = list(self._destinations.values())
            if enabled_only:
                dests = [d for d in dests if d.enabled and not d.excluded]
            return dests
    
    def get_by_type(self, dest_type: DestinationType, enabled_only: bool = True) -> List[Destination]:
        """Get destinations by type."""
        with self._lock:
            dests = [d for d in self._destinations.values() if d.type == dest_type]
            if enabled_only:
                dests = [d for d in dests if d.enabled and not d.excluded]
            return dests
    
    def get_enabled_destinations(self) -> List[Destination]:
        """Get all enabled, non-excluded destinations."""
        return self.get_all(enabled_only=True)
    
    def record_result(self, destination_id: str, method: InteractionMethod, success: bool, duration: float) -> None:
        """Record the result of an action."""
        with self._lock:
            if destination_id in self._stats:
                self._stats[destination_id].record_attempt(method, success, duration)
                
                # Update destination stats
                if destination_id in self._destinations:
                    dest = self._destinations[destination_id]
                    if success:
                        dest.success_count += 1
                        dest.last_success = datetime.now()
                    else:
                        dest.failure_count += 1
                    dest.last_attempt = datetime.now()
    
    def get_stats(self, destination_id: str) -> Optional[DestinationStats]:
        """Get statistics for a destination."""
        with self._lock:
            return self._stats.get(destination_id)
    
    def get_all_stats(self) -> Dict[str, DestinationStats]:
        """Get all statistics."""
        with self._lock:
            return dict(self._stats)
    
    def select_destination(
        self,
        exclude_types: Optional[Set[DestinationType]] = None,
        exclude_ids: Optional[Set[str]] = None,
        prefer_reliable: bool = True,
        min_confidence: float = 0.0
    ) -> Optional[Destination]:
        """Select a destination intelligently."""
        with self._lock:
            candidates = self.get_enabled_destinations()
            
            # Filter
            if exclude_types:
                candidates = [d for d in candidates if d.type not in exclude_types]
            if exclude_ids:
                candidates = [d for d in candidates if d.id not in exclude_ids]
            if min_confidence > 0:
                candidates = [d for d in candidates if d.confidence >= min_confidence]
            
            if not candidates:
                return None
            
            if prefer_reliable:
                # Score destinations based on reliability and recency
                scored = []
                for dest in candidates:
                    stats = self._stats.get(dest.id)
                    score = dest.confidence
                    
                    if stats:
                        # Boost score for reliable destinations
                        if stats.is_reliable:
                            score += 0.2
                        # Penalize consecutive failures
                        score -= stats.consecutive_failures * 0.1
                        # Boost for recent success
                        if stats.last_success:
                            age = (datetime.now() - stats.last_success).total_seconds()
                            if age < 300:  # 5 minutes
                                score += 0.1
                    
                    # Penalize recently used destinations to encourage variety
                    if dest.last_attempt:
                        age = (datetime.now() - dest.last_attempt).total_seconds()
                        if age < 60:  # 1 minute
                            score -= 0.3
                        elif age < 300:  # 5 minutes
                            score -= 0.1
                    
                    scored.append((score, dest))
                
                # Sort by score descending
                scored.sort(key=lambda x: x[0], reverse=True)
                
                # Add some randomness to top choices
                import random
                top_choices = [d for s, d in scored[:5] if s > 0]
                if top_choices:
                    return random.choice(top_choices)
            
            # Fallback: random selection
            import random
            return random.choice(candidates)
    
    def exclude_destination(self, destination_id: str, reason: str = "") -> bool:
        """Exclude a destination."""
        with self._lock:
            if destination_id in self._destinations:
                self._destinations[destination_id].excluded = True
                self._destinations[destination_id].metadata['exclusion_reason'] = reason
                logger.info(f"Excluded destination: {destination_id} ({reason})")
                return True
            return False
    
    def enable_destination(self, destination_id: str) -> bool:
        """Enable a destination."""
        with self._lock:
            if destination_id in self._destinations:
                self._destinations[destination_id].enabled = True
                self._destinations[destination_id].excluded = False
                return True
            return False
    
    def disable_destination(self, destination_id: str) -> bool:
        """Disable a destination."""
        with self._lock:
            if destination_id in self._destinations:
                self._destinations[destination_id].enabled = False
                return True
            return False
    
    def save_cache(self) -> bool:
        """Save registry to cache file."""
        with self._lock:
            try:
                data = {
                    'destinations': {},
                    'stats': {},
                    'saved_at': datetime.now().isoformat()
                }
                
                for dest_id, dest in self._destinations.items():
                    data['destinations'][dest_id] = {
                        'id': dest.id,
                        'name': dest.name,
                        'type': dest.type.value,
                        'application_name': dest.application_name,
                        'window_title': dest.window_title,
                        'process_id': dest.process_id,
                        'window_id': dest.window_id,
                        'capabilities': [c.value for c in dest.capabilities],
                        'preferred_methods': [m.value for m in dest.preferred_methods],
                        'confidence': dest.confidence,
                        'enabled': dest.enabled,
                        'excluded': dest.excluded,
                        'metadata': dest.metadata,
                    }
                
                for stats_id, stats in self._stats.items():
                    data['stats'][stats_id] = {
                        'destination_id': stats.destination_id,
                        'total_attempts': stats.total_attempts,
                        'successful_attempts': stats.successful_attempts,
                        'failed_attempts': stats.failed_attempts,
                        'last_used': stats.last_used.isoformat() if stats.last_used else None,
                        'last_success': stats.last_success.isoformat() if stats.last_success else None,
                        'last_failure': stats.last_failure.isoformat() if stats.last_failure else None,
                        'consecutive_failures': stats.consecutive_failures,
                        'average_duration': stats.average_duration,
                        'methods_tried': stats.methods_tried,
                        'methods_succeeded': stats.methods_succeeded,
                    }
                
                with open(self._cache_path, 'w') as f:
                    json.dump(data, f, indent=2)
                
                logger.debug(f"Saved registry cache to {self._cache_path}")
                return True
            except Exception as e:
                logger.error(f"Failed to save registry cache: {e}")
                return False
    
    def load_cache(self) -> bool:
        """Load registry from cache file."""
        with self._lock:
            if not self._cache_path.exists():
                return False
            
            try:
                with open(self._cache_path, 'r') as f:
                    data = json.load(f)
                
                # Load destinations
                for dest_id, dest_data in data.get('destinations', {}).items():
                    dest = Destination(
                        id=dest_data['id'],
                        name=dest_data['name'],
                        type=DestinationType(dest_data['type']),
                        application_name=dest_data['application_name'],
                        window_title=dest_data['window_title'],
                        process_id=dest_data.get('process_id'),
                        window_id=dest_data.get('window_id'),
                        capabilities={ApplicationCapability(c) for c in dest_data.get('capabilities', [])},
                        preferred_methods=[InteractionMethod(m) for m in dest_data.get('preferred_methods', [])],
                        confidence=dest_data.get('confidence', 0.5),
                        enabled=dest_data.get('enabled', True),
                        excluded=dest_data.get('excluded', False),
                        metadata=dest_data.get('metadata', {}),
                    )
                    self._destinations[dest_id] = dest
                
                # Load stats
                for stats_id, stats_data in data.get('stats', {}).items():
                    stats = DestinationStats(
                        destination_id=stats_data['destination_id'],
                        total_attempts=stats_data.get('total_attempts', 0),
                        successful_attempts=stats_data.get('successful_attempts', 0),
                        failed_attempts=stats_data.get('failed_attempts', 0),
                        consecutive_failures=stats_data.get('consecutive_failures', 0),
                        average_duration=stats_data.get('average_duration', 0.0),
                        methods_tried=stats_data.get('methods_tried', {}),
                        methods_succeeded=stats_data.get('methods_succeeded', {}),
                    )
                    if stats_data.get('last_used'):
                        stats.last_used = datetime.fromisoformat(stats_data['last_used'])
                    if stats_data.get('last_success'):
                        stats.last_success = datetime.fromisoformat(stats_data['last_success'])
                    if stats_data.get('last_failure'):
                        stats.last_failure = datetime.fromisoformat(stats_data['last_failure'])
                    self._stats[stats_id] = stats
                
                logger.info(f"Loaded registry cache from {self._cache_path} ({len(self._destinations)} destinations)")
                return True
            except Exception as e:
                logger.error(f"Failed to load registry cache: {e}")
                return False
    
    def clear_cache(self) -> bool:
        """Clear the cache file."""
        try:
            if self._cache_path.exists():
                self._cache_path.unlink()
            self._destinations.clear()
            self._stats.clear()
            return True
        except Exception as e:
            logger.error(f"Failed to clear cache: {e}")
            return False
    
    def get_summary(self) -> Dict[str, Any]:
        """Get registry summary."""
        with self._lock:
            by_type = {}
            for dest in self._destinations.values():
                t = dest.type.value
                if t not in by_type:
                    by_type[t] = {'total': 0, 'enabled': 0, 'excluded': 0}
                by_type[t]['total'] += 1
                if dest.enabled:
                    by_type[t]['enabled'] += 1
                if dest.excluded:
                    by_type[t]['excluded'] += 1
            
            return {
                'total_destinations': len(self._destinations),
                'enabled_destinations': len(self.get_enabled_destinations()),
                'by_type': by_type,
                'total_stats': len(self._stats),
            }


class DestinationDiscovery:
    """Coordinates destination discovery across providers."""
    
    def __init__(self, providers, registry: DestinationRegistry, config: Dict[str, Any]):
        self._providers = providers
        self._registry = registry
        self._config = config
        self._discovery_task: Optional[asyncio.Task] = None
        self._running = False
    
    async def discover_all(self) -> int:
        """Discover destinations from all providers."""
        total_discovered = 0
        
        for provider in self._providers:
            try:
                destinations = await provider.discover()
                for dest in destinations:
                    # Check if already registered
                    existing = self._registry.get(dest.id)
                    if existing:
                        # Update existing
                        existing.last_attempt = datetime.now()
                    else:
                        self._registry.register(dest)
                        total_discovered += 1
            except Exception as e:
                logger.error(f"Discovery failed for {provider.destination_type.value}: {e}")
        
        logger.info(f"Discovered {total_discovered} new destinations")
        return total_discovered
    
    async def start_periodic_discovery(self) -> None:
        """Start periodic discovery."""
        if self._running:
            return
        
        self._running = True
        interval = self._config.get('discovery', {}).get('scan_interval', 300)
        
        async def discovery_loop():
            while self._running:
                await asyncio.sleep(interval)
                if self._running:
                    await self.discover_all()
        
        self._discovery_task = asyncio.create_task(discovery_loop())
        logger.info(f"Started periodic discovery (interval: {interval}s)")
    
    async def stop_periodic_discovery(self) -> None:
        """Stop periodic discovery."""
        self._running = False
        if self._discovery_task:
            self._discovery_task.cancel()
            try:
                await self._discovery_task
            except asyncio.CancelledError:
                pass
        logger.info("Stopped periodic discovery")
    
    async def test_all_destinations(self, image: Any) -> Dict[str, bool]:
        """Test all destinations with an image."""
        results = {}
        for provider in self._providers:
            for dest in self._registry.get_by_type(provider.destination_type):
                try:
                    result = await provider.test_destination(dest, image)
                    results[dest.id] = result
                except Exception as e:
                    logger.debug(f"Test failed for {dest.id}: {e}")
                    results[dest.id] = False
        return results