"""
Tests for the command-line interface.

Covers argument parsing, override translation (including the falsy-value
regressions where 0/0.0 were ignored), and an end-to-end dry-run session
through the real CLI against a temporary config.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

import src.config.manager as config_manager_module
from src.ui.cli import CLI, _build_overrides, cli_entry


@pytest.fixture(autouse=True)
def reset_singleton():
    config_manager_module.reset_config_manager()
    yield
    config_manager_module.reset_config_manager()


@pytest.fixture
def image_file(tmp_path):
    from PIL import Image
    path = tmp_path / 'cli-test.png'
    Image.new('RGB', (8, 8), (1, 2, 3)).save(path, 'PNG')
    return path


def base_config(tmp_path, image_file, **extra):
    config = {
        'core': {
            'min_delay': 0.01, 'normal_delay_min': 0.01, 'normal_delay_max': 0.02,
            'long_delay_min': 0.02, 'long_delay_max': 0.03, 'long_delay_probability': 0.0,
            'max_actions_per_session': 2, 'dry_run': True, 'log_level': 'ERROR',
            'persist_logs': False, 'log_dir': str(tmp_path / 'logs'),
        },
        'image': {'source_path': str(image_file), 'copy_on_startup': False},
        'destinations': {
            'clipboard': False, 'applications': False, 'browser': False,
            'file_system': True, 'notifications': False, 'widgets': False,
        },
        'discovery': {'scan_interval': 0, 'cache_enabled': False,
                      'cache_path': str(tmp_path / 'cache.json')},
        'clipboard': {'monitor': False},
        'scheduling': {'pause_on_user_activity': False, 'randomize': False, 'jitter': 0.0},
        'file_system': {'output_dir': str(tmp_path / 'out'), 'skip_duplicates': True,
                        'max_files': 10},
    }
    for section, values in extra.items():
        config.setdefault(section, {}).update(values)
    path = tmp_path / 'config.yaml'
    path.write_text(yaml.dump(config))
    return path


class TestParser:
    """Argument parsing."""

    def test_basic_flags(self):
        cli = CLI()
        parsed = cli._parser.parse_args(['--image', 'x.png', '--dry-run', '-m', '5'])
        assert parsed.image == 'x.png'
        assert parsed.dry_run is True
        assert parsed.max_actions == 5

    def test_exclude_repeatable(self):
        cli = CLI()
        parsed = cli._parser.parse_args(['-x', 'slack', '-x', 'My Browser'])
        assert parsed.exclude == ['slack', 'My Browser']

    def test_version(self, capsys):
        cli = CLI()
        with pytest.raises(SystemExit) as exc:
            cli._parser.parse_args(['--version'])
        assert exc.value.code == 0


class TestBuildOverrides:
    """CLI flag -> config override translation."""

    def _ns(self, **kwargs):
        defaults = dict(
            image=None, dry_run=False, max_actions=None, min_delay=None,
            no_browser=False, no_notifications=False, widgets=False, log_level=None,
        )
        defaults.update(kwargs)
        return MagicMock(**defaults)

    def test_image_override(self):
        overrides = _build_overrides(self._ns(image='/x.png'))
        assert overrides['image']['source_path'] == '/x.png'

    def test_max_actions_zero_is_respected(self):
        """Regression: `if parsed.max_actions:` dropped an explicit 0."""
        overrides = _build_overrides(self._ns(max_actions=0))
        assert overrides['core']['max_actions_per_session'] == 0

    def test_min_delay_zero_is_respected(self):
        """Regression: `if parsed.min_delay:` dropped an explicit 0.0."""
        overrides = _build_overrides(self._ns(min_delay=0.0))
        assert overrides['core']['min_delay'] == 0.0

    def test_no_flags_no_overrides(self):
        overrides = _build_overrides(self._ns())
        assert overrides == {}

    def test_disable_flags(self):
        overrides = _build_overrides(self._ns(no_browser=True, no_notifications=True))
        assert overrides['destinations']['browser'] is False
        assert overrides['destinations']['notifications'] is False

    def test_widgets_enable(self):
        overrides = _build_overrides(self._ns(widgets=True))
        assert overrides['destinations']['widgets'] is True


class TestCliIntegration:
    """End-to-end CLI runs with a temporary config (dry-run + real FS)."""

    @pytest.mark.asyncio
    async def test_list_destinations(self, tmp_path, image_file, capsys):
        config_path = base_config(tmp_path, image_file)
        cli = CLI()
        code = await cli.run([
            '--config', str(config_path), '--no-user-config',
            '--image', str(image_file), '--list-destinations',
        ])
        out = capsys.readouterr().out
        assert code == 0
        assert 'FILE_SYSTEM' in out
        assert 'fs_output_dir' in out

    @pytest.mark.asyncio
    async def test_dry_run_session_completes(self, tmp_path, image_file, capsys):
        config_path = base_config(tmp_path, image_file, core={'max_actions_per_session': 3})
        cli = CLI()
        code = await cli.run([
            '--config', str(config_path), '--no-user-config',
            '--image', str(image_file),
        ])
        out = capsys.readouterr().out
        assert code == 0
        assert 'SESSION STATISTICS' in out
        assert 'Actions executed: 3' in out

    @pytest.mark.asyncio
    async def test_real_session_writes_files(self, tmp_path, image_file):
        config_path = base_config(
            tmp_path, image_file,
            core={'max_actions_per_session': 4, 'dry_run': False},
        )
        cli = CLI()
        code = await cli.run([
            '--config', str(config_path), '--no-user-config',
            '--image', str(image_file),
        ])
        assert code == 0
        written = list((tmp_path / 'out').glob('relentless_*.png'))
        assert len(written) == 1  # duplicates skipped
        assert written[0].read_bytes() == image_file.read_bytes()

    @pytest.mark.asyncio
    async def test_exclude_flag(self, tmp_path, image_file, capsys):
        config_path = base_config(tmp_path, image_file)
        cli = CLI()
        code = await cli.run([
            '--config', str(config_path), '--no-user-config',
            '--image', str(image_file), '--exclude', 'nonexistent-pattern',
            '--list-destinations',
        ])
        assert code == 0  # no match is not an error

    @pytest.mark.asyncio
    async def test_missing_image_fails_gracefully(self, tmp_path, capsys):
        config_path = base_config(tmp_path, tmp_path / 'missing.png')
        cli = CLI()
        code = await cli.run([
            '--config', str(config_path), '--no-user-config',
            '--image', str(tmp_path / 'missing.png'), '--list-destinations',
        ])
        assert code == 1

    @pytest.mark.asyncio
    async def test_user_config_not_modified(self, tmp_path, image_file):
        """Running the CLI must never rewrite any config file as a side effect."""
        config_path = base_config(tmp_path, image_file)
        config_before = config_path.read_text()

        cli = CLI()
        with patch.object(config_manager_module.ConfigManager, 'save_user_config') as mock_save:
            code = await cli.run([
                '--config', str(config_path), '--no-user-config',
                '--image', str(image_file), '--list-destinations',
            ])
        assert code == 0
        mock_save.assert_not_called()
        # The config file on disk is untouched.
        assert config_path.read_text() == config_before


class TestCliEntry:
    """Synchronous console-script entry point."""

    def test_cli_entry_runs_and_returns_code(self):
        # cli_entry uses asyncio.run internally; mock the async main.
        with patch('src.ui.cli.main', new=AsyncMock(return_value=0)) as mock_main:
            code = cli_entry()
        assert code == 0
        mock_main.assert_awaited_once()
