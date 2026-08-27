"""
logging_utils.py
----------------
Configures a single shared logger that writes simultaneously to:
  - A rotating file handler  (output/logs/scraper.log)
  - The console (stdout)

All modules import get_logger() and call it once at module level.
"""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler

import config

_logger_initialised = False


def get_logger(name: str = "trustpilot") -> logging.Logger:
    """
    Return a fully configured logger, initialising handlers on first call.

    Args:
        name: Logger namespace (default 'trustpilot').

    Returns:
        logging.Logger instance.
    """
    global _logger_initialised

    logger = logging.getLogger(name)

    if not _logger_initialised:
        logger.setLevel(logging.DEBUG)

        os.makedirs(config.LOG_DIR, exist_ok=True)

        fmt = logging.Formatter(
            fmt="%(asctime)s | %(levelname)-8s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )

        # ── Rotating file handler (10 MB × 5 backups) ──────────────────────
        fh = RotatingFileHandler(
            config.LOG_FILE,
            maxBytes=10 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(fmt)
        logger.addHandler(fh)

        # ── Console handler ─────────────────────────────────────────────────
        ch = logging.StreamHandler()
        ch.setLevel(logging.INFO)
        ch.setFormatter(fmt)
        logger.addHandler(ch)

        _logger_initialised = True

    return logger
