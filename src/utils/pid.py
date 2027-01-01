"""
PID file management for MGV daemon mode.
"""
from __future__ import annotations

import os
import signal
import time
from pathlib import Path

from ..utils.logging import get_logger

logger = get_logger(__name__)

PID_DIR = Path.home() / '.local' / 'share' / 'mgv'
PID_FILE = PID_DIR / 'mgv.pid'


def ensure_pid_dir() -> None:
    """Ensure PID directory exists."""
    PID_DIR.mkdir(parents=True, exist_ok=True)


def write_pid(pid: int) -> None:
    """Write PID to file."""
    ensure_pid_dir()
    PID_FILE.write_text(str(pid))


def read_pid() -> int | None:
    """Read PID from file. Returns None if not found or invalid."""
    if not PID_FILE.exists():
        return None
    try:
        content = PID_FILE.read_text().strip()
        if not content:
            return None
        return int(content)
    except (ValueError, OSError):
        return None


def remove_pid() -> None:
    """Remove PID file."""
    try:
        PID_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def is_running(pid: int) -> bool:
    """Check if process with given PID is running."""
    try:
        os.kill(pid, 0)  # Signal 0 just checks existence
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # Process exists but we can't signal it
        return True
    except OSError:
        return False


def get_running_pid() -> int | None:
    """Get PID if MGV is running, None otherwise."""
    pid = read_pid()
    if pid is None:
        return None
    if is_running(pid):
        return pid
    # Stale PID file
    remove_pid()
    return None


def stop_process(pid: int, force: bool = False) -> bool:
    """Stop process gracefully, then force if needed."""
    if not is_running(pid):
        return True

    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except PermissionError:
        logger.warning(f"Permission denied stopping PID {pid}")
        return False

    # Wait for graceful shutdown
    for _ in range(10):
        time.sleep(0.5)
        if not is_running(pid):
            return True

    if force:
        try:
            os.kill(pid, signal.SIGKILL)
            time.sleep(0.5)
            return not is_running(pid)
        except ProcessLookupError:
            return True
        except PermissionError:
            return False

    return not is_running(pid)
