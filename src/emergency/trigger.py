"""
Emergency trigger phrase detection for Relentless Image Persistence.

The trigger phrase is "arthur gamboa" with:
- Case-insensitive matching
- Space-insensitive matching (any whitespace, multiple spaces, tabs, newlines)
- Normalized comparison
"""
from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from ..utils.logging import get_logger

logger = get_logger(__name__)

# The canonical trigger phrase (normalized)
TRIGGER_PHRASE = "arthurgamboa"

# Regex pattern that matches the trigger with flexible whitespace
# Matches: "arthur gamboa", "ARTHUR GAMBOA", "arthur    gamboa", "arthur\tgamboa", etc.
TRIGGER_PATTERN = re.compile(r'\barthur\s+gamboa\b', re.IGNORECASE)


@dataclass
class TriggerMatch:
    """Information about a trigger phrase match."""
    matched_text: str
    position: int
    timestamp: float


class TriggerDetector:
    """
    Detects the emergency trigger phrase in input text.

    Maintains a rolling buffer of recent input to detect the phrase
    across key boundaries and with varying spacing/capitalization.
    """

    def __init__(
        self,
        trigger_phrase: str = "arthur gamboa",
        buffer_size: int = 100,
        on_trigger: Callable[[TriggerMatch], Awaitable[None]] | None = None
    ):
        """
        Initialize trigger detector.

        Args:
            trigger_phrase: The phrase to detect (default: "arthur gamboa")
            buffer_size: Maximum characters to keep in buffer
            on_trigger: Async callback when trigger is detected
        """
        self._trigger_phrase = trigger_phrase.lower().replace(' ', '')
        self._buffer_size = buffer_size
        self._on_trigger = on_trigger
        self._buffer = ""
        self._triggered = False
        self._bg_tasks: set = set()

        # Precompile pattern for this trigger
        words = trigger_phrase.lower().split()
        if len(words) >= 2:
            pattern_str = r'\b' + r'\s+'.join(re.escape(w) for w in words) + r'\b'
            self._pattern = re.compile(pattern_str, re.IGNORECASE)
        else:
            self._pattern = re.compile(r'\b' + re.escape(trigger_phrase) + r'\b', re.IGNORECASE)

    def normalize(self, text: str) -> str:
        """Normalize text by removing all whitespace and lowercasing."""
        return re.sub(r'\s+', '', text).lower()

    def check_text(self, text: str) -> TriggerMatch | None:
        """
        Check if trigger phrase appears in text.

        Args:
            text: Text to search

        Returns:
            TriggerMatch if found, None otherwise
        """
        # Check with pattern (handles flexible whitespace)
        match = self._pattern.search(text)
        if match:
            return TriggerMatch(
                matched_text=match.group(),
                position=match.start(),
                timestamp=time.time()
            )
        return None

    def add_input(self, text: str) -> TriggerMatch | None:
        """
        Add input text to buffer and check for trigger.

        Args:
            text: New input text

        Returns:
            TriggerMatch if trigger detected, None otherwise
        """
        if self._triggered:
            return None

        self._buffer += text

        # Trim buffer to max size
        if len(self._buffer) > self._buffer_size:
            self._buffer = self._buffer[-self._buffer_size:]

        # Check for trigger
        match = self.check_text(self._buffer)
        if match:
            self._triggered = True
            logger.warning(f"EMERGENCY TRIGGER DETECTED: '{match.matched_text}'")

            # Clear buffer after detection
            self._buffer = ""

            if self._on_trigger:
                try:
                    coro = self._on_trigger(match)
                    if asyncio.iscoroutine(coro):
                        task: asyncio.Task = asyncio.create_task(coro)
                    else:
                        # Wrap awaitable in a coroutine
                        async def _wrapper() -> None:
                            await coro
                        task = asyncio.create_task(_wrapper())
                except RuntimeError:
                    # No running event loop - caller must handle the callback
                    # (e.g., by calling the callback directly in a sync context)
                    logger.debug("No running event loop for trigger callback")

            return match

        return None

    def reset(self) -> None:
        """Reset detector state."""
        self._buffer = ""
        self._triggered = False

    @property
    def is_triggered(self) -> bool:
        """Check if trigger has been activated."""
        return self._triggered


def create_trigger_detector(
    on_trigger: Callable[[TriggerMatch], Awaitable[None]] | None = None
) -> TriggerDetector:
    """Factory function to create a trigger detector with default settings."""
    return TriggerDetector(
        trigger_phrase="arthur gamboa",
        buffer_size=200,
        on_trigger=on_trigger
    )
