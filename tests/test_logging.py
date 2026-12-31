"""
Tests for logging utilities.

Covers handler configuration/reconfiguration (no fd leaks), JSON output,
action-log bounding and graceful behavior when the log directory is not
writable.
"""
from __future__ import annotations

import json
import logging

import pytest

from src.utils.logging import (
    ActionLogger,
    ColoredFormatter,
    JSONFormatter,
    LogManager,
    get_logger,
)


@pytest.fixture(autouse=True)
def clean_logging():
    """Restore root logger state after each test."""
    root = logging.getLogger()
    old_handlers = list(root.handlers)
    old_level = root.level
    yield
    for handler in list(root.handlers):
        try:
            handler.close()
        except Exception:
            pass
        root.removeHandler(handler)
    for handler in old_handlers:
        root.addHandler(handler)
    root.setLevel(old_level)
    # Reset the LogManager singleton state.
    LogManager._instance = None


class TestConfigure:
    """LogManager.configure behavior."""

    def test_creates_file_handlers(self, tmp_path):
        log_dir = tmp_path / 'logs'
        LogManager().configure(log_dir=log_dir, level='INFO', console=False, json_logs=True)
        root = logging.getLogger()
        types = [type(h).__name__ for h in root.handlers]
        assert 'RotatingFileHandler' in types
        assert (log_dir / 'relentless_' ).exists() or any(
            p.name.startswith('relentless_') for p in log_dir.iterdir()
        )

    def test_reconfigure_closes_old_handlers(self, tmp_path):
        LogManager().configure(log_dir=tmp_path / 'l1', console=False, json_logs=False)
        root = logging.getLogger()
        first_handlers = list(root.handlers)
        assert first_handlers

        LogManager().configure(log_dir=tmp_path / 'l2', console=False, json_logs=False)
        # Old handlers were removed from the root logger.
        for h in first_handlers:
            assert h not in root.handlers

    def test_json_logs_disabled(self, tmp_path):
        LogManager().configure(log_dir=tmp_path / 'l', console=False, json_logs=False)
        root = logging.getLogger()
        json_handlers = [h for h in root.handlers if isinstance(h.formatter, JSONFormatter)]
        assert json_handlers == []

    def test_unwritable_log_dir_does_not_crash(self, tmp_path):
        blocker = tmp_path / 'not-a-dir'
        blocker.write_text('i am a file')
        mgr = LogManager()
        # mkdir on a path whose parent is a file raises NotADirectoryError (OSError).
        mgr.configure(log_dir=blocker / 'sub', console=False, json_logs=True)
        assert mgr._log_dir is None
        # App keeps working: logging still functions via console/root.
        get_logger('test').info('still logging')

    def test_console_handler_added(self, tmp_path):
        LogManager().configure(log_dir=tmp_path / 'l', console=True, json_logs=False)
        root = logging.getLogger()
        console_handlers = [h for h in root.handlers if type(h).__name__ == 'StreamHandler']
        assert console_handlers, "console handler missing"

    def test_console_disabled(self, tmp_path):
        LogManager().configure(log_dir=tmp_path / 'l', console=False, json_logs=False)
        root = logging.getLogger()
        console_handlers = [h for h in root.handlers if type(h).__name__ == 'StreamHandler']
        assert console_handlers == []


class TestJSONFormatter:
    """Structured JSON log output."""

    def test_formats_record(self):
        formatter = JSONFormatter()
        record = logging.LogRecord(
            name='test.logger', level=logging.INFO, pathname='x.py', lineno=1,
            msg='hello %s', args=('world',), exc_info=None,
        )
        output = formatter.format(record)
        data = json.loads(output)
        assert data['level'] == 'INFO'
        assert data['logger'] == 'test.logger'
        assert data['message'] == 'hello world'
        assert data['line'] == 1

    def test_includes_context_when_present(self):
        formatter = JSONFormatter()
        record = logging.LogRecord(
            name='t', level=logging.WARNING, pathname='x', lineno=2,
            msg='ctx', args=(), exc_info=None,
        )
        record.ctx = {'dest': 'clipboard'}  # type: ignore[attr-defined]
        data = json.loads(formatter.format(record))
        assert data['extra'] == {'dest': 'clipboard'}

    def test_non_serializable_context_degrades_gracefully(self):
        formatter = JSONFormatter()
        record = logging.LogRecord(
            name='t', level=logging.INFO, pathname='x', lineno=3,
            msg='m', args=(), exc_info=None,
        )
        record.ctx = {'obj': object()}  # not JSON serializable
        data = json.loads(formatter.format(record))  # must not raise
        assert data['message'] == 'm'


class TestActionLogger:
    """Action logger bounding and output."""

    def test_logs_and_bounds_entries(self):
        action_logger = ActionLogger()
        action_logger.clear()
        for i in range(ActionLogger.MAX_ENTRIES + 50):
            action_logger.log_action(f'id-{i}', 'dest', 'method', 'success', 0.1)
        assert len(action_logger._action_log) == ActionLogger.MAX_ENTRIES
        # Oldest entries were dropped, newest kept.
        assert action_logger._action_log[-1]['action_id'] == f'id-{ActionLogger.MAX_ENTRIES + 49}'

    def test_get_recent_actions(self):
        action_logger = ActionLogger()
        action_logger.clear()
        for i in range(5):
            action_logger.log_action(f'id-{i}', 'dest', 'method', 'failed', None, 'err')
        recent = action_logger.get_recent_actions(3)
        assert len(recent) == 3
        assert recent[-1]['error'] == 'err'

    def test_clear(self):
        action_logger = ActionLogger()
        action_logger.log_action('x', 'd', 'm', 'success')
        action_logger.clear()
        assert action_logger.get_recent_actions() == []


class TestColoredFormatter:
    """Console formatter basics."""

    def test_includes_message(self):
        formatter = ColoredFormatter()
        record = logging.LogRecord(
            name='n', level=logging.ERROR, pathname='p', lineno=1,
            msg='boom', args=(), exc_info=None,
        )
        output = formatter.format(record)
        assert 'boom' in output
        assert 'ERROR' in output
