"""Telemetría runtime de bajo overhead para profiling live.

El objetivo es observar el runtime sin alterar su comportamiento:
- ventanas rodantes en memoria con deque
- medición puntual de etapas críticas
- probe de event-loop lag para detectar starvation
"""

from __future__ import annotations

import asyncio
import math
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from typing import Any, Iterator


class RuntimeTelemetry:
    """Colector liviano de timings del runtime."""

    def __init__(
        self,
        window_seconds: float = 300.0,
        max_samples: int = 4096,
        lag_interval_s: float = 0.5,
    ) -> None:
        self.window_seconds = window_seconds
        self.max_samples = max_samples
        self.lag_interval_s = lag_interval_s
        self._started_at_ms = int(time.time() * 1000)
        self._stage_samples: dict[str, deque[tuple[float, float]]] = defaultdict(deque)
        self._stage_metadata: dict[str, dict[str, Any]] = {}
        self._lag_samples: deque[tuple[float, float]] = deque(maxlen=max_samples)
        self._lag_metadata: dict[str, Any] = {}
        self._lag_task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        """Indica si el probe de lag está activo."""
        return self._lag_task is not None and not self._lag_task.done()

    def record_stage(self, stage: str, duration_ms: float, metadata: dict[str, Any] | None = None) -> None:
        """Registra una duración dentro de la ventana rodante."""
        now = time.time()
        samples = self._stage_samples[stage]
        samples.append((now, duration_ms))
        self._trim_samples(samples, now)
        if metadata is not None:
            self._stage_metadata[stage] = dict(metadata)

    def record_lag(self, lag_ms: float, metadata: dict[str, Any] | None = None) -> None:
        """Registra lag del event loop."""
        now = time.time()
        self._lag_samples.append((now, lag_ms))
        self._trim_samples(self._lag_samples, now)
        if metadata is not None:
            self._lag_metadata = dict(metadata)

    @contextmanager
    def span(self, stage: str, metadata: dict[str, Any] | None = None) -> Iterator[None]:
        """Context manager para medir código síncrono."""
        start = time.perf_counter()
        try:
            yield
        finally:
            self.record_stage(stage, (time.perf_counter() - start) * 1000.0, metadata=metadata)

    async def measure_async(
        self,
        stage: str,
        awaitable: Any,
        metadata: dict[str, Any] | None = None,
    ) -> Any:
        """Mide una operación async sin alterar su resultado."""
        start = time.perf_counter()
        try:
            return await awaitable
        finally:
            self.record_stage(stage, (time.perf_counter() - start) * 1000.0, metadata=metadata)

    def measure_call(
        self,
        stage: str,
        func: Any,
        *args: Any,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> Any:
        """Mide una llamada síncrona y retorna su valor."""
        start = time.perf_counter()
        try:
            return func(*args, **kwargs)
        finally:
            self.record_stage(stage, (time.perf_counter() - start) * 1000.0, metadata=metadata)

    def start(self) -> asyncio.Task[None] | None:
        """Arranca el probe de lag del event loop si aún no existe."""
        if self.running:
            return self._lag_task

        try:
            self._lag_task = asyncio.create_task(self._lag_probe(), name="runtime-telemetry-lag-probe")
        except RuntimeError:
            self._lag_task = None
        return self._lag_task

    async def stop(self) -> None:
        """Detiene el probe de lag de forma limpia."""
        task = self._lag_task
        self._lag_task = None
        if not task:
            return

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    def get_stage_snapshot(self, stage: str) -> dict[str, Any]:
        """Snapshot de una etapa específica."""
        samples = self._stage_samples.get(stage, deque())
        return self._build_stats(stage, samples, self._stage_metadata.get(stage, {}))

    def snapshot(self, limit: int = 10) -> dict[str, Any]:
        """Snapshot completo de telemetría con top stages."""
        stages = {
            stage: self._build_stats(stage, samples, self._stage_metadata.get(stage, {}))
            for stage, samples in self._stage_samples.items()
        }
        top_stages = sorted(
            stages.values(),
            key=lambda item: (item["p95_ms"], item["avg_ms"], item["count"]),
            reverse=True,
        )[:limit]

        return {
            "started_at_ms": self._started_at_ms,
            "window_seconds": self.window_seconds,
            "sample_capacity": self.max_samples,
            "lag_interval_s": self.lag_interval_s,
            "running": self.running,
            "event_loop_lag": self._build_stats("event_loop_lag", self._lag_samples, self._lag_metadata),
            "stages": stages,
            "top_stages": top_stages,
        }

    def get_event_loop_stats(self) -> dict[str, Any]:
        """Snapshot liviano del lag del event loop."""
        values = [lag for _, lag in self._lag_samples]
        current_lag_ms = round(values[-1], 3) if values else 0.0
        max_lag_ms = round(max(values), 3) if values else 0.0
        return {
            "running": self.running,
            "current_lag_ms": current_lag_ms,
            "max_lag_ms": max_lag_ms,
            "sample_count": len(values),
            "interval_s": self.lag_interval_s,
        }

    async def _lag_probe(self) -> None:
        """Probe continuo de lag del event loop."""
        loop = asyncio.get_running_loop()
        expected = loop.time() + self.lag_interval_s
        try:
            while True:
                await asyncio.sleep(self.lag_interval_s)
                now = loop.time()
                lag_ms = max(0.0, (now - expected) * 1000.0)
                self.record_lag(lag_ms, {"interval_s": self.lag_interval_s})
                expected += self.lag_interval_s
                if now - expected > self.lag_interval_s * 4:
                    expected = now + self.lag_interval_s
        except asyncio.CancelledError:
            raise

    def _trim_samples(self, samples: deque[tuple[float, float]], now: float) -> None:
        cutoff = now - self.window_seconds
        while samples and samples[0][0] < cutoff:
            samples.popleft()
        while len(samples) > self.max_samples:
            samples.popleft()

    def _build_stats(
        self,
        name: str,
        samples: deque[tuple[float, float]],
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        values = [duration for _, duration in samples]
        count = len(values)
        if not values:
            return {
                "name": name,
                "count": 0,
                "avg_ms": 0.0,
                "min_ms": 0.0,
                "max_ms": 0.0,
                "p50_ms": 0.0,
                "p95_ms": 0.0,
                "total_ms": 0.0,
                "last_ms": 0.0,
                "rate_per_s": 0.0,
                "window_seconds": self.window_seconds,
                "metadata": metadata or {},
            }

        ordered = sorted(values)
        total = sum(values)
        return {
            "name": name,
            "count": count,
            "avg_ms": round(total / count, 3),
            "min_ms": round(ordered[0], 3),
            "max_ms": round(ordered[-1], 3),
            "p50_ms": round(self._percentile(ordered, 0.50), 3),
            "p95_ms": round(self._percentile(ordered, 0.95), 3),
            "total_ms": round(total, 3),
            "last_ms": round(values[-1], 3),
            "rate_per_s": round(count / self.window_seconds, 3) if self.window_seconds else 0.0,
            "window_seconds": self.window_seconds,
            "metadata": metadata or {},
        }

    @staticmethod
    def _percentile(values: list[float], percentile: float) -> float:
        if not values:
            return 0.0

        if len(values) == 1:
            return values[0]

        index = max(0, min(len(values) - 1, math.ceil(len(values) * percentile) - 1))
        return values[index]
