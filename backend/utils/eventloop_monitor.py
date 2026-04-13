"""Monitor liviano del event loop para detectar lag en el hot path."""

from __future__ import annotations

import asyncio
from typing import Any


class EventLoopMonitor:
    """Probe sencillito del event loop sin agregar carga al hot path."""

    def __init__(self, interval_s: float = 2.0) -> None:
        self.interval_s = max(interval_s, 1.0)
        self._task: asyncio.Task[None] | None = None
        self._lag_ms: float = 0.0
        self._max_lag_ms: float = 0.0
        self._sample_count: int = 0

    @property
    def running(self) -> bool:
        """Indica si el monitor está activo."""
        task = self._task
        return bool(task and not task.done())

    @property
    def lag_ms(self) -> float:
        """Lag actual del event loop (última medición)."""
        return self._lag_ms

    @property
    def max_lag_ms(self) -> float:
        """Peak de lag registrado en la sesión actual."""
        return self._max_lag_ms

    async def start(self) -> None:
        """Arranca el loop monitor si no existe un probe activo."""
        if self.running:
            return

        loop = asyncio.get_running_loop()
        self._task = loop.create_task(self._monitor_loop(), name="eventloop-monitor")

    async def stop(self) -> None:
        """Detiene el monitor de forma limpia."""
        task = self._task
        self._task = None
        if not task:
            return

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    def reset_max(self) -> None:
        """Limpia el record del lag máximo."""
        self._max_lag_ms = 0.0

    def stats(self, *, reset_max: bool = False) -> dict[str, Any]:
        """Retorna métricas actuales y opcionalmente resetea el peak."""
        stats = {
            "running": self.running,
            "current_lag_ms": round(self._lag_ms, 3),
            "max_lag_ms": round(self._max_lag_ms, 3),
            "interval_s": self.interval_s,
            "sample_count": self._sample_count,
        }
        if reset_max:
            self.reset_max()
        return stats

    async def _monitor_loop(self) -> None:
        loop = asyncio.get_running_loop()
        expected = loop.time() + self.interval_s
        try:
            while True:
                await asyncio.sleep(self.interval_s)
                now = loop.time()
                lag_ms = max(0.0, (now - expected) * 1000.0)
                self._lag_ms = round(lag_ms, 3)
                if self._lag_ms > self._max_lag_ms:
                    self._max_lag_ms = self._lag_ms
                self._sample_count += 1
                expected += self.interval_s
                if now - expected > self.interval_s * 4:
                    expected = now + self.interval_s
        except asyncio.CancelledError:
            raise
