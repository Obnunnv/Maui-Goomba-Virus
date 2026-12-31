"""
Destination registry for Relentless Image Persistence Automation.
"""
from __future__ import annotations

import asyncio
import json
import random
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

from ..core.types import ApplicationCapability, Destination, DestinationType, InteractionMethod
from ..utils.logging import get_logger

logger = get_logger(__name__)


@dataclass
class DestinationStats:
    """Statistics for a destination."""
    destination_id: str
    total_attempts: int = 0
    successful_attempts: int = 0
    failed_attempts: int = 0
    last_used: datetime | None = None
    last_success: datetime | None = None
    last_failure: datetime | None = None
    consecutive_failures: int = 0
    average_duration: float = 0.0
    methods_tried: dict[str, int] = field(default_factory=dict)
    methods_succeeded: dict[str, int] = field(default_factory=dict)
    cooldown_until: datetime | None = None

    @property
    def success_rate(self) -> float:
        if self.total_attempts == 0:
            return 0.0
        return self.successful_attempts / self.total_attempts

    @property
    def is_reliable(self) -> bool:
        return self.success_rate > 0.5 and self.total_attempts >= 3

    @property
    def in_cooldown(self) -> bool:
        """True while this destination is cooling down after failures."""
        return self.cooldown_until is not None and datetime.now() < self.cooldown_until

    def record_attempt(
        self,
        method: InteractionMethod,
        success: bool,
        duration: float,
        failure_threshold: int = 5,
        cooldown_base: float = 60.0,
        cooldown_cap: float = 1800.0,
    ) -> None:
        """Record an attempt and manage the failure cooldown."""
        self.total_attempts += 1
        self.last_used = datetime.now()

        method_key = method.value
        self.methods_tried[method_key] = self.methods_tried.get(method_key, 0) + 1

        if success:
            self.successful_attempts += 1
            self.last_success = datetime.now()
            self.consecutive_failures = 0
            self.cooldown_until = None
            self.methods_succeeded[method_key] = self.methods_succeeded.get(method_key, 0) + 1
        else:
            self.failed_attempts += 1
            self.last_failure = datetime.now()
            self.consecutive_failures += 1
            # Exponential cooldown once the threshold is exceeded, capped so
            # a dead destination is re-probed occasionally but never hot-looped.
            if failure_threshold > 0 and self.consecutive_failures >= failure_threshold:
                over = self.consecutive_failures - failure_threshold
                seconds = min(cooldown_base * (2 ** over), cooldown_cap)
                self.cooldown_until = datetime.now() + timedelta(seconds=seconds)

        # Update average duration
        self.average_duration = (
            (self.average_duration * (self.total_attempts - 1) + duration) / self.total_attempts
        )

    def get_best_method(self) -> InteractionMethod | None:
        """Get the most successful method for this destination."""
        if not self.methods_succeeded:
            return None

        best_method = max(self.methods_succeeded.items(), key=lambda x: x[1])[0]
        try:
            return InteractionMethod(best_method)
        except ValueError:
            return None


class DestinationRegistry:
    """Registry for managing discovered destinations."""

    def __init__(self, config: dict[str, Any]):
        self._config = config
        self._destinations: dict[str, Destination] = {}
        self._stats: dict[str, DestinationStats] = {}
        self._lock = threading.RLock()
        self._cache_path = Path(config.get('discovery', {}).get('cache_path',
            '~/.local/share/relentless-image-persistence/discovered_apps.json')).expanduser()
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning(f"Cannot create cache directory {self._cache_path.parent}: {exc}")
        scheduling = config.get('scheduling', {})
        self._failure_threshold = int(scheduling.get('max_consecutive_failures', 5))
        self._cooldown_base = float(scheduling.get('cooldown_base_seconds', 60.0))
        self._cooldown_cap = float(scheduling.get('cooldown_cap_seconds', 1800.0))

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

    def get(self, destination_id: str) -> Destination | None:
        """Get a destination by ID."""
        with self._lock:
            return self._destinations.get(destination_id)

    def get_all(self, enabled_only: bool = True) -> list[Destination]:
        """Get all destinations."""
        with self._lock:
            dests = list(self._destinations.values())
            if enabled_only:
                dests = [d for d in dests if d.enabled and not d.excluded]
            return dests

    def get_by_type(self, dest_type: DestinationType, enabled_only: bool = True) -> list[Destination]:
        """Get destinations by type."""
        with self._lock:
            dests = [d for d in self._destinations.values() if d.type == dest_type]
            if enabled_only:
                dests = [d for d in dests if d.enabled and not d.excluded]
            return dests

    def get_enabled_destinations(self) -> list[Destination]:
        """Get all enabled, non-excluded destinations."""
        return self.get_all(enabled_only=True)

    def record_result(self, destination_id: str, method: InteractionMethod, success: bool, duration: float) -> None:
        """Record the result of an action."""
        with self._lock:
            if destination_id in self._stats:
                self._stats[destination_id].record_attempt(
                    method,
                    success,
                    duration,
                    failure_threshold=self._failure_threshold,
                    cooldown_base=self._cooldown_base,
                    cooldown_cap=self._cooldown_cap,
                )

                # Update destination stats
                if destination_id in self._destinations:
                    dest = self._destinations[destination_id]
                    if success:
                        dest.success_count += 1
                        dest.last_success = datetime.now()
                    else:
                        dest.failure_count += 1
                    dest.last_attempt = datetime.now()

    def get_stats(self, destination_id: str) -> DestinationStats | None:
        """Get statistics for a destination."""
        with self._lock:
            return self._stats.get(destination_id)

    def get_all_stats(self) -> dict[str, DestinationStats]:
        """Get all statistics."""
        with self._lock:
            return dict(self._stats)

    def select_destination(
        self,
        exclude_types: set[DestinationType] | None = None,
        exclude_ids: set[str] | None = None,
        prefer_reliable: bool = True,
        min_confidence: float = 0.0
    ) -> Destination | None:
        """Select a destination intelligently.

        Destinations in a failure cooldown are skipped when other candidates
        exist; if every candidate is cooling down the least-recently-failed
        one is returned so progress is never permanently blocked.
        """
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

            # Skip destinations in failure cooldown when alternatives exist.
            active = [
                d for d in candidates
                if not (self._stats.get(d.id) and self._stats[d.id].in_cooldown)
            ]
            if not active:
                # Everything is cooling down: pick the one whose cooldown ends soonest.
                def cooldown_key(d: Destination) -> datetime:
                    stats = self._stats.get(d.id)
                    if stats is not None and stats.cooldown_until is not None:
                        return stats.cooldown_until
                    return datetime.max

                active = sorted(candidates, key=cooldown_key)[:1]

            if prefer_reliable:
                # Score destinations based on reliability and recency
                scored = []
                for dest in active:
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
                top_choices = [d for s, d in scored[:5] if s > 0]
                if top_choices:
                    return random.choice(top_choices)

            # Fallback: random selection
            return random.choice(active)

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
                destinations_out: dict[str, Any] = {}
                stats_out: dict[str, Any] = {}
                data: dict[str, Any] = {
                    'destinations': destinations_out,
                    'stats': stats_out,
                    'saved_at': datetime.now().isoformat()
                }

                for dest_id, dest in self._destinations.items():
                    destinations_out[dest_id] = {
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
                    stats_out[stats_id] = {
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
                        'cooldown_until': stats.cooldown_until.isoformat() if stats.cooldown_until else None,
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
                with open(self._cache_path) as f:
                    data = json.load(f)

                # Load destinations (skip individual corrupt entries)
                for dest_id, dest_data in data.get('destinations', {}).items():
                    try:
                        dest = Destination(
                            id=dest_data['id'],
                            name=dest_data.get('name', ''),
                            type=DestinationType(dest_data['type']),
                            application_name=dest_data.get('application_name', ''),
                            window_title=dest_data.get('window_title', ''),
                            process_id=dest_data.get('process_id'),
                            window_id=dest_data.get('window_id'),
                            capabilities={
                                ApplicationCapability(c)
                                for c in dest_data.get('capabilities', [])
                                if self._valid_enum(ApplicationCapability, c)
                            },
                            preferred_methods=[
                                InteractionMethod(m)
                                for m in dest_data.get('preferred_methods', [])
                                if self._valid_enum(InteractionMethod, m)
                            ],
                            confidence=dest_data.get('confidence', 0.5),
                            enabled=dest_data.get('enabled', True),
                            excluded=dest_data.get('excluded', False),
                            metadata=dest_data.get('metadata', {}) or {},
                        )
                        self._destinations[dest_id] = dest
                    except (KeyError, ValueError) as exc:
                        logger.warning(f"Skipping corrupt cached destination {dest_id}: {exc}")

                # Load stats
                for stats_id, stats_data in data.get('stats', {}).items():
                    stats = DestinationStats(
                        destination_id=stats_data.get('destination_id', stats_id),
                        total_attempts=stats_data.get('total_attempts', 0),
                        successful_attempts=stats_data.get('successful_attempts', 0),
                        failed_attempts=stats_data.get('failed_attempts', 0),
                        consecutive_failures=stats_data.get('consecutive_failures', 0),
                        average_duration=stats_data.get('average_duration', 0.0),
                        methods_tried=stats_data.get('methods_tried', {}) or {},
                        methods_succeeded=stats_data.get('methods_succeeded', {}) or {},
                    )
                    for attr, key in (
                        ('last_used', 'last_used'),
                        ('last_success', 'last_success'),
                        ('last_failure', 'last_failure'),
                        ('cooldown_until', 'cooldown_until'),
                    ):
                        value = stats_data.get(key)
                        if value:
                            try:
                                setattr(stats, attr, datetime.fromisoformat(value))
                            except (ValueError, TypeError):
                                pass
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

    def prune_stale(self, live_ids: set[str], dest_types: set[DestinationType]) -> list[str]:
        """Remove dynamic destinations that were not seen in the latest discovery.

        Only destinations of the given types that are marked dynamic
        (metadata['dynamic'] is True) and whose id is not in ``live_ids``
        are removed. Static destinations (clipboard, file system, etc.) are
        never pruned. Returns the list of removed ids.
        """
        removed: list[str] = []
        with self._lock:
            for dest_id, dest in list(self._destinations.items()):
                if dest.type in dest_types and dest.metadata.get('dynamic') and dest_id not in live_ids:
                    del self._destinations[dest_id]
                    self._stats.pop(dest_id, None)
                    removed.append(dest_id)
            if removed:
                logger.debug(f"Pruned {len(removed)} stale destinations")
        return removed

    def mark_seen(self, destination_id: str) -> None:
        """Update the last-seen timestamp for a destination without touching attempt stats."""
        with self._lock:
            dest = self._destinations.get(destination_id)
            if dest is not None:
                dest.metadata['last_seen'] = datetime.now().isoformat()

    @staticmethod
    def _valid_enum(enum_cls, value: str) -> bool:
        """Check whether a string is a valid enum value."""
        try:
            enum_cls(value)
            return True
        except ValueError:
            return False

    def get_summary(self) -> dict[str, Any]:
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

    def __init__(self, providers, registry: DestinationRegistry, config: dict[str, Any]):
        self._providers = providers
        self._registry = registry
        self._config = config
        self._discovery_task: asyncio.Task | None = None
        self._running = False

    # Providers whose destinations are dynamic (windows/tabs come and go).
    DYNAMIC_TYPES: ClassVar[set] = {DestinationType.APPLICATION, DestinationType.BROWSER}

    async def discover_all(self) -> int:
        """Discover destinations from all providers.

        Existing destinations are refreshed (last_seen) instead of having
        their attempt stats polluted, and dynamic destinations that no
        longer exist (closed windows/tabs) are pruned from the registry.
        """
        total_discovered = 0
        discovery_timeout = float(self._config.get('discovery', {}).get('scan_timeout', 30.0))

        for provider in self._providers:
            dest_type = provider.destination_type
            live_ids: set[str] = set()
            try:
                destinations = await asyncio.wait_for(provider.discover(), timeout=discovery_timeout)
                for dest in destinations:
                    live_ids.add(dest.id)
                    # Check if already registered
                    existing = self._registry.get(dest.id)
                    if existing:
                        # Refresh mutable fields without touching attempt stats.
                        existing.name = dest.name or existing.name
                        existing.window_title = dest.window_title or existing.window_title
                        existing.confidence = max(existing.confidence, dest.confidence)
                        self._registry.mark_seen(dest.id)
                    else:
                        self._registry.register(dest)
                        total_discovered += 1

                # Prune dynamic destinations of this type that vanished.
                if dest_type in self.DYNAMIC_TYPES:
                    self._registry.prune_stale(live_ids, {dest_type})
            except asyncio.TimeoutError:
                logger.error(f"Discovery timed out for {dest_type.value} after {discovery_timeout}s")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"Discovery failed for {dest_type.value}: {e}")

        logger.info(f"Discovered {total_discovered} new destinations")
        return total_discovered

    async def start_periodic_discovery(self) -> None:
        """Start periodic discovery."""
        if self._running:
            return

        self._running = True
        interval = self._config.get('discovery', {}).get('scan_interval', 300)
        if interval <= 0:
            logger.debug("Periodic discovery disabled (scan_interval <= 0)")
            return

        async def discovery_loop():
            # Stagger the first scan slightly so startup stays responsive.
            await asyncio.sleep(min(interval, 30))
            while self._running:
                try:
                    await self.discover_all()
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error(f"Periodic discovery error: {e}")
                # Sleep in small chunks so stop is responsive.
                for _ in range(int(interval * 2)):
                    if not self._running:
                        return
                    await asyncio.sleep(0.5)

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
            self._discovery_task = None
        logger.debug("Stopped periodic discovery")

    async def test_all_destinations(self, image: Any) -> dict[str, bool]:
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
