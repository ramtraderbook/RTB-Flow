"""Live intrabar data pump and data-delay telemetry (T14 / S21).

The stock Nautilus 1.231 ``LiveDataEngine._run_data_queue`` awaits one item and
calls ``_handle_data`` synchronously in a tight loop; while its queue has items
it never yields to the event loop, so order/fill events wait behind a market
burst.  This module replaces that one loop (after ``node.build()``) for live
intrabar paper/testnet sessions only, yielding every ``DATA_PUMP_SLICE_S``
seconds while preserving the stock loop's FIFO, sentinel, cancellation, error,
full-queue and restart semantics (including the bounded pending buffer).

It also carries the session's data-delay statistics: processing wall time minus
exchange event time per data kind (quote, trade, L2) and for exchange-origin
order events, with a rate-limited warning and the entry hold flag used by the
strategy.  Every per-event operation is O(1) and ``stats()`` is one cheap pass.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from array import array
from collections import deque
from typing import Any, Callable

try:  # pragma: no cover - import guard for minimal test doubles
    from nautilus_trader.model.data import QuoteTick as _QuoteTick
except Exception:  # pragma: no cover
    _QuoteTick = None

logger = logging.getLogger("live.data_pump")

# How often the pump gives the event loop a turn while its queue is non-empty.
DATA_PUMP_SLICE_S: float = 0.002
# A superseded quote is skipped only while a full quote was processed less than
# this much exchange event time ago.  This bounds due schedules during a burst
# that never stops.
SUPERSEDED_QUOTE_MAX_GAP_MS: float = 100.0
# New entries are held while a measured delay exceeds the session baseline by
# more than this, or above the absolute bad-delay ceiling.
DATA_DELAY_OVER_BASELINE_MS: float = 500.0
DATA_DELAY_WARN_INTERVAL_S: float = 5.0
# The baseline is the session's lowest observed delay (clock offset included),
# capped so a bad start cannot make every delay look normal.  Any delay above
# the absolute ceiling is bad regardless of the baseline (normal clock offset
# is part of the usual 133-171 ms; a >1 s processing delay is never normal).
DATA_DELAY_BASELINE_CEILING_MS: float = 500.0
DATA_DELAY_ABSOLUTE_CEILING_MS: float = 1000.0
# Samples with an impossible clock skew (> 1 h) are not real process delay
# (e.g. synthetic timestamps in test doubles); they do not enter the baseline.
DATA_DELAY_MAX_SAMPLE_MS: float = 3_600_000.0
# A high measurement stops holding entries after this long if its stream goes
# quiet (or the session stops receiving that kind).  The next normal sample of
# a live stream releases the hold immediately.
DELAY_HOLD_TTL_S: float = 1.0
# Pump pending-buffer capacity warning rate limit.
DATA_PUMP_CAPACITY_WARN_INTERVAL_S: float = 1.0
# Delay histogram: 1 ms bins up to 1 s, then 20 ms bins up to 10 s.  One pass
# computes p50 and p99; max is kept exactly separately.
_FINE_MAX_MS: int = 1000
_COARSE_STEP_MS: int = 20
_COARSE_MAX_MS: int = 10_000
_COARSE_BINS: int = (_COARSE_MAX_MS - _FINE_MAX_MS) // _COARSE_STEP_MS
_DELAY_HIST_BINS: int = _FINE_MAX_MS + _COARSE_BINS
_DELAY_KINDS = ("quote", "trade", "l2", "order_events")


class DataPumpInstallError(RuntimeError):
    """The data engine does not expose the attributes the pump replaces."""


# Current data item state, read by YAMLSignalStrategy.on_quote_tick only.
_current_quote_superseded: bool = False


def current_quote_superseded() -> bool:
    """True while the data engine is dispatching a quote with a newer one waiting."""
    return _current_quote_superseded


def _set_current_quote_superseded(value: bool) -> None:
    global _current_quote_superseded
    _current_quote_superseded = bool(value)


def _is_quote(data: Any) -> bool:
    return _QuoteTick is not None and isinstance(data, _QuoteTick)


def _bucket_index(delay_ms: float) -> int:
    if delay_ms < _FINE_MAX_MS:
        return int(delay_ms)
    index = _FINE_MAX_MS + int((delay_ms - _FINE_MAX_MS) // _COARSE_STEP_MS)
    return index if index < _DELAY_HIST_BINS else -1


def _bucket_value(index: int) -> float:
    if index < _FINE_MAX_MS:
        return float(index)
    return float(_FINE_MAX_MS + (index - _FINE_MAX_MS) * _COARSE_STEP_MS)


class _DelayTracker:
    """Constant-cost per-event statistics for one data kind."""

    __slots__ = (
        "kind", "count", "max_ms", "latest_ms", "episodes", "in_episode",
        "latest_high", "baseline_ms", "_raw_baseline_ms", "high_ts_s",
        "warn_count", "warnings", "_bins", "_overflow", "_last_warn_s",
        "_warn_interval_s",
    )

    def __init__(self, kind: str, warn_interval_s: float) -> None:
        self.kind = kind
        self.count = 0
        self.max_ms = 0.0
        self.latest_ms = 0.0
        self.episodes = 0
        self.in_episode = False
        self.latest_high = False
        self.baseline_ms = 0.0
        self._raw_baseline_ms = 0.0
        self.high_ts_s: float | None = None
        self.warn_count = 0
        self.warnings: list[str] = []
        self._bins = array("I", [0]) * _DELAY_HIST_BINS
        self._overflow = 0
        self._last_warn_s: float | None = None
        self._warn_interval_s = max(0.0, float(warn_interval_s))

    def _percentiles(self) -> tuple[float, float]:
        if self.count <= 0:
            return 0.0, 0.0
        target50 = max(1, math.ceil(self.count * 0.50))
        target99 = max(1, math.ceil(self.count * 0.99))
        cumulative = 0
        p50: float | None = None
        p99: float | None = None
        for index, value in enumerate(self._bins):
            if not value:
                continue
            cumulative += value
            if p50 is None and cumulative >= target50:
                p50 = _bucket_value(index)
            if cumulative >= target99:
                p99 = _bucket_value(index)
                break
        if p50 is None:
            p50 = float(self.max_ms)
        if p99 is None:
            p99 = float(self.max_ms)
        return p50, p99

    def record(self, delay_ms: float, *, now_s: float) -> bool:
        try:
            delay = float(delay_ms)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(delay):
            return False
        if delay < 0.0:
            delay = 0.0
        self.count += 1
        self.latest_ms = delay
        if delay > self.max_ms:
            self.max_ms = delay
        index = _bucket_index(delay)
        if index >= 0:
            self._bins[index] += 1
        else:
            self._overflow += 1
        # Session baseline: lowest observed delay including clock offset; it can
        # only come down, so a slow sustained delay cannot creep it upward.  A
        # bad start is capped so delays above the ceiling still count as bad.
        if self.count == 1 or delay < self._raw_baseline_ms:
            self._raw_baseline_ms = delay
        self.baseline_ms = min(
            self._raw_baseline_ms, DATA_DELAY_BASELINE_CEILING_MS,
        )
        threshold = self.baseline_ms + DATA_DELAY_OVER_BASELINE_MS
        high = (
            delay > threshold
            or delay > DATA_DELAY_ABSOLUTE_CEILING_MS
        )
        self.latest_high = high
        if high:
            self.high_ts_s = float(now_s)
            if not self.in_episode:
                self.episodes += 1
                self.in_episode = True
            if (
                self._last_warn_s is None
                or float(now_s) - self._last_warn_s >= self._warn_interval_s
            ):
                self._last_warn_s = float(now_s)
                self.warn_count += 1
                message = (
                    "Data delay for %s is %.1f ms (baseline %.1f ms, "
                    "%.1f ms over baseline, threshold %.1f ms); entries are "
                    "held while delayed, stops/closes/protection are not held."
                    % (
                        self.kind, delay, self.baseline_ms,
                        delay - self.baseline_ms,
                        DATA_DELAY_OVER_BASELINE_MS,
                    )
                )
                if len(self.warnings) < 8:
                    self.warnings.append(message)
                logger.warning(message)
        else:
            self.high_ts_s = None
            self.in_episode = False
        return high

    def stats(self) -> dict[str, Any]:
        p50, p99 = self._percentiles()
        return {
            "count": int(self.count),
            "p50_ms": round(p50, 1),
            "p99_ms": round(p99, 1),
            "max_ms": round(float(self.max_ms), 1),
            "p50": round(p50, 1),
            "p99": round(p99, 1),
            "max": round(float(self.max_ms), 1),
            "episodes": int(self.episodes),
            "baseline_ms": round(float(self.baseline_ms), 1),
            "latest_ms": round(float(self.latest_ms), 1),
            "warnings": int(self.warn_count),
            "overflow_samples": int(self._overflow),
        }


class DataDelayMonitor:
    """Per-session delay monitor for quote, trade, L2 and order events."""

    def __init__(
        self,
        *,
        warn_interval_s: float = DATA_DELAY_WARN_INTERVAL_S,
        use_l2: bool = True,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self._warn_interval_s = float(warn_interval_s)
        self._use_l2 = bool(use_l2)
        self._now = now_fn if now_fn is not None else time.monotonic
        self._trackers = {
            kind: _DelayTracker(kind, self._warn_interval_s)
            for kind in _DELAY_KINDS
        }
        # Quote and trade are the live market streams: the latest one says what
        # the data delay is now; the first normal one releases the hold.
        self._live_high = False
        self._live_ts_s: float | None = None

    def _record_delay(self, kind: str, delay_ms: float, now_s: float | None) -> None:
        tracker = self._trackers.get(kind)
        if tracker is None:
            return
        now = self._now() if now_s is None else float(now_s)
        high = tracker.record(delay_ms, now_s=now)
        if kind in ("quote", "trade"):
            self._live_high = high
            self._live_ts_s = now

    def record(
        self, kind: str, exchange_ts_ns: Any, processing_ts_ns: Any = None,
    ) -> None:
        try:
            exchange = int(exchange_ts_ns)
        except (TypeError, ValueError):
            return
        if exchange <= 0:
            return
        now_ns = time.time_ns() if processing_ts_ns is None else int(processing_ts_ns)
        delay_ms = (now_ns - exchange) / 1_000_000.0
        if delay_ms > DATA_DELAY_MAX_SAMPLE_MS:
            return
        self._record_delay(kind, delay_ms, self._now())

    def record_ms(self, kind: str, delay_ms: float, *, now_s: float | None = None) -> None:
        self._record_delay(kind, delay_ms, now_s)

    def entry_hold_active(self, now_s: float | None = None) -> bool:
        now = self._now() if now_s is None else float(now_s)
        if (
            self._live_high
            and self._live_ts_s is not None
            and now - self._live_ts_s <= DELAY_HOLD_TTL_S
        ):
            return True
        for kind in ("order_events", "l2"):
            if kind == "l2" and not self._use_l2:
                continue
            tracker = self._trackers[kind]
            if (
                tracker.latest_high
                and tracker.high_ts_s is not None
                and now - tracker.high_ts_s <= DELAY_HOLD_TTL_S
            ):
                return True
        return False

    def stats(self) -> dict[str, Any]:
        kinds = {kind: tracker.stats() for kind, tracker in self._trackers.items()}
        baselines = [
            kinds[kind]["baseline_ms"] for kind in _DELAY_KINDS
            if kinds[kind]["count"] > 0
        ]
        baseline = min(baselines) if baselines else 0.0
        out: dict[str, Any] = {
            "baseline_ms": round(float(baseline), 1),
            "threshold_over_baseline_ms": float(DATA_DELAY_OVER_BASELINE_MS),
            "baseline_ceiling_ms": float(DATA_DELAY_BASELINE_CEILING_MS),
            "absolute_ceiling_ms": float(DATA_DELAY_ABSOLUTE_CEILING_MS),
            "hold_ttl_s": float(DELAY_HOLD_TTL_S),
            "l2_enabled": bool(self._use_l2),
            "entry_hold": self.entry_hold_active(),
        }
        out.update(kinds)
        return out


class _DataPump:
    """Replacement for ``LiveDataEngine._run_data_queue``."""

    def __init__(self, engine: Any, *, slice_s: float = DATA_PUMP_SLICE_S) -> None:
        self.engine = engine
        self.slice_s = max(0.0, float(slice_s))
        self._processed = 0
        self._yields = 0
        self._quotes = 0
        self._trades = 0
        self._max_pending = 0
        self._errors = 0
        self._pending_limit = 0
        self._capacity_warn_count = 0
        self._last_capacity_warn_s: float | None = None
        self._original_run = getattr(engine, "_run_data_queue", None)

    def stats(self) -> dict[str, int]:
        return {
            "processed": self._processed,
            "yields": self._yields,
            "quotes": self._quotes,
            "trades": self._trades,
            "max_pending": self._max_pending,
            "pending_limit": self._pending_limit,
            "capacity_warnings": self._capacity_warn_count,
            "errors": self._errors,
        }

    def install(self) -> None:
        self.engine._run_data_queue = self.run
        self.engine._data_pump = self

    def _warn_pending_capacity(self, log: Any, pending_len: int) -> None:
        limit = self._pending_limit
        if limit <= 0 or pending_len < limit:
            return
        now = time.monotonic()
        if (
            self._last_capacity_warn_s is None
            or now - self._last_capacity_warn_s >= DATA_PUMP_CAPACITY_WARN_INTERVAL_S
        ):
            self._last_capacity_warn_s = now
            self._capacity_warn_count += 1
            log.warning(
                "data pump pending buffer at capacity (%d/%d); backpressure "
                "remains on the bounded data queue",
                pending_len, limit,
            )

    async def run(self) -> None:
        engine = self.engine
        queue = engine._data_queue
        sentinel = engine._sentinel
        log = engine._log
        log.debug("Data queue processing starting (qsize=%s)", engine.data_qsize())
        maxsize = int(getattr(queue, "maxsize", 0) or 0)
        pending_limit = maxsize if maxsize > 0 else 0
        self._pending_limit = pending_limit
        pending: deque[Any] = deque()
        quote_ts: dict[Any, deque[int]] = {}
        sentinel_pending = False

        def _can_drain() -> bool:
            return pending_limit <= 0 or len(pending) < pending_limit

        def _drain() -> None:
            nonlocal sentinel_pending
            if sentinel_pending:
                return
            while _can_drain():
                try:
                    new_item = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if new_item is sentinel:
                    sentinel_pending = True
                    break
                pending.append(new_item)
                if _is_quote(new_item):
                    quote_ts.setdefault(new_item.instrument_id, deque()).append(
                        int(new_item.ts_event)
                    )
            if len(pending) > self._max_pending:
                self._max_pending = len(pending)
            self._warn_pending_capacity(log, len(pending))

        try:
            while True:
                try:
                    if not pending and not sentinel_pending:
                        data = await queue.get()
                        if data is sentinel:
                            break
                        pending.append(data)
                        if _is_quote(data):
                            quote_ts.setdefault(data.instrument_id, deque()).append(
                                int(data.ts_event)
                            )
                    _drain()
                    slice_start = time.perf_counter()
                    while pending:
                        item = pending.popleft()
                        if _is_quote(item):
                            self._quotes += 1
                            qd = quote_ts.get(item.instrument_id)
                            ts = int(item.ts_event)
                            superseded = False
                            if qd:
                                if qd[0] == ts:
                                    qd.popleft()
                                else:
                                    try:
                                        qd.remove(ts)
                                    except ValueError:
                                        pass
                                if qd:
                                    superseded = qd[-1] > ts or any(
                                        value > ts for value in qd
                                    )
                                if not qd:
                                    quote_ts.pop(item.instrument_id, None)
                            _set_current_quote_superseded(superseded)
                            try:
                                engine._handle_data(item)
                            finally:
                                _set_current_quote_superseded(False)
                        else:
                            self._trades += 1
                            _set_current_quote_superseded(False)
                            engine._handle_data(item)
                        self._processed += 1
                        if (
                            self.slice_s > 0.0
                            and time.perf_counter() - slice_start >= self.slice_s
                        ):
                            self._yields += 1
                            await asyncio.sleep(0)
                            slice_start = time.perf_counter()
                            _drain()
                    if sentinel_pending:
                        break
                except asyncio.CancelledError:
                    log.warning("Data message queue canceled")
                    break
                except Exception as exc:
                    self._errors += 1
                    engine._handle_queue_exception(exc, "Data")
        finally:
            _set_current_quote_superseded(False)
            stopped_msg = "Data message queue stopped"
            if not queue.empty():
                log.warning(
                    "%s with %s message(s) on queue",
                    stopped_msg, engine.data_qsize(),
                )
            else:
                log.debug(stopped_msg)


_PUMP_REQUIRED_ATTRIBUTES = (
    "_data_queue",
    "_handle_data",
    "_handle_queue_exception",
    "_sentinel",
    "_log",
    "data_qsize",
    "_run_data_queue",
)


def _resolve_data_engine(node_or_engine: Any) -> Any:
    kernel = getattr(node_or_engine, "kernel", None)
    engine = getattr(kernel, "data_engine", None) if kernel is not None else None
    if engine is not None:
        return engine
    if hasattr(node_or_engine, "_data_queue") or hasattr(node_or_engine, "data_qsize"):
        return node_or_engine
    return None


def install_data_pump(
    node_or_engine: Any, *, slice_s: float = DATA_PUMP_SLICE_S,
) -> _DataPump:
    """Install the yielding data pump on a built TradingNode's data engine.

    Raises ``DataPumpInstallError`` with a clear message when the engine lacks
    the attributes this pump replaces; the launcher refuses the session rather
    than silently running the stock slow loop.
    """
    engine = _resolve_data_engine(node_or_engine)
    if engine is None:
        raise DataPumpInstallError(
            "intrabar live data pump: TradingNode data engine not found; "
            "refusing to run with the stock slow data loop"
        )
    missing = [
        attr for attr in _PUMP_REQUIRED_ATTRIBUTES
        if not hasattr(engine, attr)
    ]
    if missing:
        raise DataPumpInstallError(
            "intrabar live data pump: data engine lacks expected attribute(s) "
            f"{', '.join(missing)}; refusing to run with the stock slow data loop"
        )
    pump = _DataPump(engine, slice_s=slice_s)
    pump.install()
    return pump
