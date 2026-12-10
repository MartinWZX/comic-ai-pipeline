"""Colored console logging + rotating file logger (logs/pipeline.log)."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

LOGGER_NAME = "comic_pipeline"

_RESET = "\033[0m"
_COLORS = {
    logging.DEBUG: "\033[36m",     # Cyan
    logging.INFO: "\033[32m",      # Green
    logging.WARNING: "\033[33m",   # Yellow
    logging.ERROR: "\033[31m",     # Red
    logging.CRITICAL: "\033[1;31m",
}


class _ColorConsoleFormatter(logging.Formatter):
    """Concise terminal formatter with ANSI level colors when attached to a TTY."""

    def __init__(self, use_color: bool = True) -> None:
        super().__init__(fmt="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
        self.use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        formatted = super().format(record)
        if not self.use_color:
            return formatted
        color = _COLORS.get(record.levelno, "")
        return f"{color}{formatted}{_RESET}" if color else formatted


def setup_logger(
    logs_dir: str | Path = "logs",
    level: int = logging.INFO,
) -> logging.Logger:
    """Configure root pipeline logger with console and rotating file handlers."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False

    # Close and remove existing handlers so repeated calls (e.g. different --config) are clean.
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    # Console handler
    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setLevel(level)
    use_color = hasattr(sys.stderr, "isatty") and sys.stderr.isatty()
    console_handler.setFormatter(_ColorConsoleFormatter(use_color=use_color))
    logger.addHandler(console_handler)

    # Rotating file handler (5 MB x 3 backups)
    log_path = Path(logs_dir)
    log_path.mkdir(parents=True, exist_ok=True)
    log_file = log_path / "pipeline.log"

    file_handler = RotatingFileHandler(
        filename=str(log_file),
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    logger.addHandler(file_handler)
    return logger


def get_logger(subname: Optional[str] = None) -> logging.Logger:
    """Return the pipeline logger or a child logger."""
    base = logging.getLogger(LOGGER_NAME)
    if not base.handlers:
        setup_logger()
    if subname:
        return base.getChild(subname)
    return base
