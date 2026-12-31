"""
Diagnostic command: report what this installation can actually do.

``relentless --doctor`` prints a capability report (platform, clipboard
tools, window tools, browser backends, wallpaper backends, config status)
without changing anything. It exists so users - and the project's own
honesty ledger - can see exactly which integrations are available on a
given machine instead of guessing from logs.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from ..browser.automation import CHROMIUM_BROWSERS, BrowserDetector
from ..core.types import Platform
from ..platform_adapter import get_current_platform
from ..utils.logging import get_logger

logger = get_logger(__name__)


def _mark(ok: bool | None) -> str:
    if ok is None:
        return '[?]'
    return '[x]' if ok else '[ ]'


def _has(tool: str) -> bool:
    return shutil.which(tool) is not None


def _section(title: str) -> str:
    return f"\n== {title} " + '=' * max(0, 60 - len(title))


async def collect_report(config_path: Path | None = None,
                         use_user_config: bool = True) -> str:
    """Build the full doctor report as a string (no side effects)."""
    lines: list[str] = []
    add = lines.append

    add("Relentless Image Persistence - Diagnostic Report")
    add("=" * 62)

    # --- Platform ---
    add(_section("Platform"))
    platform = get_current_platform()
    add(f"  OS detected      : {platform.value} ({sys.platform})")
    add(f"  Python           : {sys.version.split()[0]}")

    from .. import __version__
    add(f"  App version      : {__version__}")

    # --- Dependencies ---
    add(_section("Python dependencies"))
    try:
        import PIL  # noqa: F401
        pil_ok = True
    except ImportError:
        pil_ok = False
    add(f"  {_mark(pil_ok)} Pillow (image validation/conversion)")
    try:
        import yaml  # noqa: F401
        yaml_ok = True
    except ImportError:
        yaml_ok = False
    add(f"  {_mark(yaml_ok)} PyYAML (configuration)")
    try:
        import aiohttp  # noqa: F401
        aio_ok = True
    except ImportError:
        aio_ok = False
    add(f"  {_mark(aio_ok)} aiohttp (browser CDP)")

    # --- Clipboard tools ---
    add(_section("Clipboard"))
    if platform == Platform.LINUX:
        add(f"  {_mark(_has('xclip'))} xclip (X11 clipboard)")
        add(f"  {_mark(_has('wl-copy'))} wl-copy (Wayland clipboard)")
        add(f"  {_mark(_has('wl-paste'))} wl-paste (Wayland clipboard read)")
    elif platform == Platform.MACOS:
        add(f"  {_mark(_has('osascript'))} osascript (pasteboard)")
    elif platform == Platform.WINDOWS:
        add(f"  {_mark(_has('powershell') or _has('pwsh'))} PowerShell (clipboard API)")
    else:
        add("  [ ] no clipboard implementation for this platform")

    # --- Window/keystroke tools ---
    add(_section("Window & keystroke automation"))
    if platform == Platform.LINUX:
        add(f"  {_mark(_has('xdotool'))} xdotool (focus, keys, paste)")
        add(f"  {_mark(_has('wmctrl'))} wmctrl (window enumeration)")
        add(f"  {_mark(_has('xprop'))} xprop (window details)")
        de = os.environ.get('XDG_CURRENT_DESKTOP', '?')
        add(f"  Desktop env      : {de}")
        add(f"  DISPLAY          : {os.environ.get('DISPLAY', '(unset)')}")
        add(f"  WAYLAND_DISPLAY  : {os.environ.get('WAYLAND_DISPLAY', '(unset)')}")
    elif platform == Platform.MACOS:
        add(f"  {_mark(_has('osascript'))} osascript (System Events)")
        add("  [!] requires Accessibility permission (System Settings → Privacy)")
    elif platform == Platform.WINDOWS:
        add(f"  {_mark(_has('powershell') or _has('pwsh'))} PowerShell (SendKeys, Get-Process)")

    # --- Open-with-default-app ---
    add(_section("Open file (FILE_WRITE method)"))
    if platform == Platform.LINUX:
        add(f"  {_mark(_has('xdg-open'))} xdg-open")
        add(f"  {_mark(_has('gio'))} gio open")
    elif platform == Platform.MACOS:
        add(f"  {_mark(_has('open'))} open")
    elif platform == Platform.WINDOWS:
        add(f"  {_mark(_has('powershell') or _has('pwsh'))} Invoke-Item / Start-Process")

    # --- Notifications ---
    add(_section("Notifications"))
    if platform == Platform.LINUX:
        add(f"  {_mark(_has('notify-send'))} notify-send")
    elif platform == Platform.MACOS:
        add(f"  {_mark(_has('osascript'))} display notification (text only; images unsupported)")
    elif platform == Platform.WINDOWS:
        add(f"  {_mark(_has('powershell') or _has('pwsh'))} toast (may need app identity on some editions)")

    # --- Browsers ---
    add(_section("Browser automation"))
    detected = BrowserDetector.detect_browsers()
    if detected:
        for browser, paths in sorted(detected.items()):
            cdp_capable = 'yes (CDP)' if browser in CHROMIUM_BROWSERS else 'no (not Chromium)'
            add(f"  [x] {browser}: {', '.join(paths)} - {cdp_capable}")
    else:
        add("  [ ] no supported browsers detected")
    try:
        import playwright.async_api  # noqa: F401
        pw_ok = True
    except ImportError:
        pw_ok = False
    try:
        import selenium  # noqa: F401
        sel_ok = True
    except ImportError:
        sel_ok = False
    add(f"  {_mark(pw_ok)} Playwright (WebDriver fallback)")
    add(f"  {_mark(sel_ok)} Selenium (WebDriver fallback)")

    # --- Wallpaper ---
    add(_section("Wallpaper destination (--widgets)"))
    if platform == Platform.LINUX:
        add(f"  {_mark(_has('gsettings'))} gsettings (GNOME)")
        add(f"  {_mark(_has('xfconf-query'))} xfconf-query (XFCE)")
        add(f"  {_mark(_has('feh'))} feh")
        add(f"  {_mark(_has('pcmanfm'))} pcmanfm")
        add(f"  {_mark(_has('nitrogen'))} nitrogen")
    elif platform == Platform.MACOS:
        add(f"  {_mark(_has('osascript'))} AppleScript desktop picture")
    elif platform == Platform.WINDOWS:
        add(f"  {_mark(_has('powershell') or _has('pwsh'))} SystemParametersInfo")

    # --- Idle detection ---
    add(_section("User-idle detection"))
    if platform == Platform.LINUX:
        add(f"  {_mark(_has('xprintidle'))} xprintidle")
    elif platform == Platform.MACOS:
        add(f"  {_mark(_has('ioreg'))} ioreg IOHIDSystem")
    elif platform == Platform.WINDOWS:
        add(f"  {_mark(_has('powershell') or _has('pwsh'))} GetLastInputInfo (PowerShell)")
    add("  (without a detector, pause_on_user_activity uses a startup heuristic)")

    # --- Configuration ---
    add(_section("Configuration"))
    try:
        from ..config.manager import get_config_manager
        mgr = get_config_manager(config_path, use_user_config=use_user_config)
        mgr.load()
        add(f"  [x] config loaded (user layer {'on' if use_user_config else 'off'})")

        errors = mgr.validate()
        if errors:
            add(f"  [!] {len(errors)} validation issue(s):")
            for err in errors:
                add(f"      - {err}")
        else:
            add("  [x] validation passed")

        source = str(mgr.get('image.source_path', '') or '')
        if source:
            src_path = Path(source).expanduser()
            add(f"  {_mark(src_path.exists())} image source: {src_path}"
                + ("" if src_path.exists() else " (not found)"))
        else:
            add("  [ ] image source_path not set (required; use --image)")
    except Exception as e:
        add(f"  [!] configuration error: {e}")

    add("")
    add("Legend: [x] available  [ ] missing  [!] warning  [?] unknown")
    return "\n".join(lines)


async def run_doctor(config_path: Path | None = None,
                     use_user_config: bool = True) -> int:
    """Print the doctor report. Always returns 0 (diagnostics, not a gate)."""
    try:
        print(await collect_report(config_path, use_user_config))
    except Exception as e:  # pragma: no cover - defensive
        logger.exception(f"Doctor failed: {e}")
        print(f"Doctor encountered an error: {e}", file=sys.stderr)
    return 0
