"""Scheduler para desacoplar ingesta y cómputo pesado de indicadores."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import threading
import time
from collections import deque
from typing import Any

from backend.engine.dom import DOMProcessor
from backend.utils.logger import get_logger

logger = get_logger(__name__)

SLOW_CYCLE_THRESHOLD_MS = 500.0
SUMMARY_LOG_INTERVAL_S = 300.0

# ── B3: presupuesto de GIL del worker thread ────────────────────────────
# Máximo de cómputo continuo (ms) antes de ceder el GIL al event loop.
GIL_YIELD_BUDGET_MS = 10.0
# Duración del sleep de yield. DEBE ser > 0: time.sleep(0) NO garantiza
# entregar el GIL al thread del loop en Windows (el worker lo re-adquiere
# inmediatamente — GIL convoy); un sleep positivo sí lo libera de verdad.
GIL_YIELD_SLEEP_S = 0.001
# Cada cuántos trades del loop per-trade se chequea el budget (el chequeo es
# un time.perf_counter(), barato, pero no gratis a 50k trades/ciclo).
_GIL_YIELD_CHECK_EVERY_TRADES = 64

# [SCHED-TIMING] — log per-phase breakdown every N cycles (~2 min at 2s interval)
_SCHED_TIMING_LOG_INTERVAL_CYCLES = 60

# FIX 5 (indicators re-audit): minimum gap (wall-clock, diagnostic/logging
# only — never a computed/published value, same exemption category as the
# other scheduling probes in this file) between two consecutive
# MissingSimTimeError observability logs, so a pathological trade stream
# that raises on every single trade can't flood the log.
_MISSING_SIM_TIME_LOG_INTERVAL_S = 30.0


def _is_missing_sim_time_error(exc: BaseException) -> bool:
    """Duck-types `MissingSimTimeError` by class name.

    The Legacy engine deliberately duplicates this exception class per
    sub-module (price_levels.py/volume_profile.py/vwap.py/
    vwap_multiperiod.py — "no acoplar los engines", see their docstrings)
    instead of sharing one import, so there is no single class to
    `isinstance()` against here without importing every duplicate.
    """
    return type(exc).__name__ == "MissingSimTimeError"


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
        indicator_source: str = 'legacy',
        node_client: Any | None = None,
        newest_exchange_ts: Any | None = None,
    ) -> None:
        """Inicializa buffers thread-safe y métricas del scheduler."""
        self._interval_s = max(interval_s, 0.1)
        self._buffer_lock = threading.Lock()
        self._snapshot_lock = threading.Lock()
        self._compute_lock = threading.Lock()
        self._timer_task: asyncio.Task[None] | None = None
        self._running = False
        self._main_loop = main_loop

        self._general_module = None if indicator_source == 'node' else general_module
        self._orderflow_module = None if indicator_source == 'node' else orderflow_module
        self._depth_module = depth_module
        self._signal_engine = None if indicator_source == 'node' else signal_engine
        self._indicator_registry = indicator_registry
        self._indicator_source = indicator_source
        self._node_client = node_client
        self._newest_exchange_ts = newest_exchange_ts or (lambda: None)
        self._node_keys_lock = threading.Lock()
        self._node_keys = {'general': set(), 'orderflow': set()}
        if indicator_source == 'node':
            contract_path = Path(__file__).resolve().parents[1] / 'indicators/data_indicator_keys.json'
            contract = json.loads(contract_path.read_text(encoding='utf-8'))
            for module in self._node_keys:
                self._node_keys[module].update(contract[module])

        self._pending_depth: dict[str, Any] | None = None
        self._pending_mark_price: dict[str, Any] | None = None
        self._pending_bars: dict[str, dict[str, Any]] = {}
        self._pending_trades: deque[dict[str, Any]] = deque(maxlen=50_000)  # ~5x peak BTC trade rate at 2s cycle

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

        # ── [SCHED-TIMING] per-phase accumulators ──────────────────────────
        # Running max per phase (across all cycles since startup, never reset)
        self._phase_max_ms: dict[str, float] = {
            "module_3_0": 0.0,
            "module_3_1": 0.0,
            "module_3_2": 0.0,
            "signal_eval": 0.0,
            "serialize": 0.0,
        }
        # Accumulator for averaging over the timing window
        self._phase_sum_ms: dict[str, float] = {k: 0.0 for k in self._phase_max_ms}
        self._timing_window_cycles: int = 0

        # ── B3: estado del yield de GIL (telemetría/scheduling, nunca llega a
        # un valor computado — exento de la regla wall-clock, misma categoría
        # que los probes de timing de arriba) ────────────────────────────────
        self._gil_yield_budget_ms: float = GIL_YIELD_BUDGET_MS
        self._yield_marker: float = 0.0          # perf_counter del último yield
        self._cycle_max_gil_hold_ms: float = 0.0  # máximo del ciclo en curso
        self._last_max_gil_hold_ms: float = 0.0   # máximo del ÚLTIMO ciclo (stats)
        self._window_max_gil_hold_ms: float = 0.0  # máximo de la ventana [SCHED-TIMING]

        # FIX 5 (indicators re-audit): observability for MissingSimTimeError
        # dropped trades (rate-limited log timestamp — diagnostic only).
        self._missing_sim_time_last_log_ts: float = 0.0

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
        # ── [MEM-DISCOVER] one-shot at startup ─────────────────────────────
        self._run_mem_discover()

    def _run_mem_discover(self) -> None:
        """Inspects real tracker objects and logs [MEM-DISCOVER] once at startup.

        Patterns searched: _history, _buffer, _deque, _cache, _state, _window, _snap.
        Logs attribute name, type, current size, and maxlen (if deque).
        Targets: net_positions, oi, price_levels, volume_profile, freshness, context_evaluator.
        """
        import inspect

        def _deque_info(attr_name: str, obj: object) -> str | None:
            from collections import deque as _deque
            if not isinstance(obj, (_deque, dict, list)):
                return None
            if isinstance(obj, _deque):
                ml = obj.maxlen
                flag = "!!!" if ml is None else ""
                return f"{attr_name}(deque,{len(obj)},maxlen={ml}){flag}"
            if isinstance(obj, dict):
                # dict of deques (e.g. _windows, _snap_history)
                total = sum(len(v) for v in obj.values() if isinstance(v, _deque))
                no_maxlen = any(
                    v.maxlen is None for v in obj.values() if isinstance(v, _deque)
                )
                flag = "!!!" if no_maxlen else ""
                return f"{attr_name}(dict[deque],n={len(obj)},items={total}){flag}"
            if isinstance(obj, list):
                return f"{attr_name}(list,{len(obj)})"
            return None

        _PATTERNS = ("_history", "_buffer", "_deque", "_cache", "_state", "_window", "_snap", "_windows")

        def _discover(label: str, target: object) -> None:
            if target is None:
                return
            parts = []
            for name in dir(target):
                if not any(name.startswith(p) or p in name for p in _PATTERNS):
                    continue
                if name.startswith("__"):
                    continue
                try:
                    val = getattr(target, name)
                except Exception:
                    continue
                if callable(val):
                    continue
                info = _deque_info(name, val)
                if info:
                    parts.append(info)
            if parts:
                logger.info("[MEM-DISCOVER] %s: %s", label, ", ".join(parts))

        # General module sub-trackers
        gm = self._general_module
        if gm is not None:
            _discover("net_positions", getattr(gm, "net_positions", None))
            _discover("open_interest", getattr(gm, "oi", None))
            _discover("price_levels", getattr(gm, "price_levels", None))
            _discover("volume_profile", getattr(gm, "volume_profile", None))
            _discover("volume_analyzer", getattr(gm, "volume_analyzer", None))
            _discover("trade_activity", getattr(gm, "trade_activity", None))
            _discover("bar_stats", getattr(gm, "bar_stats", None))

        # Depth module sub-trackers
        dm = self._depth_module
        if dm is not None:
            _discover("book_tracker", getattr(dm, "book_tracker", None))
            _discover("wall_persistence", getattr(dm, "wall_persistence", None))

        # Signal engine freshness + context_evaluator
        se = self._signal_engine
        if se is not None:
            _discover("signal_engine.freshness", getattr(se, "freshness", None))
            _discover("signal_engine.context_evaluator", getattr(se, "context_evaluator", None))

        # ── MEM-TRACK setup ─────────────────────────────────────────────────
        self._mem_track_last_ts: float = time.time()
        self._MEM_TRACK_INTERVAL_S: float = 300.0  # 5 minutes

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
        """Ejecuta una coroutine en el loop principal desde el thread de cómputo.

        C2: el `future.result()` bloquea al WORKER con el GIL LIBERADO (la
        coroutine corre en el main loop) — ese span NO es GIL hold. Se
        contabiliza el hold real acumulado hasta acá y se resetea el marker
        al salir del wait, para que `max_gil_hold_ms` no lo incluya. Sin
        sleep antes del wait: el wait mismo ya entrega el GIL al loop.
        """
        if coroutine is None or self._main_loop is None or self._main_loop.is_closed():
            return None
        future = asyncio.run_coroutine_threadsafe(coroutine, self._main_loop)
        if timeout is None:
            return future
        gap_ms = (time.perf_counter() - self._yield_marker) * 1000.0
        if gap_ms > self._cycle_max_gil_hold_ms:
            self._cycle_max_gil_hold_ms = gap_ms
        try:
            return future.result(timeout=timeout)
        finally:
            # Reset SIEMPRE (también en timeout/excepción): el tiempo dentro
            # del wait transcurrió con el GIL liberado.
            self._yield_marker = time.perf_counter()

    def _maybe_yield(self) -> None:
        """Cede el GIL si el cómputo continuo superó el budget (B3).

        Interleaving PURO: las mismas llamadas ocurren en el mismo orden —
        solo se intercala un `time.sleep(>0)` para que el event loop (que lee
        el WS de Binance) pueda tomar el GIL. `time.perf_counter()` acá es
        telemetría/scheduling, nunca alcanza un valor computado ni publicado
        (exento de la regla wall-clock, misma categoría que los probes
        [SCHED-TIMING]).
        """
        now = time.perf_counter()
        gap_ms = (now - self._yield_marker) * 1000.0
        if gap_ms > self._cycle_max_gil_hold_ms:
            self._cycle_max_gil_hold_ms = gap_ms
        if gap_ms >= self._gil_yield_budget_ms:
            time.sleep(GIL_YIELD_SLEEP_S)
            self._yield_marker = time.perf_counter()

    def _compute_cycle_sync(self) -> dict[str, Any]:
        """Ejecuta el ciclo completo de cómputo desacoplado del event loop."""
        with self._compute_lock:
            started = time.perf_counter()
            computed_at_ms = int(time.time() * 1000)

            # B3: reset de los marcadores de GIL-hold del ciclo.
            self._yield_marker = started
            self._cycle_max_gil_hold_ms = 0.0

            depth_data, trades, mark_price, bars = self._swap_buffers()

            # ── [SCHED-TIMING] Phase 1: Module 3.0 (General) ───────────────
            _p0 = time.perf_counter()

            _missing_sim_time_dropped = 0

            if trades and self._depth_module and hasattr(self._depth_module, "process_trade_sync"):
                for _i, trade in enumerate(trades):
                    try:
                        self._depth_module.process_trade_sync(trade)
                    except Exception as exc:
                        if not _is_missing_sim_time_error(exc):
                            raise
                        _missing_sim_time_dropped += 1
                    if _i % _GIL_YIELD_CHECK_EVERY_TRADES == 0:
                        self._maybe_yield()

            if trades and self._orderflow_module and hasattr(self._orderflow_module, "process_trade_sync"):
                for _i, trade in enumerate(trades):
                    try:
                        self._orderflow_module.process_trade_sync(trade)
                    except Exception as exc:
                        if not _is_missing_sim_time_error(exc):
                            raise
                        _missing_sim_time_dropped += 1
                    if _i % _GIL_YIELD_CHECK_EVERY_TRADES == 0:
                        self._maybe_yield()

            if trades and self._general_module and hasattr(self._general_module, "process_trade_sync"):
                for _i, trade in enumerate(trades):
                    try:
                        self._general_module.process_trade_sync(trade)
                    except Exception as exc:
                        if not _is_missing_sim_time_error(exc):
                            raise
                        _missing_sim_time_dropped += 1
                    if _i % _GIL_YIELD_CHECK_EVERY_TRADES == 0:
                        self._maybe_yield()

            # FIX 5 (indicators re-audit): MissingSimTimeError is now
            # fail-loud from several value paths (see backend/indicators/
            # general/{price_levels,volume_profile,vwap,vwap_multiperiod}.py).
            # A mid-cycle raise from process_trade_sync() used to silently
            # drop the REST of that trade batch for the affected module,
            # surfacing only as one generic "IndicatorScheduler compute
            # error" log at the _timer_loop level (no indication of WHICH
            # trades were lost, or that it's a wiring bug rather than a
            # transient runtime condition). Per-trade isolation here keeps
            # the fail-loud CONTRACT (the underlying bug still needs fixing
            # — this does NOT swallow it silently) while preventing one bad
            # trade from taking down the rest of the batch, and makes the
            # data loss observable via a rate-limited ERROR log naming it
            # explicitly as a wiring bug. Any OTHER exception type still
            # propagates unchanged (re-raised above) to _timer_loop's
            # existing generic handler — this fix does not touch that path.
            if _missing_sim_time_dropped > 0:
                now_mono = time.monotonic()
                if now_mono - self._missing_sim_time_last_log_ts >= _MISSING_SIM_TIME_LOG_INTERVAL_S:
                    self._missing_sim_time_last_log_ts = now_mono
                    logger.error(
                        "[INDICATOR-SCHEDULER-WIRING-BUG] MissingSimTimeError dropped "
                        "%d trade(s) this cycle across depth/orderflow/general modules "
                        "— this is a WIRING BUG (a value path received a trade without "
                        "valid sim-time), not a transient runtime condition. Rest of "
                        "the batch was still processed (per-trade isolation).",
                        _missing_sim_time_dropped,
                    )

            if mark_price and self._general_module and hasattr(self._general_module, "process_mark_price_sync"):
                self._general_module.process_mark_price_sync(mark_price)

            self._maybe_yield()
            _t_mod30 = (time.perf_counter() - _p0) * 1000.0

            # ── [SCHED-TIMING] Phase 2: Module 3.2 (Depth) ─────────────────
            _p1 = time.perf_counter()

            if depth_data and isinstance(depth_data.get("bids"), dict):
                # B4: forma CRUDA (copy_book_raw del loop) → materializar acá,
                # en el worker thread, UNA vez por ciclo. La expresión es la
                # legacy VERBATIM (materialize_snapshot); process_depth_sync
                # sigue recibiendo la MISMA forma lista de siempre — ese
                # boundary de fidelity compartido con backtest NO cambia.
                depth_data = DOMProcessor.materialize_snapshot(depth_data)

            if depth_data and self._depth_module and hasattr(self._depth_module, "process_depth_sync"):
                self._depth_module.process_depth_sync(depth_data)

            self._maybe_yield()
            _t_mod32 = (time.perf_counter() - _p1) * 1000.0

            # ── [SCHED-TIMING] Phase 3: Module 3.1 (OrderFlow bar closes) ──
            _p2 = time.perf_counter()

            for timeframe, bar_data in bars:
                self._maybe_yield()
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

            _t_mod31 = (time.perf_counter() - _p2) * 1000.0

            # ── [SCHED-TIMING] Phase 4: Signal evaluation ───────────────────
            self._maybe_yield()
            _p3 = time.perf_counter()

            if self._signal_engine:
                try:
                    self._run_async_on_main_loop(
                        self._signal_engine.evaluate(),
                        timeout=max(self._interval_s * 2, 2.0),
                    )
                except Exception as exc:  # pragma: no cover - guard de runtime
                    logger.warning("IndicatorScheduler signal evaluate error: %s", exc)

            _t_signal = (time.perf_counter() - _p3) * 1000.0

            # ── [SCHED-TIMING] Phase 5: Serialize snapshot ──────────────────
            _p4 = time.perf_counter()

            snapshot = self.frontend_snapshot()

            _t_serialize = (time.perf_counter() - _p4) * 1000.0

            # B3: contabilizar el tramo final del ciclo en el máximo de GIL-hold.
            self._maybe_yield()

            cycle_ms = round((time.perf_counter() - started) * 1000.0, 3)
            trades_count = len(trades)
            depth_pending = depth_data is not None
            bars_count = len(bars)
            completed_at_ts = time.time()
            summary_payload: tuple[float, float, int, int, int] | None = None
            timing_payload: dict | None = None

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

                # ── [SCHED-TIMING] accumulate per-phase stats ───────────────
                _phases_this = {
                    "module_3_0": _t_mod30,
                    "module_3_1": _t_mod31,
                    "module_3_2": _t_mod32,
                    "signal_eval": _t_signal,
                    "serialize": _t_serialize,
                }
                for ph, ms in _phases_this.items():
                    self._phase_sum_ms[ph] += ms
                    if ms > self._phase_max_ms[ph]:
                        self._phase_max_ms[ph] = ms
                self._timing_window_cycles += 1

                # ── B3: publicar el máximo de GIL-hold del ciclo (se resetea
                # por ciclo; la ventana [SCHED-TIMING] guarda su propio máx) ──
                self._last_max_gil_hold_ms = self._cycle_max_gil_hold_ms
                if self._cycle_max_gil_hold_ms > self._window_max_gil_hold_ms:
                    self._window_max_gil_hold_ms = self._cycle_max_gil_hold_ms

                if self._timing_window_cycles >= _SCHED_TIMING_LOG_INTERVAL_CYCLES:
                    n = self._timing_window_cycles
                    timing_payload = {
                        "cycle": self._cycles_total,
                        "n": n,
                        "module_3_0_avg": round(self._phase_sum_ms["module_3_0"] / n, 2),
                        "module_3_1_avg": round(self._phase_sum_ms["module_3_1"] / n, 2),
                        "module_3_2_avg": round(self._phase_sum_ms["module_3_2"] / n, 2),
                        "signal_eval_avg": round(self._phase_sum_ms["signal_eval"] / n, 2),
                        "serialize_avg": round(self._phase_sum_ms["serialize"] / n, 2),
                        "total_avg": round(self._total_cycle_ms / self._cycles_total, 2),
                        "module_3_0_max": round(self._phase_max_ms["module_3_0"], 2),
                        "module_3_1_max": round(self._phase_max_ms["module_3_1"], 2),
                        "module_3_2_max": round(self._phase_max_ms["module_3_2"], 2),
                        "signal_eval_max": round(self._phase_max_ms["signal_eval"], 2),
                        "serialize_max": round(self._phase_max_ms["serialize"], 2),
                        "total_max": round(self._max_cycle_ms, 2),
                        "gil_hold_max": round(self._window_max_gil_hold_ms, 2),
                    }
                    # Reset window accumulators (keep lifetime maxes)
                    for ph in self._phase_sum_ms:
                        self._phase_sum_ms[ph] = 0.0
                    self._timing_window_cycles = 0
                    self._window_max_gil_hold_ms = 0.0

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
                    # ── [MEM-TRACK] emit every 5 minutes alongside summary ──────
                    self._emit_mem_track()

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

            if timing_payload is not None:
                tp = timing_payload
                logger.info(
                    "[SCHED-TIMING] cycle=%d n=%d | "
                    "3_0=%.1fms(max %.1f) 3_1=%.1fms(max %.1f) 3_2=%.1fms(max %.1f) "
                    "signal=%.1fms(max %.1f) serial=%.1fms(max %.1f) | "
                    "total_avg=%.1fms total_max=%.1fms gil_hold_max=%.1fms",
                    tp["cycle"], tp["n"],
                    tp["module_3_0_avg"], tp["module_3_0_max"],
                    tp["module_3_1_avg"], tp["module_3_1_max"],
                    tp["module_3_2_avg"], tp["module_3_2_max"],
                    tp["signal_eval_avg"], tp["signal_eval_max"],
                    tp["serialize_avg"], tp["serialize_max"],
                    tp["total_avg"], tp["total_max"], tp["gil_hold_max"],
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

    def _emit_mem_track(self) -> None:
        """Logs [MEM-TRACK] with current sizes of known deques.

        Uses attribute names discovered at startup via _run_mem_discover.
        Flags deques with no maxlen (unbounded) with !!!.
        """
        from collections import deque as _deque

        def _fmt_deque(obj: object, name: str) -> str:
            if isinstance(obj, _deque):
                ml = obj.maxlen
                flag = "!!!" if ml is None else ""
                return f"{name}={len(obj)}/{ml}{flag}"
            if isinstance(obj, dict):
                parts = []
                for k, v in obj.items():
                    if isinstance(v, _deque):
                        ml = v.maxlen
                        flag = "!!!" if ml is None else ""
                        parts.append(f"{k}={len(v)}/{ml}{flag}")
                return f"{name}={{" + ",".join(parts) + "}"
            return ""

        gm = self._general_module
        if gm is not None:
            net = getattr(gm, "net_positions", None)
            oi  = getattr(gm, "oi", None)
            vp  = getattr(gm, "volume_profile", None)

            parts_net: list[str] = []
            if net:
                for attr in ("_history_short", "_history_week", "_price_history_short"):
                    v = getattr(net, attr, None)
                    if v is not None:
                        parts_net.append(_fmt_deque(v, attr))
            if parts_net:
                logger.info("[MEM-TRACK] net_positions: %s", " ".join(parts_net))

            parts_oi: list[str] = []
            if oi:
                for attr in ("_history_short", "_history_long", "_history_week", "_price_history_short"):
                    v = getattr(oi, attr, None)
                    if v is not None:
                        parts_oi.append(_fmt_deque(v, attr))
            if parts_oi:
                logger.info("[MEM-TRACK] open_interest: %s", " ".join(parts_oi))

            if vp:
                for attr in ("_naked_vpocs", "_bar_history"):
                    v = getattr(vp, attr, None)
                    if v is not None:
                        if isinstance(v, dict):
                            sizes = {k2: len(v2) for k2, v2 in v.items()}
                            logger.info("[MEM-TRACK] volume_profile.%s: %s", attr, sizes)
                        elif isinstance(v, _deque):
                            logger.info("[MEM-TRACK] volume_profile.%s: %s", attr, _fmt_deque(v, attr))

        dm = self._depth_module
        if dm is not None:
            bt = getattr(dm, "book_tracker", None)
            if bt:
                for attr in ("_bids", "_asks", "_trade_buffer", "_changes_buffer"):
                    v = getattr(bt, attr, None)
                    if v is not None:
                        if isinstance(v, dict):
                            logger.info("[MEM-TRACK] book_tracker.%s: len=%d", attr, len(v))
                        elif isinstance(v, _deque):
                            logger.info("[MEM-TRACK] book_tracker.%s: %s", attr, _fmt_deque(v, attr))

    def node_health_state(self) -> dict[str, Any] | None:
        """Return node freshness without fetching indicator values."""
        if self._indicator_source != 'node':
            return None
        if self._node_client is None:
            return {'fresh': False, 'seq': None, 'age_ms': None, 'last_trade_ts_ms': None}
        return self._node_client.state(self._newest_exchange_ts())

    def node_snapshot(self) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Atomically capture source metadata and values, or None in legacy modes."""
        if self._indicator_source != 'node':
            return None
        state, values = (self._node_client.snapshot(self._newest_exchange_ts()) if self._node_client
                         else ({'fresh': False, 'seq': None, 'age_ms': None}, {}))
        metadata = {'mode': 'node', **{key: state.get(key) for key in ('fresh', 'seq', 'age_ms')}}
        return metadata, values if state['fresh'] else {}

    def frontend_snapshot(self, snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
        """Produce the WS snapshot without replacing legacy depth."""
        if snapshot is None:
            snapshot = self._indicator_registry.get_frontend_snapshot() if self._indicator_registry else {}
        if self._indicator_source != 'node':
            return snapshot
        metadata, values = self.node_snapshot()
        result = dict(snapshot)
        all_values = (self._indicator_registry.get_snapshot()
                      if self._indicator_registry and hasattr(self._indicator_registry, 'get_snapshot') else snapshot)
        with self._node_keys_lock:
            for module in ('general', 'orderflow'):
                self._node_keys[module].update(all_values.get(module, {}))
                self._node_keys[module].update(snapshot.get(module, {}))
                result[module] = {key: values.get(key) for key in self._node_keys[module]}
        result['indicator_source'] = metadata
        return result

    def get_latest_snapshot(self) -> dict[str, Any] | None:
        """Retorna el último snapshot computado de forma thread-safe."""
        with self._snapshot_lock:
            snapshot = self._latest_snapshot
            snapshot = dict(snapshot) if snapshot is not None else None
        return self.frontend_snapshot(snapshot) if snapshot is not None and self._indicator_source == 'node' else snapshot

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
            max_gil_hold_ms = round(self._last_max_gil_hold_ms, 3)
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
            "max_gil_hold_ms": max_gil_hold_ms,
            "trades_buffered": trades_buffered,
            "depth_pending": depth_pending,
            "running": running,
            "last_cycle_completed_at_ms": last_cycle_completed_at_ms,
            "last_cycle_ts": last_cycle_ts,
            "started_ts": started_ts,
        }
