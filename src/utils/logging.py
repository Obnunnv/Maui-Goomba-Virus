"""
Logging utilities for Relentless Image Persistence Automation.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import sys
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar


@dataclass
class LogEntry:
    """Structured log entry."""
    timestamp: str
    level: str
    logger: str
    message: str
    module: str = ""
    function: str = ""
    line: int = 0
    thread_id: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)


class JSONFormatter(logging.Formatter):
    """JSON formatter for structured logging."""

    def format(self, record: logging.LogRecord) -> str:
        entry = LogEntry(
            timestamp=datetime.fromtimestamp(record.created).isoformat(),
            level=record.levelname,
            logger=record.name,
            message=record.getMessage(),
            module=record.module,
            function=record.funcName,
            line=record.lineno,
            thread_id=record.thread or 0,
            extra=getattr(record, 'ctx', {}) or {}
        )
        try:
            return entry.to_json()
        except (TypeError, ValueError):
            # Non-serializable payload: fall back to a plain message entry.
            entry.extra = {}
            return entry.to_json()


class ColoredFormatter(logging.Formatter):
    """Colored console formatter."""

    COLORS: ClassVar[dict[str, str]] = {
        'DEBUG': '\033[36m',    # Cyan
        'INFO': '\033[32m',     # Green
        'WARNING': '\033[33m',  # Yellow
        'ERROR': '\033[31m',    # Red
        'CRITICAL': '\033[35m', # Magenta
        'RESET': '\033[0m'
    }

    def format(self, record: logging.LogRecord) -> str:
        color = self.COLORS.get(record.levelname, self.COLORS['RESET'])
        reset = self.COLORS['RESET']

        # Format: [LEVEL] logger: message
        formatted = f"{color}[{record.levelname:8}]{reset} {record.name}: {record.getMessage()}"

        if record.exc_info:
            formatted += f"\n{self.formatException(record.exc_info)}"

        return formatted


class LogManager:
    """Manages logging configuration and outputs."""

    _instance: LogManager | None = None
    _lock = threading.Lock()
    _initialized: bool = False

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._initialized = True
        self._log_dir: Path | None = None
        self._file_handler: logging.Handler | None = None
        self._json_handler: logging.Handler | None = None
        self._console_handler: logging.Handler | None = None
        self._session_id = datetime.now().strftime("%Y%m%d_%H%M%S")

    def configure(
        self,
        log_dir: Path | None = None,
        level: str = "INFO",
        console: bool = True,
        json_logs: bool = True,
        max_bytes: int = 10 * 1024 * 1024,  # 10MB
        backup_count: int = 5
    ) -> None:
        """Configure logging outputs."""
        self._log_dir = log_dir or Path("~/.local/share/relentless-image-persistence/logs").expanduser()
        try:
            self._log_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            # A non-writable log dir must not prevent the app from running.
            # print is intentional here: logging is not configured yet.
            print(f"Warning: cannot create log directory {self._log_dir}: {e}", file=sys.stderr)  # noqa: T201
            self._log_dir = None

        # Get root logger
        root_logger = logging.getLogger()
        root_logger.setLevel(getattr(logging, level.upper(), logging.INFO))

        # Close and clear existing handlers (avoid fd leaks on reconfigure).
        for handler in list(root_logger.handlers):
            try:
                handler.close()
            except Exception:
                pass
            root_logger.removeHandler(handler)

        # Console handler
        if console:
            self._console_handler = logging.StreamHandler(sys.stdout)
            self._console_handler.setFormatter(ColoredFormatter())
            self._console_handler.setLevel(getattr(logging, level.upper(), logging.INFO))
            root_logger.addHandler(self._console_handler)

        # File handlers (only when the log directory is usable)
        if self._log_dir is not None:
            # File handler (human readable)
            log_file = self._log_dir / f"relentless_{self._session_id}.log"
            self._file_handler = logging.handlers.RotatingFileHandler(
                log_file, maxBytes=max_bytes, backupCount=backup_count, encoding='utf-8'
            )
            self._file_handler.setFormatter(logging.Formatter(
                '%(asctime)s [%(levelname)8s] %(name)s: %(message)s',
                datefmt='%Y-%m-%d %H:%M:%S'
            ))
            self._file_handler.setLevel(logging.DEBUG)
            root_logger.addHandler(self._file_handler)

            # JSON handler (structured)
            if json_logs:
                json_file = self._log_dir / f"relentless_{self._session_id}.jsonl"
                self._json_handler = logging.handlers.RotatingFileHandler(
                    json_file, maxBytes=max_bytes, backupCount=backup_count, encoding='utf-8'
                )
                self._json_handler.setFormatter(JSONFormatter())
                self._json_handler.setLevel(logging.DEBUG)
                root_logger.addHandler(self._json_handler)

        # Log startup
        logger = logging.getLogger(__name__)
        logger.info(f"Logging initialized - Session: {self._session_id}")
        if self._log_dir is not None:
            logger.info(f"Log directory: {self._log_dir}")

    def get_logger(self, name: str) -> logging.Logger:
        """Get a logger instance."""
        return logging.getLogger(name)

    def set_level(self, level: str) -> None:
        """Set logging level for all handlers."""
        log_level = getattr(logging, level.upper(), logging.INFO)
        root_logger = logging.getLogger()
        root_logger.setLevel(log_level)
        if self._console_handler:
            self._console_handler.setLevel(log_level)

    def add_context(self, logger: logging.Logger, **context) -> logging.LoggerAdapter:
        """Create a logger adapter carrying a 'ctx' dict picked up by JSONFormatter."""
        return logging.LoggerAdapter(logger, {'ctx': context})

    def get_log_files(self) -> dict[str, Path | None]:
        """Get paths to current log files (None when file logging is off)."""
        if self._log_dir is None:
            return {'text': None, 'json': None}
        return {
            'text': self._log_dir / f"relentless_{self._session_id}.log",
            'json': self._log_dir / f"relentless_{self._session_id}.jsonl"
        }

    def cleanup(self) -> None:
        """Clean up handlers."""
        root_logger = logging.getLogger()
        for handler in [self._console_handler, self._file_handler, self._json_handler]:
            if handler:
                handler.close()
                root_logger.removeHandler(handler)
        self._console_handler = self._file_handler = self._json_handler = None


# Convenience functions
def get_logger(name: str) -> logging.Logger:
    """Get a logger instance."""
    return LogManager().get_logger(name)


def configure_logging(
    log_dir: Path | None = None,
    level: str = "INFO",
    console: bool = True,
    json_logs: bool = True
) -> None:
    """Configure global logging."""
    LogManager().configure(log_dir, level, console, json_logs)


# Action logger for automation actions
class ActionLogger:
    """Specialized logger for automation actions."""

    MAX_ENTRIES = 1000

    def __init__(self):
        self._logger = get_logger("action")
        self._action_log: list = []

    def log_action(
        self,
        action_id: str,
        destination: str,
        method: str,
        status: str,
        duration: float | None = None,
        error: str | None = None,
        **extra
    ) -> None:
        """Log an automation action."""
        entry = {
            'action_id': action_id,
            'destination': destination,
            'method': method,
            'status': status,
            'duration': duration,
            'error': error,
            'timestamp': datetime.now().isoformat(),
            **extra
        }
        self._action_log.append(entry)
        # Bound memory use in long sessions.
        if len(self._action_log) > self.MAX_ENTRIES:
            del self._action_log[:len(self._action_log) - self.MAX_ENTRIES]

        # Log to standard logger
        msg = f"Action {action_id}: {destination} via {method} -> {status}"
        if duration is not None:
            msg += f" ({duration:.2f}s)"
        if error:
            msg += f" ERROR: {error}"

        if status == "success":
            self._logger.info(msg)
        elif status == "failed":
            self._logger.error(msg)
        else:
            self._logger.warning(msg)

    def get_recent_actions(self, limit: int = 100) -> list:
        """Get recent action log entries."""
        return self._action_log[-limit:]

    def clear(self) -> None:
        """Clear action log."""
        self._action_log.clear()


# Global action logger
_action_logger: ActionLogger | None = None


def get_action_logger() -> ActionLogger:
    """Get the global action logger."""
    global _action_logger
    if _action_logger is None:
        _action_logger = ActionLogger()
    return _action_logger
