"""
Cancellation-safe subprocess helpers.

All external command execution in this project funnels through here so that:
- tasks can be cancelled (emergency stop) without leaving orphan processes,
- every command has a bounded runtime (no infinite hangs),
- output handling and error logging are consistent.
"""
from __future__ import annotations

import asyncio
import sys
from collections.abc import Sequence

from .logging import get_logger

logger = get_logger(__name__)

# Default per-command timeout in seconds.
DEFAULT_TIMEOUT = 30.0


class CommandTimeoutError(RuntimeError):
    """Raised when a command exceeds its timeout and has been killed."""

    def __init__(self, args: Sequence[str], timeout: float):
        self.args_spec = list(args)
        self.timeout = timeout
        super().__init__(f"Command timed out after {timeout}s: {args[0] if args else '?'}")


async def run_cmd(
    args: Sequence[str],
    input_data: bytes | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    capture_stdout: bool = True,
) -> tuple[int, bytes, bytes]:
    """Run a command asynchronously and return (returncode, stdout, stderr).

    The command is guaranteed to be terminated if the calling task is
    cancelled or the timeout expires, so emergency stop never leaks
    child processes.

    Args:
        args: Command and arguments (no shell).
        input_data: Optional bytes fed to stdin.
        timeout: Maximum seconds to wait for the command.
        capture_stdout: When False, stdout is sent to DEVNULL.

    Returns:
        Tuple of (returncode, stdout, stderr).

    Raises:
        CommandTimeoutError: when the command exceeded ``timeout`` (it has
            already been killed at that point).
    """
    if not args:
        return -1, b"", b""

    stdout_dest = asyncio.subprocess.PIPE if capture_stdout else asyncio.subprocess.DEVNULL
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE if input_data is not None else asyncio.subprocess.DEVNULL,
            stdout=stdout_dest,
            stderr=asyncio.subprocess.PIPE,
        )
    except (FileNotFoundError, PermissionError, OSError) as exc:
        logger.debug(f"Command not runnable {args[0]!r}: {exc}")
        return -1, b"", str(exc).encode()

    try:
        stdout, stderr = await asyncio.wait_for(
            proc.communicate(input=input_data), timeout=timeout
        )
        return proc.returncode if proc.returncode is not None else -1, stdout or b"", stderr or b""
    except asyncio.TimeoutError as timeout_exc:
        logger.warning(f"Command timed out after {timeout}s, killing: {args[0]}")
        await _kill(proc)
        raise CommandTimeoutError(args, timeout) from timeout_exc
    except asyncio.CancelledError:
        # Emergency stop / task cancellation: make sure the child dies too.
        await _kill(proc)
        raise


async def _kill(proc: asyncio.subprocess.Process) -> None:
    """Terminate then kill a process, suppressing errors."""
    try:
        if proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                return
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    return
                await asyncio.wait_for(proc.wait(), timeout=2.0)
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug(f"Error killing process: {exc}")


def which(*names: str) -> str | None:
    """Return the first available executable name, else None."""
    from shutil import which as _which

    for name in names:
        if _which(name):
            return name
    return None


def is_windows() -> bool:
    """True when running on Windows."""
    return sys.platform.startswith("win")
