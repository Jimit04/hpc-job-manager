"""Rotating application log setup."""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


LOGGER_NAME = "hpcjm"


def configure_logging(log_directory: Path, level: str = "INFO") -> logging.Logger:
    """Configure and return the shared application logger."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False

    if not logger.handlers:
        handler = RotatingFileHandler(
            str(log_directory / "app.log"),
            maxBytes=1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
            )
        )
        logger.addHandler(handler)

    return logger
