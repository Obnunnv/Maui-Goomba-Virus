"""
Command-line interface for Maui Goomba Virus (MGV) Automation.

CLI flags are applied as in-memory overrides; the user's config file is
never rewritten as a side effect of running the tool.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from ..core.engine import RelentlessEngine
from ..utils.logging import configure_logging, get_logger

logger = get_logger(__name__)

__version__ = '1.0.0'

if TYPE_CHECKING:
    from ..core.engine import RelentlessEngine


def _build_overrides(parsed: argparse.Namespace) -> dict:
    """Translate parsed CLI flags into config overrides (None = untouched)."""
    overrides: dict = {}

    def section(name: str) -> dict:
        return overrides.setdefault(name, {})

    if parsed.image:
        section('image')['source_path'] = parsed.image
    if parsed.dry_run:
        section('core')['dry_run'] = True
    if parsed.max_actions is not None:
        section('core')['max_actions_per_session'] = parsed.max_actions
    if parsed.min_delay is not None:
        section('core')['min_delay'] = parsed.min_delay
    if parsed.no_browser:
        section('destinations')['browser'] = False
    if parsed.no_notifications:
        section('destinations')['notifications'] = False
    if parsed.widgets:
        section('destinations')['widgets'] = True
    if parsed.log_level:
        section('core')['log_level'] = parsed.log_level
    return overrides


class CLI:
    """Command-line interface."""

    def __init__(self):
        self._engine: RelentlessEngine | None = None
        self._parser = self._create_parser()

    @property
    def _require_engine(self) -> RelentlessEngine:
        """Return the initialized engine or raise a clear error."""
        if self._engine is None:
            raise RuntimeError("Engine is not initialized")
        return self._engine

    def _create_parser(self) -> argparse.ArgumentParser:
        """Create argument parser."""
        parser = argparse.ArgumentParser(
            prog='mgv',
            description='Maui Goomba Virus (MGV) - Cross-platform desktop image persistence automation',
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog='''
Examples:
  mgv start --image ~/Pictures/photo.png   Run in background
  mgv status                               Is it running?
  mgv stop                                 Stop the background instance
  mgv --image ~/Pictures/photo.png         Run in foreground (Ctrl+C stops)
  mgv --image ~/Pictures/photo.png --dry-run
  mgv --image photo.png --tui
            '''
        )

        parser.add_argument(
            '--image', '-i',
            type=str,
            help='Path to source image (required)'
        )

        parser.add_argument(
            '--config', '-c',
            type=str,
            help='Path to configuration file'
        )

        parser.add_argument(
            '--dry-run', '-n',
            action='store_true',
            help='Run in dry-run mode (no actual actions)'
        )

        parser.add_argument(
            '--list-destinations', '-l',
            action='store_true',
            help='List discovered destinations and exit'
        )

        parser.add_argument(
            '--discover-only',
            action='store_true',
            help='Run discovery only and exit'
        )

        parser.add_argument(
            '--max-actions', '-m',
            type=int,
            help='Maximum actions per session (0 = unlimited)'
        )

        parser.add_argument(
            '--min-delay',
            type=float,
            help='Minimum delay between actions (seconds)'
        )

        parser.add_argument(
            '--log-level',
            choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'],
            default=None,
            help='Logging level'
        )

        parser.add_argument(
            '--no-browser',
            action='store_true',
            help='Disable browser automation'
        )

        parser.add_argument(
            '--no-notifications',
            action='store_true',
            help='Disable desktop notifications'
        )

        parser.add_argument(
            '--widgets',
            action='store_true',
            help='Enable widget destinations (desktop wallpaper)'
        )

        parser.add_argument(
            '--exclude', '-x',
            action='append',
            default=[],
            metavar='PATTERN',
            help='Exclude destinations whose id/name contains PATTERN (repeatable)'
        )

        parser.add_argument(
            '--tui',
            action='store_true',
            help='Run the curses text user interface'
        )

        subparsers = parser.add_subparsers(dest='command', help='Commands')

        # start command
        start_parser = subparsers.add_parser('start', help='Start MGV in background')
        start_parser.add_argument('--image', '-i', type=str, help='Path to source image')
        start_parser.add_argument('--config', '-c', type=str, help='Path to configuration file')
        start_parser.add_argument('--dry-run', '-n', action='store_true', help='Run in dry-run mode')
        start_parser.add_argument('--no-browser', action='store_true', help='Disable browser automation')
        start_parser.add_argument('--no-notifications', action='store_true', help='Disable desktop notifications')
        start_parser.add_argument('--widgets', action='store_true', help='Enable widget destinations (desktop wallpaper)')
        start_parser.add_argument('--max-actions', '-m', type=int, help='Maximum actions per session (0 = unlimited)')
        start_parser.add_argument('--min-delay', type=float, help='Minimum delay between actions (seconds)')
        start_parser.add_argument('--log-level', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'], help='Logging level')
        start_parser.add_argument('--exclude', '-x', action='append', default=[], metavar='PATTERN', help='Exclude destinations (repeatable)')
        start_parser.add_argument('--no-user-config', action='store_true', help='Ignore user config file')
        start_parser.add_argument('--tui', action='store_true', help='Run curses TUI instead of daemon mode')

        # stop command
        stop_parser = subparsers.add_parser('stop', help='Stop running MGV instance')
        stop_parser.add_argument('--force', action='store_true', help='Force kill if graceful stop fails')

        # status command
        subparsers.add_parser('status', help='Check if MGV is running')

        parser.add_argument(
            '--no-user-config',
            action='store_true',
            help='Ignore user config file (~/.config/mgv/config.yaml)'
        )

        parser.add_argument(
            '--daemon',
            action='store_true',
            help=argparse.SUPPRESS  # internal: spawned by `mgv start`
        )

        parser.add_argument(
            '--doctor',
            action='store_true',
            help='Report available integrations and configuration, then exit'
        )

        parser.add_argument(
            '--version',
            action='version',
            version=f'Maui Goomba Virus (MGV) {__version__}'
        )

        return parser

    async def run(self, args: list[str] | None = None) -> int:
        """Run the CLI."""
        parsed = self._parser.parse_args(args)

        # Configure logging early
        configure_logging(level=parsed.log_level or 'INFO')

        # Handle config
        config_path = Path(parsed.config).expanduser() if parsed.config else None

        # Build in-memory overrides from CLI flags.
        overrides = _build_overrides(parsed)

        # Diagnostics run before any engine initialization (no side effects).
        if parsed.doctor:
            from .doctor import run_doctor
            return await run_doctor(config_path, use_user_config=not parsed.no_user_config)

        # Commands that need no engine in this process.
        if parsed.command == 'stop':
            return await self._stop(parsed.force)
        if parsed.command == 'status':
            return await self._status()
        if parsed.command == 'start':
            return await self._start(parsed)

        # Create engine with overrides applied before initialization.
        self._engine = RelentlessEngine(config_path, use_user_config=not parsed.no_user_config)
        self._engine.apply_overrides(overrides)
        if not await self._engine.initialize():
            error = self._engine.get_state().error
            logger.error(f"Failed to create engine: {error or 'unknown error'}")
            await self._engine.cleanup()
            return 1

        # Apply destination exclusions from CLI.
        if parsed.exclude and self._engine.get_destinations(enabled_only=False):
            for pattern in parsed.exclude:
                matched = self._engine.exclude_destination_by_name(pattern)
                for dest_id in matched:
                    print(f"Excluded destination matching {pattern!r}: {dest_id}")

        try:
            if parsed.list_destinations:
                return await self._list_destinations()

            if parsed.discover_only:
                return await self._discover_only()

            # Run main loop (default behavior when no subcommand)
            return await self._run_main(daemon=parsed.daemon)

        finally:
            await self._engine.cleanup()

    async def _list_destinations(self) -> int:
        """List discovered destinations."""
        engine = self._require_engine
        print("\nDiscovering destinations...")
        await engine.discover()

        dests = engine.get_destinations(enabled_only=False)

        if not dests:
            print("No destinations found.")
            return 0

        print(f"\nFound {len(dests)} destinations:\n")

        # Group by type
        by_type: dict[str, list[dict]] = {}
        for d in dests:
            t = d['type']
            if t not in by_type:
                by_type[t] = []
            by_type[t].append(d)

        for dtype, items in sorted(by_type.items()):
            print(f"  {dtype.upper()} ({len(items)}):")
            for d in items:
                status = "+" if d['enabled'] and not d['excluded'] else "-"
                print(f"    [{status}] {d['name']}")
                print(f"        ID: {d['id']}")
                print(f"        App: {d['application']}")
                print(f"        Methods: {', '.join(d['methods']) or '(none)'}")
                print(f"        Confidence: {d['confidence']:.0%}")
                if d['success_count'] or d['failure_count']:
                    total = d['success_count'] + d['failure_count']
                    rate = d['success_count'] / total if total > 0 else 0
                    print(f"        Stats: {d['success_count']}/{total} ({rate:.0%})")
                print()

        return 0

    async def _discover_only(self) -> int:
        """Run discovery only."""
        engine = self._require_engine
        print("Running discovery...")
        count = await engine.discover()
        print(f"Discovered {count} new destinations")
        return 0

    async def _run_main(self, daemon: bool = False) -> int:
        """Run main automation loop.

        In daemon mode (internal ``--daemon`` flag, spawned by ``mgv start``)
        this process publishes its PID so ``mgv stop``/``mgv status`` can
        control it. Engine SIGTERM/SIGINT handlers perform the clean stop.
        """
        engine = self._require_engine
        if not daemon:
            print("\nStarting Maui Goomba Virus (MGV) Automation")
            print("Press Ctrl+C to stop\n")

        # Register callbacks for status updates
        engine.register_callback('started', self._on_started)
        engine.register_callback('stopped', self._on_stopped)
        engine.register_callback('paused', self._on_paused)
        engine.register_callback('resumed', self._on_resumed)

        # Start engine
        if not await engine.start():
            logger.error("Failed to start engine")
            return 1

        if daemon:
            from ..utils.pid import remove_pid, write_pid
            write_pid(os.getpid())
            print(f"MGV daemon running (PID {os.getpid()})")

        # Wait for shutdown (signal handlers call engine.stop()).
        try:
            await engine.wait_for_shutdown()
        except KeyboardInterrupt:
            print("\n\nInterrupted, stopping...")
            await engine.stop()
        finally:
            if daemon:
                from ..utils.pid import remove_pid
                remove_pid()

        # Print final stats
        self._print_final_stats()

        return 0

    def _on_started(self, engine: RelentlessEngine) -> None:
        print("Engine started. Distributing image...")

    def _on_stopped(self, engine: RelentlessEngine) -> None:
        print("Engine stopped.")

    def _on_paused(self, engine: RelentlessEngine) -> None:
        print("Engine paused.")

    def _on_resumed(self, engine: RelentlessEngine) -> None:
        print("Engine resumed.")

    def _print_final_stats(self) -> None:
        """Print final session statistics."""
        engine = self._require_engine
        stats = engine.get_session_stats()

        print("\n" + "=" * 50)
        print("SESSION STATISTICS")
        print("=" * 50)
        print(f"Duration: {stats.get('session_duration', 0):.1f}s")
        print(f"Actions executed: {stats.get('actions_executed', 0)}")
        print(f"Successful: {stats.get('successful_actions', 0)}")
        print(f"Failed: {stats.get('failed_actions', 0)}")
        print(f"Skipped (duplicates): {stats.get('skipped_actions', 0)}")
        print(f"Success rate: {stats.get('success_rate', 0):.1%}")
        print(f"Destinations discovered: {stats.get('registry', {}).get('total_destinations', 0)}")
        print(f"Enabled destinations: {stats.get('registry', {}).get('enabled_destinations', 0)}")

        # Recent actions
        recent = engine.get_recent_actions(10)
        if recent:
            print("\nRecent actions:")
            for a in recent:
                status_icon = "+" if a['status'] == 'success' else "x" if a['status'] == 'failed' else "~"
                duration_str = f"{a['duration']:.1f}s" if a['duration'] is not None else "N/A"
                print(f"  {status_icon} {a['destination']} via {a['method']} ({duration_str})")


    # ------------------------------------------------------------------
    # Lifecycle commands: start / stop / status
    # ------------------------------------------------------------------

    async def _start(self, parsed: argparse.Namespace) -> int:
        """Start MGV as a detached background daemon."""
        from ..utils.pid import get_running_pid

        existing = get_running_pid()
        if existing:
            print(f"MGV is already running (PID {existing}). Use 'mgv stop' first.")
            return 1

        if parsed.tui:
            # Interactive TUI runs in the foreground.
            from .tui import run_tui_app
            return await run_tui_app(
                Path(parsed.config).expanduser() if parsed.config else None,
                _build_overrides(parsed),
                exclude=parsed.exclude,
                use_user_config=not parsed.no_user_config,
            )

        log_file = Path.home() / '.local' / 'share' / 'mgv' / 'daemon.out'
        log_file.parent.mkdir(parents=True, exist_ok=True)

        # Fully detach the child from this terminal/session so it survives
        # the parent and ignores terminal Ctrl+C.
        popen_kwargs: dict = {}
        if os.name == 'nt':
            # getattr: the constants only exist on Windows builds.
            popen_kwargs['creationflags'] = (
                getattr(subprocess, 'DETACHED_PROCESS', 0)
                | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
            )
        else:
            popen_kwargs['start_new_session'] = True

        with open(log_file, 'ab') as out:
            child = subprocess.Popen(
                [sys.executable, '-m', 'src.ui.cli', '--daemon',
                 *self._daemon_flags(parsed)],
                stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                **popen_kwargs,
            )

        # Readiness: the daemon writes its PID file once the engine runs.
        from ..utils.pid import get_running_pid as _get_pid
        for _ in range(120):  # up to 30s
            await asyncio.sleep(0.25)
            if child.poll() is not None:
                print("❌ MGV failed to start. Last output:")
                self._print_tail(log_file)
                return 1
            if _get_pid():
                print(f"✅ MGV is running in the background (PID {_get_pid()}).")
                print("   Stop it with: mgv stop")
                return 0
        print("❌ MGV did not become ready in time. Last output:")
        self._print_tail(log_file)
        return 1

    @staticmethod
    def _daemon_flags(parsed: argparse.Namespace) -> list[str]:
        """Translate start flags into CLI args for the daemon child process."""
        flags: list[str] = []
        if parsed.image:
            flags += ['--image', parsed.image]
        if parsed.config:
            flags += ['--config', parsed.config]
        if parsed.dry_run:
            flags.append('--dry-run')
        if parsed.no_browser:
            flags.append('--no-browser')
        if parsed.no_notifications:
            flags.append('--no-notifications')
        if parsed.widgets:
            flags.append('--widgets')
        if parsed.max_actions is not None:
            flags += ['--max-actions', str(parsed.max_actions)]
        if parsed.min_delay is not None:
            flags += ['--min-delay', str(parsed.min_delay)]
        if parsed.log_level:
            flags += ['--log-level', parsed.log_level]
        if parsed.no_user_config:
            flags.append('--no-user-config')
        for pattern in parsed.exclude:
            flags += ['--exclude', pattern]
        return flags

    @staticmethod
    def _print_tail(log_file: Path, lines: int = 5) -> None:
        try:
            content = log_file.read_text(errors='replace').splitlines()
            for line in content[-lines:]:
                print(f"   {line}")
            if not content:
                print(f"   (no output; full log: {log_file})")
        except OSError:
            print(f"   (could not read log file: {log_file})")

    async def _stop(self, force: bool) -> int:
        """Stop the running MGV instance."""
        from ..utils.pid import get_running_pid, remove_pid, stop_process

        pid = get_running_pid()
        if pid is None:
            print("MGV is not running.")
            return 0

        print(f"Stopping MGV (PID {pid})...")
        if stop_process(pid, force):
            remove_pid()
            print("MGV stopped.")
            return 0
        print("Failed to stop MGV (try: mgv stop --force).")
        return 1

    async def _status(self) -> int:
        """Check whether MGV is running."""
        from ..utils.pid import get_running_pid

        pid = get_running_pid()
        if pid:
            print(f"MGV is running (PID {pid}). Stop it with: mgv stop")
            return 0
        print("MGV is not running.")
        return 1


async def main(args: list[str] | None = None) -> int:
    """Main entry point."""
    cli = CLI()
    try:
        return await cli.run(args)
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130


def cli_entry() -> int:
    """Synchronous entry point for the installed console script."""
    try:
        return asyncio.run(main())
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    sys.exit(cli_entry())
