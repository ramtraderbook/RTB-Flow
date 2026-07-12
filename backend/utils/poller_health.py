"""Health tracking liviano para pollers REST (H9.2).

Antes de esto, la salud de los pollers REST (Open Interest 60s, Top Trader
Ratios 5min, OB Depth 30s) solo podía inferirse indirectamente de la edad de
freshness — no había `last_success`/`last_error`/`consecutive_failures` por
poller, así que diagnosticar un poller que viene fallando silenciosamente
(el `except Exception: pass`/`logger.warning` de cada loop no deja rastro
estructurado) exigía grepear logs.

Esta clase NO cambia cadencia ni lógica de polling — solo observa el
resultado de cada intento vía `record_success()`/`record_error()`, llamadas
desde el mismo try/except que cada poller ya tenía.
"""

from __future__ import annotations

import time
from typing import Any


class PollerHealth:
    """Registro liviano de salud de un poller REST individual."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._last_success_ts: float | None = None
        self._last_error_ts: float | None = None
        self._last_error_msg: str | None = None
        self._consecutive_failures: int = 0
        self._total_polls: int = 0

    def record_success(self) -> None:
        """Marca un poll exitoso — resetea la racha de fallos."""
        self._total_polls += 1
        self._last_success_ts = time.time()
        self._consecutive_failures = 0

    def record_error(self, exc: BaseException) -> None:
        """Marca un poll fallido — acumula la racha de fallos consecutivos."""
        self._total_polls += 1
        self._last_error_ts = time.time()
        self._last_error_msg = str(exc)[:200]
        self._consecutive_failures += 1

    def snapshot(self) -> dict[str, Any]:
        """Snapshot serializable para exponer vía API."""
        return {
            "name": self.name,
            "total_polls": self._total_polls,
            "last_success_ts": self._last_success_ts,
            "last_error_ts": self._last_error_ts,
            "last_error_msg": self._last_error_msg,
            "consecutive_failures": self._consecutive_failures,
        }
