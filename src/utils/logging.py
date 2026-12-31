"""
Logging utilities for Relentless Image Persistence Automation.
"""
from __future__ import annotations
import logging
import logging.handlers
import sys
from pathlib import Path
from datetime import datetime
from typing import Optional, Dict, Any
import json
import threading
from dataclasses import dataclass, field, asdict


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
    extra: Dict[str, Any] = field(default_factory=dict)
    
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
            thread_id=record.thread,
            extra=getattr(record, 'extra', {})
        )
        return entry.to_json()


class ColoredFormatter(logging.Formatter):
    """Colored console formatter."""
    
    COLORS = {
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
    
    _instance: Optional['LogManager'] = None
    _lock = threading.Lock()
    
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
        self._log_dir: Optional[Path] = None
        self._file_handler: Optional[logging.Handler] = None
        self._json_handler: Optional[logging.Handler] = None
        self._console_handler: Optional[logging.Handler] = None
        self._session_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    
    def configure(
        self,
        log_dir: Optional[Path] = None,
        level: str = "INFO",
        console: bool = True,
        json_logs: bool = True,
        max_bytes: int = 10 * 1024 * 1024,  # 10MB
        backup_count: int = 5
    ) -> None:
        """Configure logging outputs."""
        self._log_dir = log_dir or Path("~/.local/share/relentless-image-persistence/logs").expanduser()
        self._log_dir.mkdir(parents=True, exist_ok=True)
        
        # Get root logger
        root_logger = logging.getLogger()
        root_logger.setLevel(getattr(logging, level.upper(), logging.INFO))
        
        # Clear existing handlers
        root_logger.handlers.clear()
        
        # Console handler
        if console:
            self._console_handler = logging.StreamHandler(sys.stdout)
            self._console_handler.setFormatter(ColoredFormatter())
            self._console_handler.setLevel(getattr(logging, level.upper(), logging.INFO))
            root_logger.addHandler(self._console_handler)
        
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
        """Create a logger adapter with extra context."""
        return logging.LoggerAdapter(logger, {'extra': context})
    
    def get_log_files(self) -> Dict[str, Path]:
        """Get paths to current log files."""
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
    log_dir: Optional[Path] = None,
    level: str = "INFO",
    console: bool = True,
    json_logs: bool = True
) -> None:
    """Configure global logging."""
    LogManager().configure(log_dir, level, console, json_logs)


# Action logger for automation actions
class ActionLogger:
    """Specialized logger for automation actions."""
    
    def __init__(self):
        self._logger = get_logger("action")
        self._action_log: list = []
    
    def log_action(
        self,
        action_id: str,
        destination: str,
        method: str,
        status: str,
        duration: Optional[float] = None,
        error: Optional[str] = None,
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
_action_logger: Optional[ActionLogger] = None


def get_action_logger() -> ActionLogger:
    """Get the global action logger."""
    global _action_logger
    if _action_logger is None:
        _action_logger = ActionLogger()
    return _action_logger