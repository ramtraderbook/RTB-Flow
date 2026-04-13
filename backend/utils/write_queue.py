"""Cola bounded para descartar escrituras de disco fuera del hot path."""
from __future__ import annotations

import asyncio
from typing import Any, Callable

from backend.utils.logger import get_logger

logger = get_logger(__name__)


WriteCallable = Callable[[], Any]


class WriteQueue:
    """Cola que procesa callables de forma secuencial para operaciones de I/O."""

    def __init__(self, maxsize: int = 256, stats_interval_s: float = 60.0) -> None:
        self._queue: asyncio.Queue[tuple[WriteCallable, str | None]] = asyncio.Queue(maxsize=maxsize)
        self._interval_enqueued: int = 0
        self._interval_dropped: int = 0
        self._total_dropped: int = 0
        self._stats_interval_s = stats_interval_s

    def enqueue(self, write_callable: WriteCallable, *, description: str | None = None, allow_drop: bool = True) -> bool:
        """Encola sin bloquear; si está llena, descarta el item más antiguo."""
        self._interval_enqueued += 1
        operation = (write_callable, description)
        while True:
            try:
                self._queue.put_nowait(operation)
                return True
            except asyncio.QueueFull:
                if not allow_drop:
                    return False
                self._drop_oldest()

    def _drop_oldest(self) -> None:
        try:
            self._queue.get_nowait()
        except asyncio.QueueEmpty:
            return
        self._total_dropped += 1
        self._interval_dropped += 1

    def stats(self, *, reset: bool = True) -> tuple[int, int, int, float]:
        """Retorna (queue_size, dropped, total_ops, drop_rate_pct)."""
        queue_size = self._queue.qsize()
        dropped = self._interval_dropped
        total_ops = self._interval_enqueued
        drop_rate = (dropped / total_ops * 100.0) if total_ops else 0.0
        if reset:
            self._interval_dropped = 0
            self._interval_enqueued = 0
        return queue_size, dropped, total_ops, drop_rate

    async def worker(self) -> None:
        """Consume la cola y ejecuta cada operación (sync o async)."""
        try:
            while True:
                write_callable, description = await self._queue.get()
                try:
                    result = write_callable()
                    if asyncio.iscoroutine(result):
                        await result
                except Exception as exc:  # pragma: no cover - guard contra errores de I/O
                    label = description or "write"
                    logger.warning("WriteQueue error (%s): %s", label, exc)
                finally:
                    self._queue.task_done()
        except asyncio.CancelledError:
            raise

    async def stats_loop(self) -> None:
        """Loggea métricas de la cola periódicamente."""
        try:
            while True:
                await asyncio.sleep(self._stats_interval_s)
                queue_size, dropped, total_ops, drop_rate = self.stats()
                logger.info(
                    "WriteQueue stats: queue_size=%d dropped=%d total_ops=%d drop_rate=%.2f%%",
                    queue_size,
                    dropped,
                    total_ops,
                    drop_rate,
                )
        except asyncio.CancelledError:
            return
