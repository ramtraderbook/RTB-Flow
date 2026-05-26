"""Configuración centralizada de logging con timestamps.

Ported verbatim from backend/utils/logger.py (import path only changed).
"""

import logging
import sys
from datetime import datetime, timezone


class UTCFormatter(logging.Formatter):
    """Formateador que usa UTC para todos los timestamps."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        dt = datetime.fromtimestamp(record.created, tz=timezone.utc)
        return dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] + " UTC"

    def format(self, record: logging.LogRecord) -> str:
        record.asctime = self.formatTime(record)
        return super().format(record)


def get_logger(name: str) -> logging.Logger:
    """Retorna un logger configurado con formato timestamp UTC."""
    logger = logging.getLogger(name)

    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        formatter = UTCFormatter(
            fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        if logger.level in (logging.NOTSET, 0):
            logger.setLevel(logging.INFO)
        logger.propagate = False

    return logger
