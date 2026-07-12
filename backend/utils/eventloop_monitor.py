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

    def record_sample(self, lag_ms: float) -> None:
        """Alimenta una muestra de lag externa (H6).

        El probe propio de esta clase muestrea cada `interval_s` (default 2s):
        un stall más corto que ese intervalo puede terminar ANTES de que se
        cumpla el deadline del `asyncio.sleep`, así que el tiempo de bloqueo
        queda absorbido dentro del slack de la ventana y nunca se refleja
        como lag excedente — el monitor coarse literalmente no lo ve. El
        watchdog `[LOOP-LAG]` de `backend/main.py` muestrea cada 100ms y sí
        lo detecta. Este método deja que ese sampler más fino alimente el
        mismo `_max_lag_ms`/`_lag_ms` que expone `stats()`, así el gate de
        salud (`/health/hot-path`) ve el peor de los dos medidores en vez de
        quedarse ciego a stalls que su propio muestreo coarse deja pasar.
        """
        lag_ms = max(0.0, lag_ms)
        self._lag_ms = round(lag_ms, 3)
        if self._lag_ms > self._max_lag_ms:
            self._max_lag_ms = self._lag_ms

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
        try:
            while True:
                start = loop.time()
                await asyncio.sleep(self.interval_s)
                elapsed = loop.time() - start
                lag_ms = max(0.0, (elapsed - self.interval_s) * 1000.0)
                self._lag_ms = round(lag_ms, 3)
                if self._lag_ms > self._max_lag_ms:
                    self._max_lag_ms = self._lag_ms
                self._sample_count += 1
        except asyncio.CancelledError:
            raise
