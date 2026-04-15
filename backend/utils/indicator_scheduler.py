"""Scheduler para desacoplar ingesta y cómputo pesado de indicadores."""

from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from typing import Any

from backend.utils.logger import get_logger

logger = get_logger(__name__)

SLOW_CYCLE_THRESHOLD_MS = 500.0
SUMMARY_LOG_INTERVAL_S = 300.0


class IndicatorScheduler:
    """Acumula datos crudos en el event loop y computa fuera de él."""

    def __init__(
        self,
        interval_s: float = 2.0,
        general_module: Any | None = None,
        orderflow_module: Any | None = None,
        depth_module: Any | None = None,
        signal_engine: Any | None = None,
        indicator_registry: Any | None = None,
        main_loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        """Inicializa buffers thread-safe y métricas del scheduler."""
        self._interval_s = max(interval_s, 0.1)
        self._buffer_lock = threading.Lock()
        self._snapshot_lock = threading.Lock()
        self._compute_lock = threading.Lock()
        self._timer_task: asyncio.Task[None] | None = None
        self._running = False
        self._main_loop = main_loop

        self._general_module = general_module
        self._orderflow_module = orderflow_module
        self._depth_module = depth_module
        self._signal_engine = signal_engine
        self._indicator_registry = indicator_registry

        self._pending_depth: dict[str, Any] | None = None
        self._pending_mark_price: dict[str, Any] | None = None
        self._pending_bars: dict[str, dict[str, Any]] = {}
        self._pending_trades: deque[dict[str, Any]] = deque()

        self._latest_snapshot: dict[str, Any] | None = None
        self._cycles_total = 0
        self._last_cycle_ms = 0.0
        self._total_cycle_ms = 0.0
        self._max_cycle_ms = 0.0
        self._last_cycle_completed_at_ms: int | None = None
        self._last_cycle_ts: float | None = None
        self._started_ts: float | None = None
        self._summary_started_ts = time.time()
        self._summary_cycles = 0
        self._summary_cycle_ms_total = 0.0
        self._summary_max_cycle_ms = 0.0
        self._summary_trades = 0
        self._summary_bars = 0

    def push_depth(self, depth_data: dict) -> None:
        """Almacena solo el snapshot más reciente de depth."""
        with self._buffer_lock:
            self._pending_depth = depth_data

    def push_trades(self, trades: list[dict]) -> None:
        """Acumula trades crudos sin computar nada en el hot path."""
        if not trades:
            return
        with self._buffer_lock:
            self._pending_trades.extend(trades)

    def push_mark_price(self, data: dict) -> None:
        """Almacena el último mark price disponible."""
        with self._buffer_lock:
            self._pending_mark_price = data

    def push_bar_closed(self, tf: str, bar_data: dict) -> None:
        """Guarda la última barra cerrada por timeframe."""
        with self._buffer_lock:
            self._pending_bars[tf] = bar_data

    async def start(self) -> None:
        """Arranca el timer periódico si todavía no está corriendo."""
        if self._running and self._timer_task and not self._timer_task.done():
            return

        self._running = True
        with self._snapshot_lock:
            self._started_ts = time.time()
            self._summary_started_ts = time.time()
            self._summary_cycles = 0
            self._summary_cycle_ms_total = 0.0
            self._summary_max_cycle_ms = 0.0
            self._summary_trades = 0
            self._summary_bars = 0
        self._timer_task = asyncio.create_task(self._timer_loop(), name="indicator-scheduler")
        logger.info("IndicatorScheduler started (interval=%.1fs)", self._interval_s)

    async def stop(self) -> None:
        """Detiene el timer del scheduler de forma limpia."""
        self._running = False
        task = self._timer_task
        self._timer_task = None
        if not task:
            return

        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

        stats = self.get_stats()
        logger.info(
            "IndicatorScheduler stopped (cycles=%d, avg=%.1fms, max=%.1fms)",
            int(stats["cycles_total"]),
            float(stats["avg_cycle_ms"]),
            float(stats["max_cycle_ms"]),
        )

    async def _timer_loop(self) -> None:
        """Loop periódico que dispara el cómputo pesado fuera del event loop."""
        try:
            while self._running:
                await asyncio.sleep(self._interval_s)
                try:
                    result = await asyncio.to_thread(self._compute_cycle_sync)
                    with self._snapshot_lock:
                        self._latest_snapshot = result
                except Exception as exc:  # pragma: no cover - guard de runtime
                    logger.error("IndicatorScheduler compute error: %s", exc)
        except asyncio.CancelledError:
            raise

    def _swap_buffers(self) -> tuple[dict[str, Any] | None, list[dict[str, Any]], dict[str, Any] | None, list[tuple[str, dict[str, Any]]]]:
        """Toma un snapshot atómico de los buffers pendientes y los limpia."""
        with self._buffer_lock:
            depth_data = self._pending_depth
            mark_price = self._pending_mark_price
            bars = list(self._pending_bars.items())
            trades = list(self._pending_trades)

            self._pending_depth = None
            self._pending_mark_price = None
            self._pending_bars.clear()
            self._pending_trades.clear()

        return depth_data, trades, mark_price, bars

    def _run_async_on_main_loop(self, coroutine: Any, *, timeout: float | None = None) -> Any:
        """Ejecuta una coroutine en el loop principal desde el thread de cómputo."""
        if coroutine is None or self._main_loop is None or self._main_loop.is_closed():
            return None
        future = asyncio.run_coroutine_threadsafe(coroutine, self._main_loop)
        if timeout is None:
            return future
        return future.result(timeout=timeout)

    def _compute_cycle_sync(self) -> dict[str, Any]:
        """Ejecuta el ciclo completo de cómputo desacoplado del event loop."""
        with self._compute_lock:
            started = time.perf_counter()
            computed_at_ms = int(time.time() * 1000)

            depth_data, trades, mark_price, bars = self._swap_buffers()

            if trades and self._depth_module and hasattr(self._depth_module, "process_trade_sync"):
                for trade in trades:
                    self._depth_module.process_trade_sync(trade)

            if trades and self._orderflow_module and hasattr(self._orderflow_module, "process_trade_sync"):
                for trade in trades:
                    self._orderflow_module.process_trade_sync(trade)

            if trades and self._general_module and hasattr(self._general_module, "process_trade_sync"):
                for trade in trades:
                    self._general_module.process_trade_sync(trade)

            if mark_price and self._general_module and hasattr(self._general_module, "process_mark_price_sync"):
                self._general_module.process_mark_price_sync(mark_price)

            if depth_data and self._depth_module and hasattr(self._depth_module, "process_depth_sync"):
                self._depth_module.process_depth_sync(depth_data)

            for timeframe, bar_data in bars:
                period_start = float(bar_data.get("period_start", 0) or 0)
                if self._general_module and hasattr(self._general_module, "on_period_close_sync"):
                    self._general_module.on_period_close_sync(timeframe, bar_data, period_start)
                if self._orderflow_module and hasattr(self._orderflow_module, "on_period_close_sync"):
                    self._orderflow_module.on_period_close_sync(timeframe, bar_data, period_start)
                if self._signal_engine and timeframe == "4h":
                    period_end_ms = period_start + 14_400_000
                    try:
                        self._run_async_on_main_loop(
                            self._signal_engine.on_period_close(timeframe, period_end_ms),
                            timeout=max(self._interval_s, 1.0),
                        )
                    except Exception as exc:  # pragma: no cover - guard de runtime
                        logger.warning("IndicatorScheduler signal on_period_close error: %s", exc)

            if self._signal_engine:
                try:
                    self._run_async_on_main_loop(
                        self._signal_engine.evaluate(),
                        timeout=max(self._interval_s * 2, 2.0),
                    )
                except Exception as exc:  # pragma: no cover - guard de runtime
                    logger.warning("IndicatorScheduler signal evaluate error: %s", exc)

            snapshot: dict[str, Any] = {}
            if self._indicator_registry:
                snapshot = self._indicator_registry.get_frontend_snapshot()

            cycle_ms = round((time.perf_counter() - started) * 1000.0, 3)
            trades_count = len(trades)
            depth_pending = depth_data is not None
            bars_count = len(bars)
            completed_at_ts = time.time()
            summary_payload: tuple[float, float, int, int, int] | None = None

            with self._snapshot_lock:
                self._cycles_total += 1
                self._last_cycle_ms = cycle_ms
                self._total_cycle_ms += cycle_ms
                if cycle_ms > self._max_cycle_ms:
                    self._max_cycle_ms = cycle_ms
                self._last_cycle_completed_at_ms = computed_at_ms
                self._last_cycle_ts = completed_at_ts

                self._summary_cycles += 1
                self._summary_cycle_ms_total += cycle_ms
                self._summary_trades += trades_count
                self._summary_bars += bars_count
                if cycle_ms > self._summary_max_cycle_ms:
                    self._summary_max_cycle_ms = cycle_ms

                elapsed_summary_s = completed_at_ts - self._summary_started_ts
                if elapsed_summary_s >= SUMMARY_LOG_INTERVAL_S and self._summary_cycles:
                    avg_summary_ms = self._summary_cycle_ms_total / self._summary_cycles
                    summary_payload = (
                        round(avg_summary_ms, 1),
                        round(self._summary_max_cycle_ms, 1),
                        self._summary_cycles,
                        self._summary_trades,
                        self._summary_bars,
                    )
                    self._summary_started_ts = completed_at_ts
                    self._summary_cycles = 0
                    self._summary_cycle_ms_total = 0.0
                    self._summary_max_cycle_ms = 0.0
                    self._summary_trades = 0
                    self._summary_bars = 0

            logger.debug(
                "IndicatorScheduler cycle: %.1fms, %d trades, depth=%s, bars=%d",
                cycle_ms,
                trades_count,
                "yes" if depth_pending else "no",
                bars_count,
            )

            if cycle_ms > SLOW_CYCLE_THRESHOLD_MS:
                logger.info(
                    "IndicatorScheduler slow cycle: %.1fms, %d trades, depth=%s, bars=%d",
                    cycle_ms,
                    trades_count,
                    "yes" if depth_pending else "no",
                    bars_count,
                )

            if summary_payload is not None:
                avg_ms, max_ms, cycles, total_trades, total_bars = summary_payload
                logger.info(
                    "IndicatorScheduler 5min stats: avg=%.1fms, max=%.1fms, cycles=%d, trades=%s, bars=%d",
                    avg_ms,
                    max_ms,
                    cycles,
                    f"{total_trades:,}".replace(",", "."),
                    total_bars,
                )

            return snapshot

    def get_latest_snapshot(self) -> dict[str, Any] | None:
        """Retorna el último snapshot computado de forma thread-safe."""
        with self._snapshot_lock:
            snapshot = self._latest_snapshot
            return dict(snapshot) if snapshot is not None else None

    def get_stats(self) -> dict[str, Any]:
        """Retorna métricas del scheduler y del buffer pendiente."""
        with self._buffer_lock:
            trades_buffered = len(self._pending_trades)
            depth_pending = self._pending_depth is not None

        with self._snapshot_lock:
            cycles_total = self._cycles_total
            last_cycle_ms = round(self._last_cycle_ms, 3)
            avg_cycle_ms = round(self._total_cycle_ms / cycles_total, 3) if cycles_total else 0.0
            max_cycle_ms = round(self._max_cycle_ms, 3)
            last_cycle_completed_at_ms = self._last_cycle_completed_at_ms
            last_cycle_ts = self._last_cycle_ts
            started_ts = self._started_ts

        running = self._running and self._timer_task is not None and not self._timer_task.done()
        return {
            "interval_s": self._interval_s,
            "cycles_total": cycles_total,
            "last_cycle_ms": last_cycle_ms,
            "avg_cycle_ms": avg_cycle_ms,
            "max_cycle_ms": max_cycle_ms,
            "trades_buffered": trades_buffered,
            "depth_pending": depth_pending,
            "running": running,
            "last_cycle_completed_at_ms": last_cycle_completed_at_ms,
            "last_cycle_ts": last_cycle_ts,
            "started_ts": started_ts,
        }
