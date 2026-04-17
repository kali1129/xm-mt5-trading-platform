"""Logging configuration."""

from __future__ import annotations

import logging
from pathlib import Path

from settings.models import MonitoringSettings


def configure_logging(settings: MonitoringSettings) -> logging.Logger:
    """Configure console and file logging for the application."""

    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = Path(settings.logs_dir) / "xm_bot.log"

    logger = logging.getLogger("xm_bot")
    logger.setLevel(getattr(logging, settings.log_level.upper(), logging.INFO))
    logger.handlers.clear()
    logger.propagate = False

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)

    logger.addHandler(stream_handler)
    logger.addHandler(file_handler)
    return logger
