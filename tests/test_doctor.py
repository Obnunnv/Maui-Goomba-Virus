"""
Tests for the --doctor diagnostic command.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest

import src.config.manager as config_manager_module
from src.ui.doctor import collect_report, run_doctor


@pytest.fixture(autouse=True)
def reset_singleton():
    config_manager_module.reset_config_manager()
    yield
    config_manager_module.reset_config_manager()


class TestDoctorReport:
    """Report contents and robustness."""

    @pytest.mark.asyncio
    async def test_report_contains_all_sections(self, tmp_path):
        report = await collect_report(tmp_path / 'none.yaml', use_user_config=False)
        for section in ('Platform', 'Python dependencies', 'Clipboard',
                        'Window & keystroke automation', 'Browser automation',
                        'Wallpaper destination', 'Configuration'):
            assert section in report, f"missing section: {section}"

    @pytest.mark.asyncio
    async def test_report_flags_missing_image(self, tmp_path):
        report = await collect_report(tmp_path / 'none.yaml', use_user_config=False)
        assert 'image source_path not set' in report

    @pytest.mark.asyncio
    async def test_report_flags_validation_errors(self, tmp_path):
        import yaml
        config_path = tmp_path / 'bad.yaml'
        config_path.write_text(yaml.dump({
            'core': {'min_delay': -1},
            'image': {'source_path': str(tmp_path / 'missing.png')},
        }))
        report = await collect_report(config_path, use_user_config=False)
        assert 'validation issue' in report
        assert 'min_delay' in report

    @pytest.mark.asyncio
    async def test_report_with_missing_config_file(self, tmp_path):
        """A nonexistent config falls back to built-in defaults without crashing."""
        report = await collect_report(tmp_path / 'none.yaml', use_user_config=False)
        assert 'config loaded' in report
        assert 'not set' in report  # built-in default has no source image

    @pytest.mark.asyncio
    async def test_report_survives_broken_config_dir(self, tmp_path):
        """A config path under a file (not a dir) must not crash the report."""
        blocker = tmp_path / 'afile'
        blocker.write_text('x')
        report = await collect_report(blocker / 'nested.yaml', use_user_config=False)
        assert 'Relentless Image Persistence' in report

    @pytest.mark.asyncio
    async def test_run_doctor_always_zero(self, capsys):
        code = await run_doctor(use_user_config=False)
        assert code == 0
        out = capsys.readouterr().out
        assert 'Diagnostic Report' in out

    @pytest.mark.asyncio
    async def test_linux_tool_lines(self):
        with patch('src.ui.doctor.get_current_platform') as mock_platform, \
             patch('src.ui.doctor.shutil.which') as mock_which:
            from src.core.types import Platform
            mock_platform.return_value = Platform.LINUX
            mock_which.side_effect = lambda t: f'/bin/{t}' if t in ('xdotool', 'xclip') else None
            report = await collect_report(use_user_config=False)
        assert '[x] xdotool' in report
        assert '[x] xclip' in report
        assert '[ ] wmctrl' in report

    @pytest.mark.asyncio
    async def test_unknown_platform_report(self):
        with patch('src.ui.doctor.get_current_platform') as mock_platform:
            from src.core.types import Platform
            mock_platform.return_value = Platform.UNKNOWN
            report = await collect_report(use_user_config=False)
        assert 'no clipboard implementation' in report


class TestCliDoctorFlag:
    """The --doctor flag short-circuits before engine creation."""

    @pytest.mark.asyncio
    async def test_doctor_flag_runs_doctor(self, capsys):
        from src.ui.cli import CLI
        cli = CLI()
        code = await cli.run(['--doctor', '--no-user-config'])
        assert code == 0
        out = capsys.readouterr().out
        assert 'Diagnostic Report' in out

    @pytest.mark.asyncio
    async def test_doctor_does_not_create_engine(self):
        from src.ui import cli as cli_module
        cli = cli_module.CLI()
        with patch.object(cli_module.RelentlessEngine, '__init__') as mock_engine_init:
            code = await cli.run(['--doctor', '--no-user-config'])
        assert code == 0
        mock_engine_init.assert_not_called()
        assert cli._engine is None
