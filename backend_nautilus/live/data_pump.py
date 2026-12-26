"""Live intrabar data pump and data-delay telemetry (T14 / S21).

The stock Nautilus 1.231 ``LiveDataEngine._run_data_queue`` awaits one item and
calls ``_handle_data`` synchronously in a tight loop; while its queue has items
it never yields to the event loop, so order/fill events wait behind a market
burst.  This module replaces that one loop (after ``node.build()``) for live
intrabar paper/testnet sessions only, yielding every ``DATA_PUMP_SLICE_S``
seconds while preserving the stock loop's FIFO, sentinel, cancellation, error,
full-queue and restart semantics.  It keeps no private prefetch buffer: the
bounded Nautilus queue keeps its capacity/backpressure and tiny test queues
drain in one synchronous step like the stock loop.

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
# Session minimum delay is taken over a sliding window of processing time: a
# constant or slowly drifting local clock offset cancels, while a real burst
# stays above the recent minimum.  Long enough that a real delay longer than
# 15 s (the old window) is not absorbed as the normal baseline; a healthy
# clock step still adapts within this window.
DATA_DELAY_BASELINE_WINDOW_S: float = 90.0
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
        "_warn_interval_s", "_minq", "_min_window_s", "_trusted",
    )

    def __init__(
        self, kind: str, warn_interval_s: float,
        *, min_window_s: float = DATA_DELAY_BASELINE_WINDOW_S,
    ) -> None:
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
        self._minq: deque[tuple[float, float]] = deque()
        self._min_window_s = max(0.05, float(min_window_s))
        self._trusted = False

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

    def record(
        self, delay_ms: float, *, now_s: float, trusted: bool = False,
    ) -> bool:
        try:
            delay = float(delay_ms)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(delay):
            return False
        self._trusted = bool(trusted)
        if trusted and delay < 0.0:
            delay = 0.0
        shown = delay if delay >= 0.0 else 0.0
        self.count += 1
        self.latest_ms = delay
        if shown > self.max_ms:
            self.max_ms = shown
        index = _bucket_index(shown)
        if index >= 0:
            self._bins[index] += 1
        else:
            self._overflow += 1
        # Sliding minimum of the measured delay (including any uncompensated
        # local clock offset).  Subtracting it makes the high-delay test
        # independent of a constant offset and follows slow clock drift, while
        # a real burst stays well above the recent minimum.
        now_value = float(now_s)
        window_start = now_value - self._min_window_s
        while self._minq and self._minq[0][0] < window_start:
            self._minq.popleft()
        while self._minq and self._minq[-1][1] >= delay:
            self._minq.pop()
        self._minq.append((now_value, delay))
        min_raw = self._minq[0][1]
        if trusted:
            # Delay is already in the exchange clock: keep the historical cap
            # and absolute ceiling (a real >1 s delay is never normal).
            if self.count == 1 or min_raw < self._raw_baseline_ms:
                self._raw_baseline_ms = min_raw
            self.baseline_ms = min(
                self._raw_baseline_ms, DATA_DELAY_BASELINE_CEILING_MS,
            )
        else:
            # No exchange clock offset: the session minimum is the reference.
            self._raw_baseline_ms = min_raw
            self.baseline_ms = min_raw
        threshold = self.baseline_ms + DATA_DELAY_OVER_BASELINE_MS
        high = delay > threshold or (
            trusted and delay > DATA_DELAY_ABSOLUTE_CEILING_MS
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
        clock_offset_fn: Callable[[], float | None] | None = None,
    ) -> None:
        self._warn_interval_s = float(warn_interval_s)
        self._use_l2 = bool(use_l2)
        self._now = now_fn if now_fn is not None else time.monotonic
        self._clock_offset_fn = clock_offset_fn
        self._clock_offset_ms: float | None = None
        self._clock_warned = False
        self._trackers = {
            kind: _DelayTracker(kind, self._warn_interval_s)
            for kind in _DELAY_KINDS
        }
        # Quote and trade are the live market streams: the latest one says what
        # the data delay is now; the first normal one releases the hold.
        self._live_high = False
        self._live_ts_s: float | None = None

    def set_clock_offset_ms(self, value: float | None) -> None:
        """Set local-wall-clock minus exchange-time offset in milliseconds."""
        if value is None:
            self._clock_offset_ms = None
            return
        try:
            offset = float(value)
        except (TypeError, ValueError):
            return
        if math.isfinite(offset):
            self._clock_offset_ms = offset

    def _resolve_clock_offset_ms(self) -> float | None:
        # Asked every time: the provider measures again during the session.
        fn = self._clock_offset_fn
        if fn is not None:
            try:
                value = fn()
            except Exception:
                value = None
            if value is not None:
                self.set_clock_offset_ms(value)
        return self._clock_offset_ms

    def _record_delay(
        self, kind: str, delay_ms: float, now_s: float | None,
        *, trusted: bool = False,
    ) -> None:
        tracker = self._trackers.get(kind)
        if tracker is None:
            return
        now = self._now() if now_s is None else float(now_s)
        if not trusted:
            # An uncompensated clock offset shows up as a large minimum raw
            # delay.  Say so once, naming the clock (never the market data).
            if (
                not self._clock_warned
                and tracker.count > 0
                and tracker.baseline_ms > DATA_DELAY_BASELINE_CEILING_MS
            ):
                self._clock_warned = True
                logger.warning(
                    "Local wall clock is %.0f ms from the exchange clock "
                    "(session minimum sample %.0f ms); delays are measured "
                    "relative to the session minimum so the clock never holds "
                    "entries.",
                    tracker.baseline_ms, tracker.baseline_ms,
                )
        high = tracker.record(delay_ms, now_s=now, trusted=trusted)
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
        raw_delay_ms = (now_ns - exchange) / 1_000_000.0
        if raw_delay_ms > DATA_DELAY_MAX_SAMPLE_MS:
            return
        offset_ms = self._resolve_clock_offset_ms()
        if offset_ms is not None:
            self._record_delay(
                kind, raw_delay_ms - offset_ms, self._now(), trusted=True,
            )
        else:
            self._record_delay(kind, raw_delay_ms, self._now(), trusted=False)

    def record_ms(self, kind: str, delay_ms: float, *, now_s: float | None = None) -> None:
        self._record_delay(kind, delay_ms, now_s, trusted=True)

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
            "baseline_window_s": float(DATA_DELAY_BASELINE_WINDOW_S),
            "clock_offset_ms": self._clock_offset_ms,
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
            # Nautilus' Logger takes one finished message, never % arguments.
            log.warning(
                f"data pump pending buffer at capacity ({pending_len}/{limit}); "
                "backpressure remains on the bounded data queue",
            )

    async def run(self) -> None:
        engine = self.engine
        queue = engine._data_queue
        sentinel = engine._sentinel
        log = engine._log
        log.debug(f"Data queue processing starting (qsize={engine.data_qsize()})")
        maxsize = int(getattr(queue, "maxsize", 0) or 0)
        pending_limit = maxsize if maxsize > 0 else 0
        self._pending_limit = pending_limit
        # Waiting-quote timestamps of the bounded Nautilus queue only: no
        # private prefetch buffer, so capacity, FIFO order and backpressure are
        # exactly the stock loop's (queues of 2..7 included).
        wait_quotes: dict[Any, list[deque[int]]] = {}
        sentinel_queued = False
        # A bounded queue that actually filled has ThrottledEnqueuer waiters:
        # the stock loop drains without yielding, and yielding there lets newer
        # call_soon puts overtake the waiters (queues of 2..7).  A queue that
        # never fills (the production 100000 queue) yields every slice.
        backpressure_seen = False
        # Tiny bounded queues (2..7) are ThrottledEnqueuer/backpressure test
        # configurations where the stock loop drains in one synchronous step;
        # the production data queue (100000) yields every slice.
        tiny_bounded = 0 < pending_limit < 64
        # A sub-millisecond slice would yield every item; coalesce to a
        # realistic scheduler slice (production uses DATA_PUMP_SLICE_S = 2 ms).
        effective_slice_s = (
            max(self.slice_s, 0.0005) if self.slice_s > 0.0 else 0.0
        )

        def _track_put(item: Any) -> None:
            if not _is_quote(item) or sentinel_queued:
                return
            iid = item.instrument_id
            ts = int(item.ts_event)
            pair = wait_quotes.get(iid)
            if pair is None:
                pair = [deque(), deque()]
                wait_quotes[iid] = pair
            qd, md = pair
            qd.append(ts)
            while md and md[-1] < ts:
                md.pop()
            md.append(ts)

        def _consume_quote(item: Any) -> bool:
            iid = item.instrument_id
            pair = wait_quotes.get(iid)
            if pair is None:
                return False
            qd, md = pair
            ts = int(item.ts_event)
            if qd:
                if qd[0] == ts:
                    qd.popleft()
                else:
                    try:
                        qd.remove(ts)
                    except ValueError:
                        pass
            if md:
                if md[0] == ts:
                    md.popleft()
                else:
                    try:
                        md.remove(ts)
                    except ValueError:
                        pass
            if not qd:
                wait_quotes.pop(iid, None)
            return bool(md and md[0] > ts)

        for existing in list(getattr(queue, "_queue", ())):
            if existing is sentinel:
                sentinel_queued = True
                break
            _track_put(existing)
        original_put_nowait = queue.put_nowait

        def tracked_put_nowait(item: Any) -> None:
            nonlocal sentinel_queued, backpressure_seen
            original_put_nowait(item)
            if item is sentinel:
                sentinel_queued = True
            else:
                _track_put(item)
            qsize = queue.qsize()
            if qsize > self._max_pending:
                self._max_pending = qsize
            if pending_limit > 0 and qsize >= pending_limit:
                backpressure_seen = True
                self._warn_pending_capacity(log, qsize)

        put_wrapped = False
        try:
            queue.put_nowait = tracked_put_nowait
            put_wrapped = True
        except Exception:
            put_wrapped = False

        try:
            slice_start = time.perf_counter()
            while True:
                try:
                    if queue.empty():
                        data = await queue.get()
                        slice_start = time.perf_counter()
                        if data is sentinel:
                            break
                        if not put_wrapped:
                            _track_put(data)
                    else:
                        qsize = queue.qsize()
                        if qsize > self._max_pending:
                            self._max_pending = qsize
                        if pending_limit > 0 and qsize >= pending_limit:
                            backpressure_seen = True
                            self._warn_pending_capacity(log, qsize)
                        data = queue.get_nowait()
                        if data is sentinel:
                            break
                        if not put_wrapped:
                            _track_put(data)
                    if _is_quote(data):
                        self._quotes += 1
                        superseded = _consume_quote(data)
                        _set_current_quote_superseded(superseded)
                        try:
                            engine._handle_data(data)
                        finally:
                            _set_current_quote_superseded(False)
                    else:
                        self._trades += 1
                        _set_current_quote_superseded(False)
                        engine._handle_data(data)
                    self._processed += 1
                    if (
                        effective_slice_s > 0.0
                        and not tiny_bounded
                        and not backpressure_seen
                        and time.perf_counter() - slice_start >= effective_slice_s
                    ):
                        self._yields += 1
                        await asyncio.sleep(0)
                        slice_start = time.perf_counter()
                except asyncio.CancelledError:
                    log.warning("Data message queue canceled")
                    break
                except Exception as exc:
                    self._errors += 1
                    engine._handle_queue_exception(exc, "Data")
        finally:
            if put_wrapped:
                try:
                    queue.put_nowait = original_put_nowait
                except Exception:
                    pass
            _set_current_quote_superseded(False)
            stopped_msg = "Data message queue stopped"
            waiting = engine.data_qsize()
            if waiting:
                log.warning(f"{stopped_msg} with {waiting} message(s) on queue")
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
