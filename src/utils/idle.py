"""
User-idle detection for scheduling pause-on-activity.

Returns how long (seconds) the user has been idle, or None when no detector
is available (callers then treat the user as idle, preserving the previous
behavior). All commands are cancellation-safe and short-lived.
"""
from __future__ import annotations

import re
import shutil
import sys

from .logging import get_logger
from .subprocess import run_cmd

logger = get_logger(__name__)

# How long to wait for an idle-time query before giving up.
IDLE_QUERY_TIMEOUT = 3.0

_detector_warned = False


async def get_idle_seconds() -> float | None:
    """Return user idle time in seconds, or None if undetectable.

    Platforms:
    - Linux:   xprintidle (millisecond counter from the X screensaver ext.)
    - macOS:   IOHIDSystem HIDIdleTime (nanoseconds) via ioreg
    - Windows: GetLastInputInfo (milliseconds) via PowerShell
    """
    if sys.platform.startswith('linux'):
        return await _linux_idle()
    if sys.platform == 'darwin':
        return await _macos_idle()
    if sys.platform == 'win32':
        return await _windows_idle()
    return None


async def _linux_idle() -> float | None:
    """Idle seconds via xprintidle (milliseconds)."""
    if not shutil.which('xprintidle'):
        return None
    try:
        returncode, stdout, _ = await run_cmd(['xprintidle'], timeout=IDLE_QUERY_TIMEOUT)
        if returncode == 0:
            text = stdout.decode(errors='replace').strip()
            if text.isdigit():
                return int(text) / 1000.0
    except Exception as e:
        logger.debug(f"xprintidle failed: {e}")
    return None


async def _macos_idle() -> float | None:
    """Idle seconds via IOHIDSystem HIDIdleTime (nanoseconds).

    Note: On macOS 10.15+ (Catalina), accessing IOHIDSystem requires
    Accessibility permissions (System Settings → Privacy & Security → Accessibility).
    Without permissions, ioreg returns no HIDIdleTime data.
    """
    if not shutil.which('ioreg'):
        return None
    try:
        returncode, stdout, _ = await run_cmd(
            ['ioreg', '-c', 'IOHIDSystem', '-d', '1'], timeout=IDLE_QUERY_TIMEOUT
        )
        if returncode == 0:
            text = stdout.decode(errors='replace')
            match = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', text)
            if match:
                return int(match.group(1)) / 1_000_000_000.0
            else:
                # HIDIdleTime not found - likely missing Accessibility permissions
                logger.debug(
                    "ioreg returned no HIDIdleTime. On macOS 10.15+, this requires "
                    "Accessibility permissions (System Settings → Privacy & Security → Accessibility). "
                    "Grant permissions to your terminal or the app running this code."
                )
    except Exception as e:
        logger.debug(f"ioreg idle query failed: {e}")
    return None


async def _windows_idle() -> float | None:
    """Idle seconds via GetLastInputInfo (milliseconds)."""
    powershell = shutil.which('pwsh') or shutil.which('powershell')
    if not powershell:
        return None
    ps_script = (
        "$ErrorActionPreference = 'Stop'\n"
        "Add-Type @\"\n"
        "using System;\n"
        "using System.Runtime.InteropServices;\n"
        "public class RelentlessIdle {\n"
        "    [StructLayout(LayoutKind.Sequential)]\n"
        "    public struct LASTINPUTINFO {\n"
        "        public uint cbSize;\n"
        "        public uint dwTime;\n"
        "    }\n"
        "    [DllImport(\"user32.dll\")]\n"
        "    public static extern bool GetLastInputInfo(ref LASTINPUTINFO plii);\n"
        "    [DllImport(\"kernel32.dll\")]\n"
        "    public static extern uint GetTickCount();\n"
        "}\n"
        "\"@\n"
        "$lii = New-Object RelentlessIdle+LASTINPUTINFO\n"
        "$lii.cbSize = [System.Runtime.InteropServices.Marshal]::SizeOf($lii)\n"
        "if ([RelentlessIdle]::GetLastInputInfo([ref]$lii)) {\n"
        "    [RelentlessIdle]::GetTickCount() - $lii.dwTime\n"
        "}\n"
    )
    try:
        returncode, stdout, _ = await run_cmd(
            [powershell, '-NoProfile', '-Command', ps_script], timeout=IDLE_QUERY_TIMEOUT + 5
        )
        if returncode == 0:
            text = stdout.decode(errors='replace').strip()
            if text.isdigit():
                return int(text) / 1000.0
    except Exception as e:
        logger.debug(f"Windows idle query failed: {e}")
    return None


def warn_detector_unavailable_once() -> None:
    """Log a one-time notice when no idle detector is available."""
    global _detector_warned
    if not _detector_warned:
        _detector_warned = True
        logger.info(
            "No user-idle detector available (install xprintidle on Linux); "
            "pause_on_user_activity will not trigger"
        )
