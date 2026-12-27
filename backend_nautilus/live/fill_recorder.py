"""LiveFillRecorder -- Side-car Nautilus Actor that records the strategy's own
order fills (OrderFilled events) to JSONL, for backtest-vs-real fill fidelity
verification (finding H3: no independent real-fill evidence exists today).

Writes to: {capture_root}/{session_id}/fills/fills.jsonl
NEVER to any canonical trading-history path.
Fills remain raw; commission imputation lives in the strategy ledger.

OBSERVE-ONLY. This actor never submits, modifies, or cancels an order. It only
listens to events already published by the ExecutionEngine and appends them to
disk. Wiring it into `scripts/run_live_nautilus.py` has zero effect on order
routing or fills.

Event subscription API choice
------------------------------
`Actor.subscribe_order_fills(instrument_id)` exists but only forwards
`OrderFilled` (via `on_order_filled`) and explicitly SKIPS events whose
`strategy_id` matches the actor's own id (see `_handle_order_filled` in
`nautilus_trader/common/actor.pyx`) -- a guard meant for a Strategy observing
its own fills a second time, but this recorder is a plain `Actor`
(`self.id` never equals a real `StrategyId`), so that guard is a no-op here.
More importantly there is no `subscribe_order_submits`, so `OrderSubmitted`
(needed for latency-to-fill) would need a second, different mechanism anyway.

Verified directly against the installed `nautilus_trader` source
(`nautilus_trader/execution/engine.pyx`): the `ExecutionEngine` publishes
EVERY order event (OrderSubmitted, OrderAccepted, OrderFilled, ...) for a
given strategy on ONE topic, `events.order.{strategy_id}`
(`_get_order_events_topic`, used at `engine.pyx:983-984` for
`OrderInitialized`/generic events, `:1334-1335` for order state-machine
events including `OrderSubmitted`, and `:1407-1408` alongside the dedicated
fill/cancel topics for `OrderFilled`). `MessageBus.subscribe` supports glob
wildcards (`*`/`?`), so subscribing once to `events.order.*` on `on_start`
receives every order event for every strategy running in the node --
`OrderSubmitted` AND `OrderFilled` -- via a single, uniform handler, with no
per-strategy-id wiring required and no dependency on the actor/strategy id
relationship. This is why this module subscribes directly on `self.msgbus`
with a custom handler instead of using `subscribe_order_fills()` /
overriding `on_event()`.

Schema (one JSON object per line, one line per OrderFilled):
  client_order_id   str
  venue_order_id    str | null
  ts_submit_ms      int | null   ms (embedded exchange ts, ts_event // 1_000_000 --
                                   same convention as LiveTradeRecorder), OrderSubmitted
                                   time for this client_order_id (if seen)
  ts_event_ms       int          ms, OrderFilled.ts_event (fill time), same ts_event//1_000_000
                                   convention -- NOTE: Nautilus event.ts_event is
                                   nanoseconds; this module converts to ms at write time.
  latency_to_fill_ms int | null  ts_event_ms - ts_submit_ms (null if submit was never observed)
  order_side        str          "BUY" | "SELL"
  order_type        str
  last_qty          float
  last_px           float
  avg_px            float | null  best-effort; OrderFilled carries no avg_px
                                   attribute in the installed nautilus_trader
                                   version -- always null today, kept in the
                                   schema for forward compatibility.
  commission        float | null
  commission_currency str | null
  liquidity_side    str | null
  tags              list[str] | null  best-effort, looked up by client_order_id from
                                   the OrderInitialized event (H4 leg tagging --
                                   RTB-LEG:entry/stop_loss/take_profit_1/
                                   take_profit_2/exit:{reason}/flatten_overfill,
                                   see yaml_signal_strategy.py). Null for
                                   pre-H4 recordings or orders whose
                                   OrderInitialized was never observed (bounded
                                   dict eviction, or a live process attach after
                                   the order was already initialized).
  position_id       str | null   OrderFilled.position_id (str), null if the
                                   event carries no position_id. Groups every
                                   fill belonging to the same live position
                                   (1 entry + N exit legs) for leg-aware
                                   backtest pairing.

Flush pattern mirrors `backend_nautilus/live/live_recorder.py`:
  - write-then-clear under _flush_lock (periodic + on_stop never race)
  - JSONL append is a single-writer append -- no read-modify-write needed
  - on_stop() hands the write to the flush thread and does not wait for a slow
    disk (Nautilus stops actors before strategies); the shutdown owner calls
    flush() once the close is booked and before node.dispose()
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timezone
from typing import Optional

from nautilus_trader.common.actor import Actor
from nautilus_trader.model.events import OrderFilled, OrderInitialized, OrderSubmitted

logger = logging.getLogger(__name__)

# How long on_stop() lets the flush thread finish before it returns.
STOP_WAIT_S = 0.05


class LiveFillRecorder(Actor):
    """Records live OrderFilled events (own strategy's fills) to JSONL.

    Lifecycle:
      on_start()       -- subscribe events.order.* on the msgbus; create dir
      _on_order_event() -- buffer OrderFilled rows non-blocking; track
                            OrderSubmitted timestamps for latency computation
      on_stop()        -- final synchronous flush; executor shutdown

    Usage (run_live_nautilus.py):
        fill_recorder = LiveFillRecorder(capture_root="data/live_capture")
        node.trader.add_actor(fill_recorder)
        # In shutdown finally block (before node.dispose()):
        fill_recorder.flush()
    """

    # Max pending-submit entries before oldest half is evicted (orders that
    # never fill would otherwise leak this dict forever).
    _SUBMIT_MAX = 50_000
    # Max pending-tags entries before oldest half is evicted (same rationale
    # as _SUBMIT_MAX -- an order that is initialized but never fills would
    # otherwise leak this dict forever in a 24/7 live process).
    _TAGS_MAX = 50_000
    # Max seen-fill dedup entries before oldest half is evicted.
    _DEDUP_MAX = 100_000
    # Max in-memory buffered rows awaiting flush. On persistent flush
    # failure (disk full, permissions, etc) in a 24/7 live process, an
    # unbounded buffer would leak heap forever (this repo has heap-leak
    # history -- see backend heap leak fix). Drop-oldest with a
    # rate-limited warning instead of growing unbounded.
    _BUFFER_MAX = 50_000

    def __init__(
        self,
        capture_root: str,
        session_id: Optional[str] = None,
        buffer_size: int = 500,
        periodic_flush_s: int = 60,
    ) -> None:
        Actor.__init__(self)
        self._capture_root = capture_root
        self._session_id = session_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self._buffer_size = buffer_size
        self._periodic_flush_s = periodic_flush_s

        # In-memory row buffer (appended in _on_order_event, drained in
        # flush). Bounded deque(maxlen=_BUFFER_MAX) -- drop-oldest on
        # persistent flush failure instead of unbounded heap growth.
        self._buffer: deque[dict] = deque(maxlen=self._BUFFER_MAX)
        # Shared lock: periodic flush and on_stop flush must never race on
        # the same JSONL file.
        self._flush_lock = threading.Lock()
        # Guards only the buffer; the loop thread takes it, so no I/O under it.
        self._buffer_lock = threading.Lock()

        # client_order_id -> OrderSubmitted.ts_event (ms), for latency-to-fill.
        self._submit_ts: dict[str, int] = {}
        self._submit_order: deque[str] = deque()

        # client_order_id -> OrderInitialized.tags (list[str] | None), for
        # H4 leg tagging (RTB-LEG:...). Same bounded FIFO eviction pattern
        # as _submit_ts/_submit_order.
        self._order_tags: dict[str, Optional[list]] = {}
        self._order_tags_order: deque[str] = deque()

        # Dedup by venue trade identity, falling back to the legacy key.
        self._seen_fills: set[tuple] = set()
        self._seen_fills_deque: deque[tuple] = deque()

        # Wall-clock reference for periodic flush scheduling (I/O timing
        # only -- never enters the recorded data, same as LiveTradeRecorder).
        self._last_flush_wall: float = time.monotonic()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lfr-flush")
        self._flush_pending = threading.Event()
        self._total_fills: int = 0
        # Set True in on_stop() -- guards against submitting to a shut-down
        # executor when a late event arrives after stop (RuntimeError belt;
        # the outer try/except in _on_order_event is the suspenders).
        self._stopped: bool = False
        # Rate-limit the "dropping order event" error log so a storm of
        # malformed events can't flood the log file.
        self._last_error_log_wall: float = 0.0
        # Rate-limit the "buffer at cap, dropping oldest rows" warning.
        self._last_buffer_drop_warn_wall: float = 0.0
        self._last_requeue_drop_warn_wall: float = 0.0

        logger.info(
            "LiveFillRecorder session=%s capture_dir=%s",
            self._session_id,
            self._capture_dir,
        )

    # -- Properties ---------------------------------------------------------

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def _capture_dir(self) -> str:
        """{capture_root}/{session_id}/fills/"""
        return os.path.join(self._capture_root, self._session_id, "fills")

    @property
    def _fills_path(self) -> str:
        return os.path.join(self._capture_dir, "fills.jsonl")

    # -- Nautilus Actor lifecycle --------------------------------------------

    def on_start(self) -> None:
        """Subscribe to every order event on the bus (observe-only)."""
        os.makedirs(self._capture_dir, exist_ok=True)
        # Wildcard covers events.order.{strategy_id} for every strategy_id
        # running in this node -- OrderSubmitted, OrderAccepted, OrderFilled,
        # etc all funnel through this single topic family (see module
        # docstring for the exact engine.pyx line references).
        self.msgbus.subscribe(topic="events.order.*", handler=self._on_order_event)
        logger.info(
            "LiveFillRecorder started -- session=%s recording to %s",
            self._session_id,
            self._capture_dir,
        )

    def on_stop(self) -> None:
        """Hand the last write to the flush thread; never wait for a slow disk.

        The strategy stops after this actor and still has to close. A healthy
        disk has written when this returns; the flush thread finishes otherwise,
        and the shutdown owner calls flush() after the close is booked.
        """
        self._stopped = True
        try:
            done = self._executor.submit(self._flush_locked)
            self._executor.shutdown(wait=False)
            done.result(timeout=STOP_WAIT_S)
        except FutureTimeout:
            logger.warning("LiveFillRecorder: disk is slow, last write still pending")
        except RuntimeError:
            pass  # already stopped
        logger.info(
            "LiveFillRecorder stopped -- session=%s total_fills=%d",
            self._session_id,
            self._total_fills,
        )

    # -- Public API -----------------------------------------------------------

    def flush(self) -> None:
        """Synchronous flush of the in-memory buffer to JSONL.

        Safe to call from any thread. Mirrors LiveTradeRecorder.flush().
        """
        self._flush_locked()

    # -- Internal ---------------------------------------------------------------

    def _on_order_event(self, event) -> None:
        """Dispatch a raw msgbus order event to the right handler.

        Called directly as the msgbus handler (NOT via Actor.on_event), so
        this runs regardless of the actor's on_event override state.

        CRITICAL: `MessageBus.publish_c` invokes subscriber handlers with NO
        try/except of its own -- an uncaught exception here would propagate
        into the ExecutionEngine's event dispatch loop and can abort delivery
        to OTHER subscribers of the same topic (including the strategy's own
        OrderFilled handler). This recorder is a pure observe-only side-car:
        it must NEVER affect the live order path, so every exception is
        caught, logged, and swallowed here -- never re-raised.
        """
        try:
            if isinstance(event, OrderInitialized):
                self._on_order_initialized(event)
            elif isinstance(event, OrderSubmitted):
                self._on_order_submitted(event)
            elif isinstance(event, OrderFilled):
                self._on_order_filled(event)
            # All other order event types (Accepted/Canceled/Rejected/...) are
            # out of scope for the fill-fidelity comparison and intentionally
            # ignored -- OBSERVE-ONLY, never re-published or acted upon.
        except Exception:
            # Rate-limit to avoid flooding logs under a sustained error storm.
            now = time.monotonic()
            if (now - self._last_error_log_wall) >= 5.0:
                self._last_error_log_wall = now
                logger.exception(
                    "LiveFillRecorder: dropping order event after error "
                    "(observe-only, never affects the live order path)"
                )

    def _on_order_submitted(self, event: OrderSubmitted) -> None:
        client_order_id = str(event.client_order_id)
        # Nautilus event.ts_event is nanoseconds -- convert to embedded-exchange
        # ms, same convention as LiveTradeRecorder (tick.ts_event // 1_000_000).
        ts_event_ms = int(event.ts_event) // 1_000_000

        if client_order_id not in self._submit_ts:
            self._submit_order.append(client_order_id)
        self._submit_ts[client_order_id] = ts_event_ms

        if len(self._submit_ts) > self._SUBMIT_MAX:
            evict_count = self._SUBMIT_MAX // 2
            for _ in range(evict_count):
                if self._submit_order:
                    old = self._submit_order.popleft()
                    self._submit_ts.pop(old, None)

    def _on_order_initialized(self, event: OrderInitialized) -> None:
        """Record leg tags (RTB-LEG:...) for this client_order_id (H4).

        OBSERVE-ONLY: tags are pure metadata already attached at order
        construction by the strategy (see yaml_signal_strategy.py) -- this
        recorder never mutates them, only mirrors them for later lookup by
        `_buffer_fill`.
        """
        client_order_id = str(event.client_order_id)
        tags = getattr(event, "tags", None)

        if client_order_id not in self._order_tags:
            self._order_tags_order.append(client_order_id)
        self._order_tags[client_order_id] = list(tags) if tags else None

        if len(self._order_tags) > self._TAGS_MAX:
            evict_count = self._TAGS_MAX // 2
            for _ in range(evict_count):
                if self._order_tags_order:
                    old = self._order_tags_order.popleft()
                    self._order_tags.pop(old, None)

    def _on_order_filled(self, event: OrderFilled) -> None:
        self._buffer_fill(event)

    def _buffer_fill(self, event: OrderFilled) -> None:
        client_order_id = str(event.client_order_id)
        venue_order_id = str(event.venue_order_id) if event.venue_order_id is not None else ""
        ts_event_ns = int(event.ts_event)
        ts_event_ms = ts_event_ns // 1_000_000
        trade_id = getattr(event, "trade_id", None)
        dedup_key = ((client_order_id, str(trade_id)) if trade_id is not None and str(trade_id)
                     else (client_order_id, venue_order_id, ts_event_ns))
        if dedup_key in self._seen_fills:
            return
        self._seen_fills.add(dedup_key)
        self._seen_fills_deque.append(dedup_key)
        if len(self._seen_fills) > self._DEDUP_MAX:
            evict_count = self._DEDUP_MAX // 2
            for _ in range(evict_count):
                if self._seen_fills_deque:
                    old = self._seen_fills_deque.popleft()
                    self._seen_fills.discard(old)

        # O(1) removal: pop from the dict only. `_submit_order` keeps the
        # (possibly stale) FIFO insertion order purely for eviction -- the
        # eviction loop below already tolerates stale entries via
        # `_submit_ts.pop(old, None)`, so an eager `deque.remove()` here
        # (O(n) per fill -- a 24/7 live process hot path) is unnecessary.
        ts_submit_ms = self._submit_ts.pop(client_order_id, None)
        latency_ms = (ts_event_ms - ts_submit_ms) if ts_submit_ms is not None else None

        commission = getattr(event, "commission", None)
        commission_value = float(commission.as_double()) if commission is not None else None
        commission_currency = str(commission.currency) if commission is not None else None
        liquidity_side = getattr(event, "liquidity_side", None)

        # H4: best-effort leg tags looked up by client_order_id, recorded by
        # _on_order_initialized. Kept in the dict (NOT popped) since a single
        # order can receive multiple partial fills, each needing the same
        # tag lookup.
        tags = self._order_tags.get(client_order_id)
        position_id = getattr(event, "position_id", None)

        row = {
            "client_order_id": client_order_id,
            "venue_order_id": venue_order_id or None,
            "ts_submit_ms": ts_submit_ms,
            "ts_event_ms": ts_event_ms,
            "latency_to_fill_ms": latency_ms,
            "order_side": event.order_side.name,
            "order_type": getattr(getattr(event, "order_type", None), "name", None),
            "last_qty": float(event.last_qty),
            "last_px": float(event.last_px),
            # OrderFilled carries no avg_px attribute in the installed
            # nautilus_trader version -- always None; kept for schema
            # forward-compatibility (see module docstring).
            "avg_px": None,
            "commission": commission_value,
            "commission_currency": commission_currency,
            "liquidity_side": getattr(liquidity_side, "name", None),
            "tags": tags,
            "position_id": str(position_id) if position_id is not None else None,
        }
        with self._buffer_lock:
            buffer_was_full = len(self._buffer) >= self._buffer.maxlen
            self._buffer.append(row)  # deque(maxlen=...) silently drops oldest if full
        if buffer_was_full:
            now_wall = time.monotonic()
            if (now_wall - self._last_buffer_drop_warn_wall) >= 5.0:
                self._last_buffer_drop_warn_wall = now_wall
                logger.warning(
                    "LiveFillRecorder: in-memory buffer at cap (%d rows) -- "
                    "dropping oldest unflushed fill rows (persistent flush "
                    "failure?). Fill-fidelity evidence is being lost.",
                    self._buffer.maxlen,
                )
        self._total_fills += 1

        now = time.monotonic()
        should_flush = False
        if (now - self._last_flush_wall) >= self._periodic_flush_s:
            self._last_flush_wall = now
            should_flush = True
        elif len(self._buffer) >= self._buffer_size:
            should_flush = True

        # Guard: after on_stop() has shut the executor down, a late event
        # must be dropped cleanly (not raise RuntimeError on submit()). The
        # row is still buffered above and will be written by the final
        # synchronous flush() in on_stop(), or dropped if it arrives after.
        if should_flush and not self._stopped and not self._flush_pending.is_set():
            self._flush_pending.set()
            self._executor.submit(self._flush_locked)

    def _flush_locked(self) -> None:
        """Take the buffered rows and append them; on failure put them back."""
        self._flush_pending.clear()
        with self._flush_lock:  # one writer at a time keeps the row order
            with self._buffer_lock:
                rows = list(self._buffer)
                self._buffer.clear()
            if not rows:
                return
            size = None
            try:
                size = os.path.getsize(self._fills_path) if os.path.exists(self._fills_path) else 0
                self._write_jsonl(rows)
            except Exception as exc:
                self._truncate(size)  # a retry must not repeat the rows written
                with self._buffer_lock:
                    # Back at the front; at the cap the oldest rows drop.
                    pending = rows + list(self._buffer)
                    self._buffer.clear()
                    self._buffer.extend(pending)
                evicted = len(pending) - (self._buffer.maxlen or len(pending))
                now = time.monotonic()
                if evicted > 0 and now - self._last_requeue_drop_warn_wall >= 5.0:
                    self._last_requeue_drop_warn_wall = now
                    logger.warning(
                        "LiveFillRecorder: buffer at cap while requeuing a failed "
                        "write -- %d oldest fill rows dropped.", evicted,
                    )
                logger.error(
                    "LiveFillRecorder flush error (%d rows pending): %s",
                    len(pending),
                    exc,
                )

    def _truncate(self, size: Optional[int]) -> None:
        """Cut a partially written batch back to the last good position."""
        try:
            if size is not None and os.path.exists(self._fills_path):
                os.truncate(self._fills_path, size)
        except OSError as exc:
            logger.error("LiveFillRecorder could not truncate %s: %s", self._fills_path, exc)

    def _write_jsonl(self, rows: list[dict]) -> None:
        os.makedirs(self._capture_dir, exist_ok=True)
        with open(self._fills_path, "a", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, sort_keys=True))
                fh.write("\n")
