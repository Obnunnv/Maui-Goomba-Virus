"""
Text-based User Interface for Relentless Image Persistence Automation.
"""
from __future__ import annotations
import asyncio
import threading
import time
from typing import Optional, List, Dict, Any
from dataclasses import dataclass
from datetime import datetime

# curses is not available on Windows - make it conditional
try:
    import curses
    CURSES_AVAILABLE = True
except ImportError:
    CURSES_AVAILABLE = False
    curses = None

from ..core.engine import RelentlessEngine
from ..utils.logging import get_logger


logger = get_logger(__name__)


@dataclass
class TUIState:
    """TUI state."""
    running: bool = True
    paused: bool = False
    selected_tab: int = 0
    scroll_offset: int = 0
    show_help: bool = False
    last_update: float = 0


class TUI:
    """Text-based user interface using curses."""
    
    TABS = ['Status', 'Destinations', 'Actions', 'Stats', 'Config']
    
    def __init__(self, engine: RelentlessEngine):
        self._engine = engine
        self._state = TUIState()
        self._stdscr = None
        self._height = 0
        self._width = 0
        self._update_interval = 1.0
        self._last_stats = {}
        self._last_actions = []
        self._last_destinations = []
    
    def run(self) -> None:
        """Run the TUI."""
        if not CURSES_AVAILABLE:
            raise RuntimeError(
                "TUI requires 'curses' module which is not available on Windows. "
                "Use CLI mode instead: relentless --ui cli"
            )
        curses.wrapper(self._main_loop)
    
    def _main_loop(self, stdscr) -> None:
        """Main curses loop."""
        self._stdscr = stdscr
        curses.curs_set(0)  # Hide cursor
        stdscr.nodelay(True)  # Non-blocking input
        stdscr.timeout(100)   # 100ms timeout
        
        # Initialize colors
        curses.start_color()
        curses.use_default_colors()
        curses.init_pair(1, curses.COLOR_GREEN, -1)   # Success
        curses.init_pair(2, curses.COLOR_RED, -1)     # Error
        curses.init_pair(3, curses.COLOR_YELLOW, -1)  # Warning
        curses.init_pair(4, curses.COLOR_CYAN, -1)    # Info
        curses.init_pair(5, curses.COLOR_MAGENTA, -1) # Header
        curses.init_pair(6, curses.COLOR_WHITE, curses.COLOR_BLUE)  # Selected
        
        self._height, self._width = stdscr.getmaxyx()
        
        # Register callbacks
        self._engine.register_callback('started', lambda e: None)
        self._engine.register_callback('stopped', lambda e: None)
        
        # Start update thread
        update_thread = threading.Thread(target=self._update_loop, daemon=True)
        update_thread.start()
        
        # Main input loop
        while self._state.running:
            self._draw()
            self._handle_input()
            time.sleep(0.05)
    
    def _update_loop(self) -> None:
        """Background update loop."""
        while self._state.running:
            try:
                self._last_stats = self._engine.get_session_stats()
                self._last_actions = self._engine.get_recent_actions(20)
                self._last_destinations = self._engine.get_destinations()
                self._state.last_update = time.time()
            except Exception as e:
                logger.debug(f"TUI update error: {e}")
            time.sleep(self._update_interval)
    
    def _draw(self) -> None:
        """Draw the UI."""
        if not self._stdscr:
            return
        
        self._stdscr.erase()
        self._height, self._width = self._stdscr.getmaxyx()
        
        # Draw header
        self._draw_header()
        
        # Draw tabs
        self._draw_tabs()
        
        # Draw content
        content_y = 4
        content_h = self._height - 5
        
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
        
        # Draw footer
        self._draw_footer()
        
        self._stdscr.refresh()
    
    def _draw_header(self) -> None:
        """Draw header bar."""
        title = " RELENTLESS IMAGE PERSISTENCE "
        state_str = "PAUSED" if self._state.paused else "RUNNING" if self._engine.get_state().running else "STOPPED"
        
        # Title
        self._stdscr.addstr(0, 0, title[:self._width], curses.color_pair(5) | curses.A_BOLD)
        
        # State
        state_color = curses.color_pair(1) if state_str == "RUNNING" else curses.color_pair(3)
        state_x = self._width - len(state_str) - 2
        if state_x > len(title) + 2:
            self._stdscr.addstr(0, state_x, f" [{state_str}] ", state_color | curses.A_BOLD)
        
        # Separator
        self._stdscr.hline(1, 0, '─', self._width)
    
    def _draw_tabs(self) -> None:
        """Draw tab bar."""
        x = 2
        for i, tab in enumerate(self.TABS):
            tab_str = f" {tab} "
            if i == self._state.selected_tab:
                self._stdscr.addstr(2, x, tab_str, curses.color_pair(6) | curses.A_BOLD)
            else:
                self._stdscr.addstr(2, x, tab_str)
            x += len(tab_str) + 1
        
        # Separator
        self._stdscr.hline(3, 0, '─', self._width)
    
    def _draw_footer(self) -> None:
        """Draw footer with keybindings."""
        footer_y = self._height - 1
        keys = [
            ("Tab/←/→", "Switch tabs"),
            ("Space", "Pause/Resume"),
            ("q", "Quit"),
            ("?", "Help"),
        ]
        
        if self._engine.get_state().running:
            keys.insert(2, ("e", "Emergency Stop"))
        
        x = 2
        for key, desc in keys:
            if x + len(key) + len(desc) + 4 >= self._width:
                break
            self._stdscr.addstr(footer_y, x, key, curses.A_BOLD)
            x += len(key) + 1
            self._stdscr.addstr(footer_y, x, desc)
            x += len(desc) + 3
    
    def _draw_status(self, y: int, h: int) -> None:
        """Draw status tab."""
        state = self._engine.get_state()
        stats = self._last_stats
        
        # Image info
        if state.current_image:
            img = state.current_image
            self._draw_line(y, f"Image: {img.path.name} ({img.width}x{img.height}, {img.size_bytes:,} bytes)")
            y += 1
        
        # Session stats
        self._draw_line(y, f"Session: {stats.get('session_duration', 0):.0f}s | "
                          f"Actions: {stats.get('actions_executed', 0)} | "
                          f"Success: {stats.get('successful_actions', 0)} | "
                          f"Failed: {stats.get('failed_actions', 0)} | "
                          f"Rate: {stats.get('success_rate', 0):.1%}")
        y += 1
        
        # Registry stats
        reg = stats.get('registry', {})
        self._draw_line(y, f"Destinations: {reg.get('enabled_destinations', 0)}/{reg.get('total_destinations', 0)} enabled")
        y += 1
        
        # By type
        by_type = reg.get('by_type', {})
        if by_type:
            type_str = " | ".join(f"{k}: {v['enabled']}/{v['total']}" for k, v in by_type.items())
            self._draw_line(y, f"Types: {type_str}")
            y += 1
        
        # Recent destinations/methods
        recent_dest = stats.get('recent_destinations', [])
        recent_methods = stats.get('recent_methods', [])
        if recent_dest:
            self._draw_line(y, f"Recent destinations: {', '.join(recent_dest[-5:])}")
            y += 1
        if recent_methods:
            self._draw_line(y, f"Recent methods: {', '.join(recent_methods[-5:])}")
            y += 1
        
        # Status message
        y += 1
        if state.running:
            if state.paused:
                self._draw_line(y, "PAUSED - Press Space to resume", curses.color_pair(3))
            else:
                self._draw_line(y, "RUNNING - Press Space to pause", curses.color_pair(1))
        else:
            self._draw_line(y, "STOPPED - Press Space to start", curses.color_pair(2))
    
    def _draw_destinations(self, y: int, h: int) -> None:
        """Draw destinations tab."""
        dests = self._last_destinations
        
        if not dests:
            self._draw_line(y, "No destinations discovered yet.")
            return
        
        # Group by type
        by_type = {}
        for d in dests:
            t = d['type']
            if t not in by_type:
                by_type[t] = []
            by_type[t].append(d)
        
        for dtype, items in by_type.items():
            if y >= self._height - 2:
                break
            self._draw_line(y, f"▼ {dtype.upper()} ({len(items)})", curses.A_BOLD | curses.color_pair(4))
            y += 1
            
            for d in items:
                if y >= self._height - 2:
                    break
                
                status = "●" if d['enabled'] and not d['excluded'] else "○"
                status_color = curses.color_pair(1) if d['enabled'] and not d['excluded'] else curses.color_pair(2)
                
                line = f"  {status} {d['name'][:self._width-10]}"
                self._stdscr.addstr(y, 0, line[:self._width-1])
                self._stdscr.addstr(y, 2, status, status_color)
                
                # Show stats
                if d['success_count'] or d['failure_count']:
                    total = d['success_count'] + d['failure_count']
                    rate = d['success_count'] / total if total > 0 else 0
                    stats_str = f" [{d['success_count']}/{total} {rate:.0%}]"
                    self._stdscr.addstr(y, self._width - len(stats_str) - 1, stats_str, curses.color_pair(4))
                
                y += 1
    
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
            icon = "✓" if status == 'success' else "✗" if status == 'failed' else "⟳"
            color = curses.color_pair(1) if status == 'success' else curses.color_pair(2) if status == 'failed' else curses.color_pair(3)
            
            line = f"  {icon} {a['destination'][:30]:30s} | {a['method']:20s} | {a['duration'] or 0:5.1f}s"
            self._stdscr.addstr(y, 0, line[:self._width-1])
            self._stdscr.addstr(y, 2, icon, color)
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
        
        # Destination type breakdown
        y += 1
        by_type = reg.get('by_type', {})
        if by_type:
            self._draw_line(y, "By Type:", curses.A_BOLD)
            y += 1
            for dtype, counts in by_type.items():
                if y >= self._height - 2:
                    break
                self._draw_line(y, f"  {dtype}: {counts['enabled']}/{counts['total']} enabled, {counts['excluded']} excluded")
                y += 1
    
    def _draw_config(self, y: int, h: int) -> None:
        """Draw configuration tab."""
        config = self._engine._config if hasattr(self._engine, '_config') else {}
        
        self._draw_line(y, "Configuration:", curses.A_BOLD | curses.color_pair(4))
        y += 1
        
        # Show key config values
        core = config.get('core', {})
        dest = config.get('destinations', {})
        sched = config.get('scheduling', {})
        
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
            "  Tab / →        Next tab",
            "  Shift+Tab / ←  Previous tab",
            "  Space          Pause/Resume",
            "  q / Ctrl+C     Quit",
            "  e              Emergency stop",
            "  ?              Toggle help",
            "  r              Refresh destinations",
            "  x              Exclude selected destination",
            "  d              Toggle dry-run mode",
            "",
            "TABS:",
            "  Status       - Current session status and image info",
            "  Destinations - Discovered destinations with stats",
            "  Actions      - Recent automation actions",
            "  Stats        - Session and registry statistics",
            "  Config       - Current configuration values",
            "",
            "DESCRIPTION:",
            "  This program persistently distributes an image across",
            "  various desktop destinations (clipboard, applications,",
            "  browsers, file system, notifications).",
            "",
            "  Press any key to return..."
        ]
        
        for i, line in enumerate(help_text):
            if y + i >= self._height - 1:
                break
            attr = curses.A_BOLD if line.endswith(':') or not line else 0
            if line.startswith('  '):
                attr |= curses.color_pair(4)
            self._draw_line(y + i, line, attr)
    
    def _draw_line(self, y: int, text: str, attr: int = 0) -> None:
        """Draw a line at position y."""
        if y >= self._height - 1:
            return
        try:
            self._stdscr.addstr(y, 0, text[:self._width-1], attr)
        except curses.error:
            pass
    
    def _handle_input(self) -> None:
        """Handle keyboard input."""
        try:
            key = self._stdscr.getch()
        except Exception:
            return
        
        if key == -1:
            return
        
        # Global keys
        if key in (ord('q'), ord('Q'), 3):  # q, Q, Ctrl+C
            self._state.running = False
            asyncio.run(self._engine.stop())
        
        elif key in (ord('?'),):  # Help
            self._state.show_help = not self._state.show_help
        
        elif key in (curses.KEY_RIGHT, ord('\t'), 9):  # Tab/Right
            if not self._state.show_help:
                self._state.selected_tab = (self._state.selected_tab + 1) % len(self.TABS)
        
        elif key in (curses.KEY_LEFT, curses.KEY_BTAB, 353):  # Left/Shift+Tab
            if not self._state.show_help:
                self._state.selected_tab = (self._state.selected_tab - 1) % len(self.TABS)
        
        elif key in (ord(' '),):  # Space
            if not self._state.show_help:
                if self._engine.get_state().running:
                    if self._state.paused:
                        asyncio.run(self._engine.resume())
                        self._state.paused = False
                    else:
                        asyncio.run(self._engine.pause())
                        self._state.paused = True
                else:
                    asyncio.run(self._engine.start())
        
        elif key in (ord('e'), ord('E')):  # Emergency stop
            if self._engine.get_state().running:
                asyncio.run(self._engine.emergency_stop())
                self._state.running = False
        
        elif key in (ord('r'), ord('R')):  # Refresh
            if not self._state.show_help:
                asyncio.run(self._engine._discovery.discover_all())
        
        elif key in (ord('d'), ord('D')):  # Toggle dry-run
            if not self._state.show_help:
                current = self._engine._executor._dry_run if self._engine._executor else False
                self._engine.set_dry_run(not current)
        
        elif key in (ord('x'), ord('X')):  # Exclude destination
            # Would need selection logic
            pass


def run_tui(engine: RelentlessEngine) -> None:
    """Run the TUI."""
    tui = TUI(engine)
    tui.run()