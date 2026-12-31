"""
Command-line interface for Relentless Image Persistence Automation.

CLI flags are applied as in-memory overrides; the user's config file is
never rewritten as a side effect of running the tool.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from ..core.engine import RelentlessEngine
from ..utils.logging import configure_logging, get_logger

logger = get_logger(__name__)

__version__ = '1.1.0'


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
            prog='relentless',
            description='Relentless Image Persistence Automation',
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog='''
Examples:
  relentless --image ~/Pictures/photo.png
  relentless --image ~/Pictures/photo.png --dry-run
  relentless --config ~/.config/relentless/config.yaml
  relentless --list-destinations
  relentless --image photo.png --tui
  relentless --image photo.png --exclude slack --exclude "My Browser"
            '''
        )

        parser.add_argument(
            '--image', '-i',
            type=str,
            help='Path to source image'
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

        parser.add_argument(
            '--no-user-config',
            action='store_true',
            help='Ignore ~/.config/relentless-image-persistence/config.yaml'
        )

        parser.add_argument(
            '--doctor',
            action='store_true',
            help='Report available integrations and configuration, then exit'
        )

        parser.add_argument(
            '--version',
            action='version',
            version=f'Relentless Image Persistence {__version__}'
        )

        return parser

    async def run(self, args: list[str] | None = None) -> int:
        """Run the CLI."""
        parsed = self._parser.parse_args(args)

        # Configure logging early
        configure_logging(level=parsed.log_level or 'INFO')

        # Handle config
        config_path = Path(parsed.config).expanduser() if parsed.config else None

        # Diagnostics run before any engine initialization (no side effects).
        if parsed.doctor:
            from .doctor import run_doctor
            return await run_doctor(config_path, use_user_config=not parsed.no_user_config)

        # Build in-memory overrides from CLI flags.
        overrides = _build_overrides(parsed)

        if parsed.tui:
            return await self._run_tui(config_path, overrides, parsed.exclude,
                                       use_user_config=not parsed.no_user_config)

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

            # Run main loop
            return await self._run_main()

        finally:
            await self._engine.cleanup()

    async def _run_tui(self, config_path: Path | None, overrides: dict,
                      exclude: list[str], use_user_config: bool = True) -> int:
        """Run the curses TUI with the engine on a dedicated event loop."""
        if not sys.stdout.isatty():
            print("Error: --tui requires an interactive terminal. Use the default CLI mode.",
                  file=sys.stderr)
            return 2

        from .tui import run_tui_app
        return await run_tui_app(config_path, overrides, exclude,
                                 use_user_config=use_user_config)

    async def _list_destinations(self) -> int:
        """List discovered destinations."""
        print("\nDiscovering destinations...")
        await self._require_engine.discover()

        dests = self._require_engine.get_destinations(enabled_only=False)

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
        print("Running discovery...")
        count = await self._require_engine.discover()
        print(f"Discovered {count} new destinations")
        return 0

    async def _run_main(self) -> int:
        """Run main automation loop."""
        print("\nStarting Relentless Image Persistence Automation")
        print("Press Ctrl+C to stop\n")

        # Register callbacks for status updates
        self._require_engine.register_callback('started', self._on_started)
        self._require_engine.register_callback('stopped', self._on_stopped)
        self._require_engine.register_callback('paused', self._on_paused)
        self._require_engine.register_callback('resumed', self._on_resumed)

        # Start engine
        if not await self._require_engine.start():
            logger.error("Failed to start engine")
            return 1

        # Wait for shutdown (signal handlers call engine.stop()).
        try:
            await self._require_engine.wait_for_shutdown()
        except KeyboardInterrupt:
            # Fallback when signal handling is unavailable.
            print("\n\nInterrupted, stopping...")
            await self._require_engine.stop()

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
        engine = self._engine
        if engine is None:
            return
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
        recent = self._require_engine.get_recent_actions(10)
        if recent:
            print("\nRecent actions:")
            icons = {'success': '+', 'failed': 'x', 'skipped': '~'}
            for a in recent:
                status_icon = icons.get(a['status'], '?')
                duration_str = f"{a['duration']:.1f}s" if a['duration'] is not None else "N/A"
                error_str = f" - {a['error']}" if a.get('error') else ""
                print(f"  {status_icon} {a['destination']} via {a['method']} ({duration_str}){error_str}")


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
