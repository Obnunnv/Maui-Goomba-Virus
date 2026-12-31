"""
Command-line interface for Relentless Image Persistence Automation.
"""
from __future__ import annotations
import asyncio
import sys
from pathlib import Path
from typing import Optional, List
import argparse

from ..core.engine import create_engine, RelentlessEngine
from ..config.manager import load_config, get_config_manager
from ..utils.logging import configure_logging, get_logger


logger = get_logger(__name__)


class CLI:
    """Command-line interface."""
    
    def __init__(self):
        self._engine: Optional[RelentlessEngine] = None
        self._parser = self._create_parser()
    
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
            help='Maximum actions per session'
        )
        
        parser.add_argument(
            '--min-delay',
            type=float,
            help='Minimum delay between actions (seconds)'
        )
        
        parser.add_argument(
            '--log-level',
            choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'],
            default='INFO',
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
            '--version',
            action='version',
            version='Relentless Image Persistence 1.0.0'
        )
        
        return parser
    
    async def run(self, args: Optional[List[str]] = None) -> int:
        """Run the CLI."""
        parsed = self._parser.parse_args(args)
        
        # Configure logging early
        configure_logging(level=parsed.log_level)
        
        # Handle config
        config_path = Path(parsed.config) if parsed.config else None
        
        # Load base config
        config_manager = get_config_manager(config_path)
        config = config_manager.load()
        
        # Override with CLI args
        if parsed.image:
            config.setdefault('image', {})['source_path'] = parsed.image
        if parsed.dry_run:
            config.setdefault('core', {})['dry_run'] = True
        if parsed.max_actions:
            config.setdefault('core', {})['max_actions_per_session'] = parsed.max_actions
        if parsed.min_delay:
            config.setdefault('core', {})['min_delay'] = parsed.min_delay
        if parsed.no_browser:
            config.setdefault('destinations', {})['browser'] = False
        if parsed.no_notifications:
            config.setdefault('destinations', {})['notifications'] = False
        
        # Save merged config
        config_manager.save_user_config(config)
        
        # Create engine
        self._engine = await create_engine(config_path)
        if not self._engine:
            logger.error("Failed to create engine")
            return 1
        
        try:
            if parsed.list_destinations:
                return await self._list_destinations()
            
            if parsed.discover_only:
                return await self._discover_only()
            
            # Run main loop
            return await self._run_main()
            
        finally:
            await self._engine.cleanup()
    
    async def _list_destinations(self) -> int:
        """List discovered destinations."""
        print("\nDiscovering destinations...")
        await self._engine._discovery.discover_all()
        
        dests = self._engine.get_destinations()
        
        if not dests:
            print("No destinations found.")
            return 0
        
        print(f"\nFound {len(dests)} destinations:\n")
        
        # Group by type
        by_type = {}
        for d in dests:
            t = d['type']
            if t not in by_type:
                by_type[t] = []
            by_type[t].append(d)
        
        for dtype, items in by_type.items():
            print(f"  {dtype.upper()} ({len(items)}):")
            for d in items:
                status = "✓" if d['enabled'] and not d['excluded'] else "✗"
                print(f"    {status} {d['name']}")
                print(f"        ID: {d['id']}")
                print(f"        App: {d['application']}")
                print(f"        Methods: {', '.join(d['methods'])}")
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
        count = await self._engine._discovery.discover_all()
        print(f"Discovered {count} new destinations")
        return 0
    
    async def _run_main(self) -> int:
        """Run main automation loop."""
        print("\nStarting Relentless Image Persistence Automation")
        print("Press Ctrl+C to stop\n")
        
        # Register callbacks for status updates
        self._engine.register_callback('started', self._on_started)
        self._engine.register_callback('stopped', self._on_stopped)
        self._engine.register_callback('paused', self._on_paused)
        self._engine.register_callback('resumed', self._on_resumed)
        
        # Start engine
        if not await self._engine.start():
            logger.error("Failed to start engine")
            return 1
        
        # Wait for shutdown
        try:
            await self._engine.wait_for_shutdown()
        except KeyboardInterrupt:
            print("\n\nInterrupted, stopping...")
            await self._engine.stop()
        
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
        stats = self._engine.get_session_stats()
        
        print("\n" + "=" * 50)
        print("SESSION STATISTICS")
        print("=" * 50)
        print(f"Duration: {stats.get('session_duration', 0):.1f}s")
        print(f"Actions executed: {stats.get('actions_executed', 0)}")
        print(f"Successful: {stats.get('successful_actions', 0)}")
        print(f"Failed: {stats.get('failed_actions', 0)}")
        print(f"Success rate: {stats.get('success_rate', 0):.1%}")
        print(f"Destinations discovered: {stats.get('registry', {}).get('total_destinations', 0)}")
        print(f"Enabled destinations: {stats.get('registry', {}).get('enabled_destinations', 0)}")
        
        # Recent actions
        recent = self._engine.get_recent_actions(10)
        if recent:
            print("\nRecent actions:")
            for a in recent:
                status_icon = "✓" if a['status'] == 'success' else "✗"
                duration_str = f"{a['duration']:.1f}s" if a['duration'] is not None else "N/A"
                print(f"  {status_icon} {a['destination']} via {a['method']} ({duration_str})")


async def main(args: Optional[List[str]] = None) -> int:
    """Main entry point."""
    cli = CLI()
    return await cli.run(args)


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))