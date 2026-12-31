"""
Text-based User Interface for Relentless Image Persistence Automation.

The engine runs on a dedicated background event loop; the curses interface
in the main thread communicates with it exclusively through
``run_coroutine_threadsafe``. This avoids the previous design where
``asyncio.run()`` was called from the UI thread against coroutines bound to
a different (already closed) loop, which could not work.
"""
from __future__ import annotations

import asyncio
import curses
import sys
import threading
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from ..core.engine import RelentlessEngine
from ..utils.logging import get_logger

logger = get_logger(__name__)


def _run_loop_forever(loop: asyncio.AbstractEventLoop) -> None:
    """Thread entry point: run an event loop until stopped."""
    asyncio.set_event_loop(loop)
    try:
        loop.run_forever()
    finally:
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
        except Exception:
            pass
        loop.close()


class EngineHost:
    """Owns the engine's event loop thread and provides thread-safe calls."""

    def __init__(self):
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self.engine: RelentlessEngine | None = None

    def start(self, config_path: Path | None = None,
              overrides: dict | None = None,
              use_user_config: bool = True) -> bool:
        """Start the loop thread, create the engine and initialize it.

        Overrides are applied BEFORE initialization so components are built
        with the final configuration.
        """
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=_run_loop_forever, args=(self._loop,), daemon=True, name='engine-loop'
        )
        self._thread.start()

        engine = RelentlessEngine(config_path, use_user_config=use_user_config)
        if overrides:
            engine.apply_overrides(overrides)

        try:
            initialized = self.submit(lambda: engine.initialize(), timeout=60)
        except Exception as e:
            logger.error(f"Engine initialization failed: {e}")
            initialized = False

        if not initialized:
            error = engine.get_state().error or 'unknown error'
            logger.error(f"Engine initialization failed: {error}")
            self.engine = None
            self.stop_loop()
            return False

        self.engine = engine
        return True

    def submit(self, coro_factory: Callable[[], Coroutine], timeout: float = 15.0):
        """Schedule a coroutine on the engine loop and wait for its result."""
        if self._loop is None or not self._loop.is_running():
            raise RuntimeError("Engine loop is not running")
        future = asyncio.run_coroutine_threadsafe(coro_factory(), self._loop)
        return future.result(timeout=timeout)

    def submit_nowait(self, coro_factory: Callable[[], Coroutine]) -> None:
        """Schedule a coroutine without waiting (fire and forget)."""
        if self._loop is None or not self._loop.is_running():
            return
        asyncio.run_coroutine_threadsafe(coro_factory(), self._loop)

    def stop_loop(self) -> None:
        """Stop the engine loop thread."""
        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._loop = None
        self._thread = None


@dataclass
class TUIState:
    """TUI state."""
    running: bool = True
    paused: bool = False
    selected_tab: int = 0
    selected_dest: int = 0
    scroll_offset: int = 0
    show_help: bool = False
    last_update: float = 0
    message: str = ""
    message_until: float = 0


class TUI:
    """Text-based user interface using curses."""

    TABS: ClassVar[list[str]] = ['Status', 'Destinations', 'Actions', 'Stats', 'Config']

    def __init__(self, engine: RelentlessEngine, host: EngineHost):
        self._engine = engine
        self._host = host
        self._state = TUIState()
        self._stdscr = None
        self._height = 0
        self._width = 0
        self._update_interval = 1.0
        self._last_stats: dict[str, Any] = {}
        self._last_actions: list[dict[str, Any]] = []
        self._last_destinations: list[dict[str, Any]] = []

    # -- entry point ---------------------------------------------------------

    def run(self) -> None:
        """Run the TUI."""
        curses.wrapper(self._main_loop)

    def _set_message(self, text: str, seconds: float = 3.0) -> None:
        self._state.message = text
        self._state.message_until = time.time() + seconds

    # -- main loop -----------------------------------------------------------

    def _main_loop(self, stdscr) -> None:
        """Main curses loop."""
        self._stdscr = stdscr
        try:
            curses.curs_set(0)  # Hide cursor
        except curses.error:
            pass
        stdscr.timeout(100)  # Blocking getch with 100ms timeout

        # Initialize colors
        try:
            curses.start_color()
            curses.use_default_colors()
            curses.init_pair(1, curses.COLOR_GREEN, -1)   # Success
            curses.init_pair(2, curses.COLOR_RED, -1)     # Error
            curses.init_pair(3, curses.COLOR_YELLOW, -1)  # Warning
            curses.init_pair(4, curses.COLOR_CYAN, -1)    # Info
            curses.init_pair(5, curses.COLOR_MAGENTA, -1) # Header
            curses.init_pair(6, curses.COLOR_WHITE, curses.COLOR_BLUE)  # Selected
        except curses.error:
            pass  # Monochrome terminal

        self._height, self._width = stdscr.getmaxyx()

        # Start update thread
        update_thread = threading.Thread(target=self._update_loop, daemon=True)
        update_thread.start()

        # Main input loop
        while self._state.running:
            try:
                self._draw()
                self._handle_input()
            except curses.error:
                # Terminal went away or resize race; keep the loop alive.
                time.sleep(0.2)

    def _update_loop(self) -> None:
        """Background update loop (reads engine state; engine guards its own locks)."""
        while self._state.running:
            try:
                self._last_stats = self._engine.get_session_stats()
                self._last_actions = self._engine.get_recent_actions(20)
                self._last_destinations = self._engine.get_destinations(enabled_only=False)
                self._state.last_update = time.time()
            except Exception as e:
                logger.debug(f"TUI update error: {e}")
            time.sleep(self._update_interval)

    # -- drawing ---------------------------------------------------------------

    def _safe_addstr(self, y: int, x: int, text: str, attr: int = 0) -> None:
        """addstr that never raises on boundary/encoding issues."""
        if not self._stdscr or y < 0 or x < 0:
            return
        if y >= self._height or x >= self._width:
            return
        try:
            self._stdscr.addstr(y, x, text[:max(0, self._width - x - 1)], attr)
        except curses.error:
            pass

    def _draw(self) -> None:
        """Draw the UI."""
        if not self._stdscr:
            return

        self._stdscr.erase()
        self._height, self._width = self._stdscr.getmaxyx()

        self._draw_header()
        self._draw_tabs()

        content_y = 4
        content_h = self._height - 6

        if self._state.show_help:
            self._draw_help(content_y, content_h)
        elif self._state.selected_tab == 0:
            self._draw_status(content_y, content_h)
        elif self._state.selected_tab == 1:
            self._draw_destinations(content_y, content_h)
        elif self._state.selected_tab == 2:
            self._draw_actions(content_y, content_h)
        elif self._state.selected_tab == 3:
            self._draw_stats(content_y, content_h)
        elif self._state.selected_tab == 4:
            self._draw_config(content_y, content_h)

        self._draw_footer()

        try:
            self._stdscr.refresh()
        except curses.error:
            pass

    def _draw_header(self) -> None:
        """Draw header bar."""
        engine_state = self._engine.get_state()
        if engine_state.emergency_stopped:
            state_str = "EMERGENCY STOPPED"
        elif self._state.paused:
            state_str = "PAUSED"
        elif engine_state.running:
            state_str = "RUNNING"
        else:
            state_str = "STOPPED"

        title = " RELENTLESS IMAGE PERSISTENCE "
        self._safe_addstr(0, 0, title, curses.color_pair(5) | curses.A_BOLD)

        state_color = (curses.color_pair(1) if state_str == "RUNNING"
                       else curses.color_pair(2) if state_str == "EMERGENCY STOPPED"
                       else curses.color_pair(3))
        state_x = self._width - len(state_str) - 4
        if state_x > len(title) + 2:
            self._safe_addstr(0, state_x, f" [{state_str}] ", state_color | curses.A_BOLD)

        self._safe_addstr(1, 0, "-" * (self._width - 1))

    def _draw_tabs(self) -> None:
        """Draw tab bar."""
        x = 2
        for i, tab in enumerate(self.TABS):
            tab_str = f" {tab} "
            if x + len(tab_str) >= self._width - 1:
                break
            if i == self._state.selected_tab:
                self._safe_addstr(2, x, tab_str, curses.color_pair(6) | curses.A_BOLD)
            else:
                self._safe_addstr(2, x, tab_str)
            x += len(tab_str) + 1

        self._safe_addstr(3, 0, "-" * (self._width - 1))

    def _draw_footer(self) -> None:
        """Draw footer with keybindings and transient message."""
        footer_y = self._height - 2
        if time.time() < self._state.message_until and self._state.message:
            self._safe_addstr(footer_y, 2, self._state.message, curses.color_pair(3))
            footer_y = self._height - 1

        keys = [
            ("Tab", "tabs"),
            ("Space", "pause/start"),
            ("e", "emergency stop"),
            ("q", "quit"),
            ("?", "help"),
        ]

        x = 2
        for key, desc in keys:
            if x + len(key) + len(desc) + 3 >= self._width:
                break
            self._safe_addstr(footer_y, x, key, curses.A_BOLD)
            x += len(key) + 1
            self._safe_addstr(footer_y, x, desc)
            x += len(desc) + 3

    def _draw_line(self, y: int, text: str, attr: int = 0) -> None:
        """Draw a line at position y."""
        self._safe_addstr(y, 0, text, attr)

    def _draw_status(self, y: int, h: int) -> None:
        """Draw status tab."""
        state = self._engine.get_state()
        stats = self._last_stats

        if state.current_image:
            img = state.current_image
            self._draw_line(y, f"Image: {img.path.name} ({img.width}x{img.height}, {img.size_bytes:,} bytes)")
            y += 1

        self._draw_line(y, f"Session: {stats.get('session_duration', 0):.0f}s | "
                           f"Actions: {stats.get('actions_executed', 0)} | "
                           f"Success: {stats.get('successful_actions', 0)} | "
                           f"Failed: {stats.get('failed_actions', 0)} | "
                           f"Skipped: {stats.get('skipped_actions', 0)} | "
                           f"Rate: {stats.get('success_rate', 0):.1%}")
        y += 1

        reg = stats.get('registry', {})
        self._draw_line(y, f"Destinations: {reg.get('enabled_destinations', 0)}/{reg.get('total_destinations', 0)} enabled")
        y += 1

        by_type = reg.get('by_type', {})
        if by_type:
            type_str = " | ".join(f"{k}: {v['enabled']}/{v['total']}" for k, v in by_type.items())
            self._draw_line(y, f"Types: {type_str}")
            y += 1

        recent_dest = stats.get('recent_destinations', [])
        recent_methods = stats.get('recent_methods', [])
        if recent_dest:
            self._draw_line(y, f"Recent destinations: {', '.join(recent_dest[-5:])}")
            y += 1
        if recent_methods:
            self._draw_line(y, f"Recent methods: {', '.join(recent_methods[-5:])}")
            y += 1

        y += 1
        if state.emergency_stopped:
            self._draw_line(y, "EMERGENCY STOPPED - press 'r' reset then Space to start",
                            curses.color_pair(2))
        elif state.running:
            if state.paused:
                self._draw_line(y, "PAUSED - Press Space to resume", curses.color_pair(3))
            else:
                self._draw_line(y, "RUNNING - Press Space to pause", curses.color_pair(1))
        else:
            self._draw_line(y, "STOPPED - Press Space to start", curses.color_pair(3))

    def _draw_destinations(self, y: int, h: int) -> None:
        """Draw destinations tab with a selection cursor."""
        dests = self._last_destinations

        if not dests:
            self._draw_line(y, "No destinations discovered yet. Press 'r' to refresh.")
            return

        # Clamp selection
        if self._state.selected_dest >= len(dests):
            self._state.selected_dest = max(0, len(dests) - 1)

        # Scroll so the selection is visible
        visible = max(1, h - 1)
        if self._state.selected_dest < self._state.scroll_offset:
            self._state.scroll_offset = self._state.selected_dest
        elif self._state.selected_dest >= self._state.scroll_offset + visible:
            self._state.scroll_offset = self._state.selected_dest - visible + 1

        self._draw_line(y, "Up/Down select, 'x' exclude, 'n' re-enable:", curses.A_BOLD)
        y += 1

        for idx, d in enumerate(dests[self._state.scroll_offset:], start=self._state.scroll_offset):
            row = y + (idx - self._state.scroll_offset)
            if row >= self._height - 2:
                break

            selected = idx == self._state.selected_dest
            if d['enabled'] and not d['excluded']:
                status = "*"
                status_color = curses.color_pair(1)
            else:
                status = "-"
                status_color = curses.color_pair(2)

            line = f" {status} {d['name'][:self._width - 12]}"
            attr = curses.color_pair(6) if selected else 0
            self._safe_addstr(row, 0, line[:self._width - 1], attr)
            self._safe_addstr(row, 1, status, status_color | curses.A_BOLD)

            if d['success_count'] or d['failure_count']:
                total = d['success_count'] + d['failure_count']
                rate = d['success_count'] / total if total > 0 else 0
                stats_str = f"[{d['success_count']}/{total} {rate:.0%}]"
                stats_x = max(2, self._width - len(stats_str) - 2)
                self._safe_addstr(row, stats_x, stats_str, curses.color_pair(4))

    def _draw_actions(self, y: int, h: int) -> None:
        """Draw recent actions tab."""
        actions = self._last_actions

        if not actions:
            self._draw_line(y, "No actions yet.")
            return

        self._draw_line(y, f"Recent Actions (last {len(actions)}):", curses.A_BOLD)
        y += 1

        for a in actions:
            if y >= self._height - 2:
                break

            status = a['status']
            if status == 'success':
                icon, color = "+", curses.color_pair(1)
            elif status == 'failed':
                icon, color = "x", curses.color_pair(2)
            elif status == 'skipped':
                icon, color = "-", curses.color_pair(4)
            else:
                icon, color = "~", curses.color_pair(3)

            duration = a['duration'] if a['duration'] is not None else 0
            line = f"  {icon} {str(a['destination'])[:30]:30s} | {a['method']:20s} | {duration:5.1f}s"
            self._safe_addstr(y, 0, line[:self._width - 1])
            self._safe_addstr(y, 2, icon, color)
            y += 1

    def _draw_stats(self, y: int, h: int) -> None:
        """Draw statistics tab."""
        stats = self._last_stats
        reg = stats.get('registry', {})

        self._draw_line(y, "Session Statistics:", curses.A_BOLD | curses.color_pair(4))
        y += 1

        stats_lines = [
            ("Duration", f"{stats.get('session_duration', 0):.1f}s"),
            ("Actions Executed", str(stats.get('actions_executed', 0))),
            ("Successful", str(stats.get('successful_actions', 0))),
            ("Failed", str(stats.get('failed_actions', 0))),
            ("Success Rate", f"{stats.get('success_rate', 0):.1%}"),
            ("", ""),
            ("Registry:", ""),
            ("Total Destinations", str(reg.get('total_destinations', 0))),
            ("Enabled", str(reg.get('enabled_destinations', 0))),
        ]

        for label, value in stats_lines:
            if y >= self._height - 2:
                break
            if label:
                self._draw_line(y, f"  {label}: {value}")
            y += 1

        y += 1
        by_type = reg.get('by_type', {})
        if by_type:
            self._draw_line(y, "By Type:", curses.A_BOLD)
            y += 1
            for dtype, counts in by_type.items():
                if y >= self._height - 2:
                    break
                self._draw_line(y, f"  {dtype}: {counts['enabled']}/{counts['total']} enabled, "
                                   f"{counts['excluded']} excluded")
                y += 1

    def _draw_config(self, y: int, h: int) -> None:
        """Draw configuration tab."""
        config = getattr(self._engine, '_config', {}) or {}

        self._draw_line(y, "Configuration:", curses.A_BOLD | curses.color_pair(4))
        y += 1

        core = config.get('core', {}) or {}
        dest = config.get('destinations', {}) or {}
        sched = config.get('scheduling', {}) or {}

        config_items = [
            ("Dry Run", str(core.get('dry_run', False))),
            ("Min Delay", f"{core.get('min_delay', 2)}s"),
            ("Normal Delay", f"{core.get('normal_delay_min', 5)}-{core.get('normal_delay_max', 20)}s"),
            ("Long Delay", f"{core.get('long_delay_min', 30)}-{core.get('long_delay_max', 60)}s"),
            ("Long Delay Prob", f"{core.get('long_delay_probability', 0.1):.0%}"),
            ("Max Actions", str(core.get('max_actions_per_session', 0)) or "unlimited"),
            ("", ""),
            ("Destinations:", ""),
            ("Clipboard", str(dest.get('clipboard', True))),
            ("Applications", str(dest.get('applications', True))),
            ("Browser", str(dest.get('browser', True))),
            ("File System", str(dest.get('file_system', True))),
            ("Notifications", str(dest.get('notifications', True))),
            ("Widgets", str(dest.get('widgets', False))),
            ("", ""),
            ("Scheduling:", ""),
            ("Randomize", str(sched.get('randomize', True))),
            ("Jitter", f"{sched.get('jitter', 0.3):.0%}"),
            ("Pause on Activity", str(sched.get('pause_on_user_activity', True))),
        ]

        for label, value in config_items:
            if y >= self._height - 2:
                break
            if label:
                self._draw_line(y, f"  {label}: {value}")
            y += 1

    def _draw_help(self, y: int, h: int) -> None:
        """Draw help screen."""
        help_text = [
            "RELENTLESS IMAGE PERSISTENCE - HELP",
            "",
            "KEYBINDINGS:",
            "  Tab / Right      Next tab",
            "  Shift+Tab / Left Previous tab",
            "  Up/Down          Select destination (Destinations tab)",
            "  Space            Pause/Resume (or Start when stopped)",
            "  e                EMERGENCY STOP (irreversible until reset)",
            "  r                Refresh destinations / reset emergency stop",
            "  x                Exclude selected destination",
            "  n                Re-enable selected destination",
            "  d                Toggle dry-run mode",
            "  q / Ctrl+C       Quit",
            "  ?                Toggle help",
            "",
            "DESCRIPTION:",
            "  This program persistently distributes an image across",
            "  desktop destinations (clipboard, applications, browsers,",
            "  file system, notifications, wallpaper).",
            "",
            "  It never blocks termination and stops completely when dismissed.",
            "",
            "  Press any key to return...",
        ]

        for i, line in enumerate(help_text):
            if y + i >= self._height - 1:
                break
            attr = curses.A_BOLD if (line.endswith(':') or not line) else 0
            if line.startswith('  '):
                attr |= curses.color_pair(4)
            self._draw_line(y + i, line, attr)

    # -- input -------------------------------------------------------------------

    def _handle_input(self) -> None:
        """Handle keyboard input."""
        if self._stdscr is None:
            return
        try:
            key = self._stdscr.getch()
        except Exception:
            return

        if key == curses.KEY_RESIZE:
            self._height, self._width = self._stdscr.getmaxyx()
            return

        if key == -1:
            return

        # Help mode: any key returns
        if self._state.show_help:
            self._state.show_help = False
            return

        # Global keys
        if key in (ord('q'), ord('Q'), 3):  # q, Q, Ctrl+C
            self._quit()

        elif key == ord('?'):
            self._state.show_help = True

        elif key in (curses.KEY_RIGHT, ord('\t'), 9):
            self._state.selected_tab = (self._state.selected_tab + 1) % len(self.TABS)

        elif key in (curses.KEY_LEFT, curses.KEY_BTAB):
            self._state.selected_tab = (self._state.selected_tab - 1) % len(self.TABS)

        elif key in (curses.KEY_DOWN, ord('j')) and self._state.selected_tab == 1:
            self._state.selected_dest = min(
                self._state.selected_dest + 1, max(0, len(self._last_destinations) - 1)
            )

        elif key in (curses.KEY_UP, ord('k')) and self._state.selected_tab == 1:
            self._state.selected_dest = max(0, self._state.selected_dest - 1)

        elif key == ord(' '):
            self._toggle_run()

        elif key in (ord('e'), ord('E')):
            self._emergency_stop()

        elif key in (ord('r'), ord('R')):
            self._refresh()

        elif key in (ord('d'), ord('D')):
            self._toggle_dry_run()

        elif key in (ord('x'), ord('X')) and self._state.selected_tab == 1:
            self._exclude_selected()

        elif key in (ord('n'), ord('N')) and self._state.selected_tab == 1:
            self._enable_selected()

    # -- actions (all thread-safe via the engine host) ---------------------------

    def _toggle_run(self) -> None:
        engine_state = self._engine.get_state()
        try:
            if engine_state.running:
                if self._state.paused:
                    self._host.submit(lambda: self._engine.resume())
                    self._state.paused = False
                    self._set_message("Resumed")
                else:
                    self._host.submit(lambda: self._engine.pause())
                    self._state.paused = True
                    self._set_message("Paused")
            else:
                if engine_state.emergency_stopped:
                    self._set_message("Emergency stopped: press 'r' to reset first")
                    return
                self._host.submit(lambda: self._engine.start())
                self._set_message("Started")
        except Exception as e:
            self._set_message(f"Error: {e}")

    def _emergency_stop(self) -> None:
        try:
            self._host.submit(lambda: self._engine.emergency_stop())
            self._state.paused = False
            self._set_message("EMERGENCY STOP executed", 5)
        except Exception as e:
            self._set_message(f"Emergency stop error: {e}")

    def _refresh(self) -> None:
        engine_state = self._engine.get_state()
        try:
            if engine_state.emergency_stopped:
                # Synchronous flag reset; safe from the UI thread.
                self._engine.reset_emergency_stop()
                self._set_message("Emergency stop reset")
                return
            self._host.submit(lambda: self._engine.discover())
            self._set_message("Discovery refreshed")
        except Exception as e:
            self._set_message(f"Refresh error: {e}")

    def _toggle_dry_run(self) -> None:
        try:
            executor = self._engine._executor
            current = bool(executor.is_dry_run) if executor is not None else False
            self._engine.set_dry_run(not current)
            self._set_message(f"Dry run {'enabled' if not current else 'disabled'}")
        except Exception as e:
            self._set_message(f"Error: {e}")

    def _selected_destination_id(self) -> str | None:
        dests = self._last_destinations
        if not dests or self._state.selected_dest >= len(dests):
            return None
        return dests[self._state.selected_dest]['id']

    def _exclude_selected(self) -> None:
        dest_id = self._selected_destination_id()
        if not dest_id:
            return
        try:
            # Registry operations are lock-protected and loop-free; call directly.
            ok = self._engine.exclude_destination(dest_id, "excluded from TUI")
            self._set_message(f"Excluded {dest_id}" if ok else f"Could not exclude {dest_id}")
        except Exception as e:
            self._set_message(f"Error: {e}")

    def _enable_selected(self) -> None:
        dest_id = self._selected_destination_id()
        if not dest_id:
            return
        try:
            ok = self._engine.enable_destination(dest_id)
            self._set_message(f"Enabled {dest_id}" if ok else f"Could not enable {dest_id}")
        except Exception as e:
            self._set_message(f"Error: {e}")

    def _quit(self) -> None:
        """Stop the engine and exit the UI."""
        self._state.running = False
        try:
            if self._engine.get_state().running:
                self._host.submit(lambda: self._engine.stop(), timeout=10)
        except Exception as e:
            logger.debug(f"TUI quit: engine stop error: {e}")


async def run_tui_app(config_path: Path | None, overrides: dict,
                     exclude: list[str] | None = None,
                     use_user_config: bool = True) -> int:
    """Create the engine on a dedicated loop and run the curses TUI.

    Returns a process exit code.
    """
    host = EngineHost()
    if not host.start(config_path, overrides, use_user_config=use_user_config):
        print("Error: failed to initialize engine for TUI.", file=sys.stderr)
        return 1

    engine = host.engine
    assert engine is not None

    # Apply destination exclusions from the CLI.
    if exclude:
        for pattern in exclude:
            engine.exclude_destination_by_name(pattern)

    # Start the engine immediately (TUI mirrors its state).
    try:
        started = host.submit(lambda: engine.start(), timeout=30)
        if not started:
            print("Error: engine refused to start.", file=sys.stderr)
            await _shutdown(host)
            return 1
    except Exception as e:
        print(f"Error: engine start failed: {e}", file=sys.stderr)
        await _shutdown(host)
        return 1

    exit_code = 0
    try:
        # Curses owns the screen: move logging off the console (files only)
        # so log lines cannot corrupt the display.
        from ..utils.logging import configure_logging
        configure_logging(console=False, json_logs=False)

        tui = TUI(engine, host)
        tui.run()
    except Exception as e:
        logger.exception(f"TUI error: {e}")
        exit_code = 1
    finally:
        await _shutdown(host)

    return exit_code


async def _shutdown(host: EngineHost) -> None:
    """Stop and clean up the engine, then stop the loop thread."""
    engine = host.engine
    try:
        if engine is not None:
            host.submit(lambda: engine.cleanup(), timeout=15)
    except Exception as e:
        logger.debug(f"TUI shutdown error: {e}")
    finally:
        host.stop_loop()
