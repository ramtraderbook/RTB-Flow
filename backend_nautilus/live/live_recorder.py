"""LiveTradeRecorder — Side-car Nautilus Actor that records live TradeTick objects to parquet.

Writes to: {capture_root}/{session_id}/btcusdt/aggTrades/YYYY-MM-DD.parquet
NEVER to:  data/btcusdt/aggTrades/ (canonical 69-day downloaded history — INVIOLABLE).

Schema matches DataLoader.load_agg_trades() exactly (column names are load-bearing):
  timestamp      int64    tick.ts_event // 1_000_000  (embedded exchange ts, ms)
  price          float64  float(tick.price)
  quantity       float64  float(tick.size)
  is_buyer_maker bool     tick.aggressor_side == AggressorSide.SELLER

Wrong column names produce silent replay failures. This schema is authoritative.

Flush pattern mirrors backend/recorder/depth_hf_recorder.py:
  - write-then-clear under _flush_lock (periodic + on_stop never race)
  - parquet write offloaded to single-worker ThreadPoolExecutor (off engine thread)
  - on_stop() calls flush() synchronously to drain the buffer before node.dispose()

Reconnect dedup: bounded (set + FIFO deque) — drops only exact trade_id repeats.
Intentionally preserves ticks with identical (ts, price, qty, side) but different
trade_ids: legitimate same-value trades occur in live streams.

ADR-006: subscribe TradeTick inside TradingNode → same tick objects indicators consume
ADR-007: non-blocking periodic flush + on_stop flush via ThreadPoolExecutor
ADR-008: capture path isolated from canonical aggTrades directory
"""
from __future__ import annotations

import logging
import os
import threading
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Optional

import pandas as pd
from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

logger = logging.getLogger(__name__)

# Canonical BTCUSDT perpetual instrument ID
_INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

# Project root — anchored to this module's location so the canonical
# aggTrades path guard is independent of the process working directory.
_PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)

# DataLoader-compatible column names — MUST NOT change without updating DataLoader
_COLUMNS = ["timestamp", "price", "quantity", "is_buyer_maker"]
_DTYPES: dict[str, str] = {
    "timestamp": "int64",
    "price": "float64",
    "quantity": "float64",
    "is_buyer_maker": "bool",
}


class LiveTradeRecorder(Actor):
    """Records live TradeTick objects to day-bucketed parquet for replay-parity verification.

    Lifecycle:
      on_start()      — subscribe TradeTick; create capture directory; log session path
      on_trade_tick() — buffer tick non-blocking; trigger periodic / buffer-full flush
      on_stop()       — final synchronous flush; executor shutdown

    Usage (run_live_nautilus.py):
        recorder = LiveTradeRecorder(capture_root="data/live_capture")
        node.trader.add_actor(recorder)
        # In shutdown finally block (before node.dispose()):
        recorder.flush()
    """

    # Max seen-trade_id entries before oldest half is evicted
    _DEDUP_MAX = 100_000

    def __init__(
        self,
        capture_root: str,
        symbol: str = "btcusdt",
        session_id: Optional[str] = None,
        buffer_size: int = 5000,
        periodic_flush_s: int = 60,
    ) -> None:
        Actor.__init__(self)
        self._capture_root = capture_root
        self._symbol = symbol.lower()
        # Auto-generate session_id from UTC start time if not provided
        self._session_id = session_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self._buffer_size = buffer_size
        self._periodic_flush_s = periodic_flush_s

        # In-memory tick buffer (appended in on_trade_tick, drained in flush)
        self._buffer: list[dict] = []
        # Shared lock: periodic flush and on_stop flush must never race on the same parquet file
        self._flush_lock = threading.Lock()
        # Bounded reconnect-dedup structures: O(1) lookup + FIFO eviction
        self._seen_ids_set: set[str] = set()
        self._seen_ids_deque: deque[str] = deque()
        # Wall-clock reference for periodic flush scheduling (I/O timing only — not sim-time)
        self._last_flush_wall: float = time.monotonic()
        # Single-worker executor offloads parquet writes off the engine bus thread
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ltr-flush")
        self._total_ticks: int = 0
        # FIX 1: guard against unbounded executor queue — only one flush in flight at a time
        self._flush_pending = threading.Event()

        # FIX 5: runtime guard — capture_dir must never resolve to canonical aggTrades path
        # Anchored to _PROJECT_ROOT, not process cwd, so the guard is correct
        # regardless of which directory the caller runs from.
        #
        # P2 hardening: use realpath (resolve symlinks/junctions), normcase
        # (case-insensitive on Windows), and commonpath for robust descendant
        # detection. Prevents bypass via case differences or symlink-ish paths
        # while preserving cross-platform behavior.
        _abs_capture = os.path.normcase(os.path.realpath(self._capture_dir))
        _canonical = os.path.normcase(os.path.realpath(
            os.path.join(_PROJECT_ROOT, "data", self._symbol, "aggTrades")
        ))
        if _abs_capture == _canonical:
            raise ValueError(
                f"capture_dir {_abs_capture!r} resolves to the canonical "
                f"aggTrades directory {_canonical!r}. "
                "This would clobber real trading history. Set a distinct capture_root / session_id."
            )
        # Detect descendant paths via commonpath (handles edge cases that
        # string-based startswith would miss: case differences, symlinks).
        # Only catch ValueError from commonpath itself (different drives).
        try:
            _common = os.path.commonpath([_abs_capture, _canonical])
        except ValueError:
            # Paths on different drives (Windows) — cannot conflict
            _common = None
        if _common is not None and _common == _canonical:
            raise ValueError(
                f"capture_dir {_abs_capture!r} is inside the canonical "
                f"aggTrades directory {_canonical!r}. "
                "This would clobber real trading history. Set a distinct capture_root / session_id."
            )

        logger.info(
            "LiveTradeRecorder session=%s capture_dir=%s",
            self._session_id,
            self._capture_dir,
        )

    # ── Properties ────────────────────────────────────────────────────────────

    @property
    def session_id(self) -> str:
        """Session identifier used as the capture directory component."""
        return self._session_id

    @property
    def _capture_dir(self) -> str:
        """Full path to the daily parquet directory for this session.

        Structure: {capture_root}/{session_id}/{symbol}/aggTrades/
        DataLoader reads from: DataLoader(data_dir="{capture_root}/{session_id}")
        """
        return os.path.join(
            self._capture_root, self._session_id, self._symbol, "aggTrades"
        )

    # ── Nautilus Actor lifecycle ──────────────────────────────────────────────

    def on_start(self) -> None:
        """Subscribe to TradeTick and prepare capture directory."""
        os.makedirs(self._capture_dir, exist_ok=True)
        self.subscribe_trade_ticks(_INSTRUMENT_ID)
        logger.info(
            "LiveTradeRecorder started — session=%s recording to %s",
            self._session_id,
            self._capture_dir,
        )

    def on_trade_tick(self, tick: TradeTick) -> None:
        """Receive a live TradeTick and buffer it (non-blocking)."""
        self._buffer_tick(tick)

    def on_stop(self) -> None:
        """Final flush of the in-memory buffer. Called by TradingNode on shutdown."""
        self.flush()
        self._executor.shutdown(wait=True)
        logger.info(
            "LiveTradeRecorder stopped — session=%s total_ticks=%d",
            self._session_id,
            self._total_ticks,
        )

    # ── Public API ────────────────────────────────────────────────────────────

    def flush(self) -> None:
        """Synchronous flush of the in-memory buffer to parquet.

        Safe to call from any thread. Blocks until the current flush completes.
        Called by on_stop() and also by run_live_nautilus.py in the shutdown
        finally block (before node.dispose()) to drain any remaining buffer
        even on SIGINT paths.
        """
        self._flush_locked()

    # ── Internal ─────────────────────────────────────────────────────────────

    def _buffer_tick(self, tick: TradeTick) -> None:
        """Buffer one tick and schedule a flush if needed.

        Fidelity note: tick.ts_event is the embedded exchange timestamp persisted
        as the parquet 'timestamp' column. Wall-clock (time.monotonic) is used
        ONLY for I/O scheduling (when to flush) and never enters the data path.
        This preserves the fidelity invariant: same embedded ts → same replay result.
        """
        trade_id = str(tick.trade_id)

        # Reconnect dedup: drop exact trade_id repeats (NOT value-column dedup —
        # ticks with identical price/qty/side but different trade_ids are distinct)
        if trade_id in self._seen_ids_set:
            return

        self._seen_ids_set.add(trade_id)
        self._seen_ids_deque.append(trade_id)

        # Evict oldest half when the bounded set overflows
        if len(self._seen_ids_set) > self._DEDUP_MAX:
            evict_count = self._DEDUP_MAX // 2
            for _ in range(evict_count):
                if self._seen_ids_deque:
                    old = self._seen_ids_deque.popleft()
                    self._seen_ids_set.discard(old)

        # Buffer the row in the exact DataLoader schema
        self._buffer.append({
            "timestamp": tick.ts_event // 1_000_000,           # embedded exchange ts (ms)
            "price": float(tick.price),
            "quantity": float(tick.size),
            "is_buyer_maker": tick.aggressor_side == AggressorSide.SELLER,
        })
        self._total_ticks += 1

        # Periodic flush: check wall-clock (I/O scheduling only, not sim-time)
        now = time.monotonic()
        if (now - self._last_flush_wall) >= self._periodic_flush_s:
            self._last_flush_wall = now
            # FIX 1: only submit if no flush is already pending/in-flight
            if not self._flush_pending.is_set():
                self._flush_pending.set()
                self._executor.submit(self._flush_locked)
        elif len(self._buffer) >= self._buffer_size:
            # Buffer-full flush: offload to executor to stay off the engine bus thread
            # FIX 1: only submit if no flush is already pending/in-flight
            if not self._flush_pending.is_set():
                self._flush_pending.set()
                self._executor.submit(self._flush_locked)

    def _flush_locked(self) -> None:
        """Write-then-clear under flush lock.

        Pattern from depth_hf_recorder.py:
          1. Snapshot the buffer (copy, do not clear yet).
          2. Attempt parquet write.
          3. On SUCCESS: discard only the rows that were written, preserving any
             rows that arrived during the write.
          4. On FAILURE: leave buffer intact for the next flush attempt.

        Protected by _flush_lock: periodic executor flush and on_stop flush
        never run concurrently on the same parquet file.

        FIX 1: _flush_pending is cleared at the very start so new ticks can
        trigger a new submit as soon as this flush begins executing.
        """
        # FIX 1: clear the pending flag BEFORE acquiring the write lock so new
        # buffer-full ticks can schedule the next flush while this one runs.
        self._flush_pending.clear()
        with self._flush_lock:
            if not self._buffer:
                return
            rows = self._buffer.copy()
            written = len(rows)
            try:
                self._write_parquet(rows)
            except Exception as exc:
                logger.error(
                    "LiveTradeRecorder flush error (%d rows pending): %s",
                    len(self._buffer),
                    exc,
                )
                return
            # Discard exactly the rows we wrote; preserve rows added during the write
            del self._buffer[:written]

    def _write_parquet(self, rows: list[dict]) -> None:
        """Write rows to day-bucketed parquet files keyed by UTC date of embedded ts.

        Appends to existing files (read-merge-write). Sorts by timestamp ascending.
        SAFETY: all writes go to _capture_dir which is under {capture_root}/{session_id}.
        This path can never equal data/btcusdt/aggTrades/ (different hierarchy).
        """
        # Ensure capture directory exists (on_start may not have run in tests)
        os.makedirs(self._capture_dir, exist_ok=True)

        # Group rows by UTC date of embedded ts
        by_date: dict[str, list[dict]] = defaultdict(list)
        for row in rows:
            date_str = datetime.fromtimestamp(
                row["timestamp"] / 1000, tz=timezone.utc
            ).strftime("%Y-%m-%d")
            by_date[date_str].append(row)

        for date_str, date_rows in by_date.items():
            path = os.path.join(self._capture_dir, f"{date_str}.parquet")
            new_df = pd.DataFrame(date_rows, columns=_COLUMNS).astype(_DTYPES)

            if os.path.exists(path):
                try:
                    existing = pd.read_parquet(path)
                    combined = pd.concat([existing, new_df], ignore_index=True)
                    combined.sort_values("timestamp", kind="mergesort", inplace=True)
                    combined.reset_index(drop=True, inplace=True)
                except Exception as exc:
                    # FIX 4: do NOT silently overwrite — that would discard all
                    # previously-flushed ticks.  Write the new batch to a recovery
                    # file so the original intact parquet is preserved.
                    recovery_path = os.path.join(
                        self._capture_dir,
                        f"{date_str}.parquet.recovery.{int(time.time() * 1000)}",
                    )
                    logger.error(
                        "LiveTradeRecorder: error reading %s: %s — "
                        "writing new batch to %s to preserve prior data",
                        path,
                        exc,
                        recovery_path,
                    )
                    new_df.sort_values("timestamp", kind="mergesort").reset_index(drop=True).to_parquet(
                        recovery_path, compression="snappy", index=False
                    )
                    continue  # CRITICAL: skip overwriting the intact original
            else:
                combined = new_df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)

            combined.to_parquet(path, compression="snappy", index=False)
            logger.debug(
                "LiveTradeRecorder: %d rows → %s/%s.parquet",
                len(combined),
                self._symbol,
                date_str,
            )
