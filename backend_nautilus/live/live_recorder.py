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
  - on_stop() hands the shard write to the flush thread and does not wait for a
    slow disk (T37); the shutdown owner calls flush() after the close is booked

G8 hardening — append-only shards (bounded per-flush cost):
  Periodic / buffer-full flushes (the hot path over a 24h+ live session) write a
  small APPEND-ONLY shard file (`{date}.partNNNNNNNN.parquet`) containing ONLY the
  new batch — O(new rows), never a read of the day's accumulated data. The single
  DataLoader-readable canonical file `{date}.parquet` is (re)built by merging all
  pending shards ONLY at "finalize" time — i.e. inside the public flush() (called
  by on_stop() and by the shutdown path in run_live_nautilus.py). This confines the
  O(day-size) read+sort+rewrite to a single occurrence per session instead of once
  per periodic flush, which is what let flush cost grow unbounded with session
  length. Content of the final merged file is byte-for-byte row-equivalent (same
  rows, same mergesort-stable timestamp order) to what the old whole-day rewrite
  produced on every flush — only the WHEN of the expensive merge changed.
  Trade-off: if the process crashes hard before a finalize ever runs, session data
  survives as valid individual shard parquet files (never corrupted, never lost)
  but is NOT yet visible to DataLoader (`{date}.parquet` won't exist or will be
  stale) until a finalize (flush()/on_stop()) merges them. Crash recovery: a NEW
  LiveTradeRecorder constructed against the SAME capture_dir sweeps and merges any
  pre-existing orphan shards at __init__ time (`_recover_orphan_shards`), so data
  from a prior crashed process is never permanently stranded even if the live
  session later rolls past that date's UTC midnight.

Reconnect dedup: bounded (set + FIFO deque) — drops exact trade_id repeats within
the eviction window. Intentionally preserves ticks with identical (ts, price,
qty, side) but different trade_ids: legitimate same-value trades occur in live
streams.

G12a (RONDA 2): the dedup window size (default 100_000) is overridable via the
env var RTB_RECORDER_DEDUP_MAX so an operator can widen it for long/high-volume
sessions. Fail-safe parse: missing/non-numeric/<=0 falls back to the 100_000
default. RESIDUAL (accepted, capture-data only): at BTCUSDT peak volume even a
widened window can be exhausted in minutes; a trade_id re-delivered after it
has scrolled outside the window is re-admitted as a duplicate ROW in the
capture file. This never drops a distinct trade_id and never touches order
execution — it is strictly a capture-file dedup best-effort (see F-B1 above
for why a stricter watermark was rejected).

G6 (RONDA 2) — shard sequence numbers survive a restart against the same
capture_dir. `_shard_seq` used to reset to 0 in every new process. If a prior
process crashed leaving orphan shards for a date, and orphan recovery could
not fold them (per-date exception path, or the FIX-4 corrupted-canonical
path — both intentionally "leave shards in place" so no data is discarded),
those shards remain on disk under their original `{date}.partNNNNNNNN.parquet`
names. A freshly restarted recorder used to start counting `_shard_seq` at 0
again, so its very first `_write_shards` call for that date would recompute
`{date}.part00000000.parquet` and `os.replace` it directly over the surviving
orphan shard — a silent, permanent loss of that orphan's rows (they exist
nowhere else; the canonical file never received them).
Fix: on the FIRST write for a given date in a process's lifetime, `_next_shard_seq`
scans the capture directory for any existing `{date}.part<NNNNNNNN>.parquet`
files (regardless of which process wrote them) and seeds the in-memory counter
to `max(existing seq) + 1` before handing out a sequence number. Invariant:
a restarted recorder can NEVER produce a shard filename that collides with
(and therefore can never `os.replace` over) a shard written by a prior
process. The orphan-recovery glob and the merge glob both match
`{date}.part*.parquet` unconditionally, so they keep picking up every shard
for a date regardless of which process's sequence produced it.

F-B1 (RONDA 2, post-Judgment-Day): a prior monotonic high-watermark hardening
(G13 — dropping any incoming trade_id <= the highest integer trade_id ever
seen this session) was REMOVED. It assumed Binance aggTrade IDs are strictly
increasing 64-bit integers with no reordering, but a real WS reconnect can
redeliver a genuinely NEW tick slightly out of order relative to the running
max — the watermark would then silently and PERMANENTLY drop a real, never-
before-seen trade, indistinguishable from a benign dedup hit. That failure
mode (losing real capture data) is strictly worse than the residual problem
the watermark tried to solve: an occasional duplicate ROW surviving after a
tick scrolls outside the bounded set/deque eviction window (LOW severity,
acceptable — a rare duplicate row in the replay-parity capture, not lost
data). Dedup is exact-trade_id-set only again; it never drops a distinct id.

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
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime, timezone
from typing import Optional

import pandas as pd
from nautilus_trader.common.actor import Actor
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

logger = logging.getLogger(__name__)

# How long on_stop() lets the flush thread finish before it returns.
STOP_WAIT_S = 0.05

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

# G12a: env override for the reconnect-dedup window size (see class docstring
# "Reconnect dedup"). Read once here rather than per-tick.
_DEDUP_MAX_ENV_VAR = "RTB_RECORDER_DEDUP_MAX"


def _resolve_dedup_max(default: int) -> int:
    """Resolve the dedup window size from RTB_RECORDER_DEDUP_MAX, fail-safe.

    Missing var, non-numeric value, or a value <= 0 all fall back to `default`
    (never raises — a malformed env var must never crash the recorder).
    """
    raw = os.environ.get(_DEDUP_MAX_ENV_VAR)
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        logger.warning(
            "LiveTradeRecorder: %s=%r is not a valid integer, falling back to default %d",
            _DEDUP_MAX_ENV_VAR, raw, default,
        )
        return default
    if value <= 0:
        logger.warning(
            "LiveTradeRecorder: %s=%d must be > 0, falling back to default %d",
            _DEDUP_MAX_ENV_VAR, value, default,
        )
        return default
    return value


class LiveTradeRecorder(Actor):
    """Records live TradeTick objects to day-bucketed parquet for replay-parity verification.

    Lifecycle:
      on_start()      — subscribe TradeTick; create capture directory; log session path
      on_trade_tick() — buffer tick non-blocking; trigger periodic / buffer-full flush
      on_stop()       — last shard write on the flush thread, without waiting

    Usage (run_live_nautilus.py):
        recorder = LiveTradeRecorder(capture_root="data/live_capture")
        node.trader.add_actor(recorder)
        # In shutdown finally block (before node.dispose()):
        recorder.flush()  # finalizing flush: merges pending shards → canonical file

    Periodic/buffer-full auto-flushes during the session write append-only
    shards only (bounded cost, see module docstring "G8 hardening"); only
    flush() merges shards into the DataLoader-readable file.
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
        # G8: append-only shard bookkeeping — per-date next shard sequence number
        # and the set of dates with shard(s) not yet merged into the canonical
        # DataLoader-readable {date}.parquet file.
        self._shard_seq: dict[str, int] = defaultdict(int)
        self._pending_shard_dates: set[str] = set()
        # G6: dates whose _shard_seq counter has already been seeded from disk
        # this process — seeding happens once, lazily, on first write per date
        # (see _next_shard_seq).
        self._shard_seq_seeded: set[str] = set()
        # G12a: resolved once at construction (env override, fail-safe fallback)
        self._dedup_max: int = _resolve_dedup_max(self._DEDUP_MAX)
        # Wall-clock reference for periodic flush scheduling (I/O timing only — not sim-time)
        self._last_flush_wall: float = time.monotonic()
        # Single-worker executor offloads parquet writes off the engine bus thread
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ltr-flush")
        self._total_ticks: int = 0
        self._stopped = False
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

        # G8 crash-recovery: fold any orphan shards left by a prior process
        # that used this exact capture_dir (e.g. crashed before finalize ever
        # ran) into their canonical {date}.parquet file(s). Runs exactly once,
        # here, before this instance has written anything of its own — so
        # every shard found is unambiguously an orphan, never a date this
        # instance is actively writing.
        self._recover_orphan_shards()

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
        """Hand the last shard write to the flush thread; never wait for a slow disk.

        The strategy stops after this actor and still has to close: the merge
        into the canonical file is the shutdown owner's flush().
        """
        self._stopped = True
        try:
            done = self._executor.submit(self._flush_locked)
            self._executor.shutdown(wait=False)
            done.result(timeout=STOP_WAIT_S)
        except FutureTimeout:
            logger.warning("LiveTradeRecorder: disk is slow, last write still pending")
        except RuntimeError:
            pass  # already stopped
        logger.info(
            "LiveTradeRecorder stopped — session=%s total_ticks=%d",
            self._session_id,
            self._total_ticks,
        )

    # ── Public API ────────────────────────────────────────────────────────────

    def flush(self) -> None:
        """Synchronous FINALIZING flush of the in-memory buffer to parquet.

        Safe to call from any thread. Blocks until the current flush completes.
        Called by run_live_nautilus.py in the shutdown finally block (after the
        close is booked, before node.dispose()).

        Unlike the periodic/buffer-full auto-flush (shard-only, O(new rows)),
        this finalizing flush also MERGES all pending append-only shards for
        every touched date into the single canonical `{date}.parquet` file
        DataLoader reads (see module docstring, "G8 hardening"). Idempotent:
        calling it again with no new data/pending shards is a cheap no-op.
        """
        self._flush_locked(finalize=True)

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

        # Evict oldest half when the bounded set overflows (G12a: window size
        # is env-overridable, resolved once at construction into _dedup_max)
        if len(self._seen_ids_set) > self._dedup_max:
            evict_count = self._dedup_max // 2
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
            if not self._stopped and not self._flush_pending.is_set():
                self._flush_pending.set()
                self._executor.submit(self._flush_locked)
        elif len(self._buffer) >= self._buffer_size:
            # Buffer-full flush: offload to executor to stay off the engine bus thread
            # FIX 1: only submit if no flush is already pending/in-flight
            if not self._stopped and not self._flush_pending.is_set():
                self._flush_pending.set()
                self._executor.submit(self._flush_locked)

    def _recover_orphan_shards(self) -> None:
        """Fold pre-existing orphan shard files into their canonical files.

        G8 crash-recovery: if a prior process using this exact _capture_dir
        crashed (or was killed) before a finalizing flush ever ran, its
        append-only shards (`{date}.partNNNNNNNN.parquet`) survive intact on
        disk but are invisible to DataLoader, which only reads the exact
        `{date}.parquet` name. Without this sweep, that captured data would
        stay stranded forever once the live session rolls to a new UTC date
        (nothing would ever trigger a merge for the old date again).

        Called ONCE, at construction, before this instance has written any
        shard of its own — every date found here is unambiguously an orphan
        from an earlier process, never a date the current instance is
        actively writing (idempotency/safety by construction: no shard can
        exist yet that this instance itself produced).

        No-op if _capture_dir does not exist yet (first-ever session for this
        capture_root/session_id). Reuses `_merge_day_shards`, so it inherits
        the exact same mergesort-stable ordering, atomic tmp+os.replace
        publish, and FIX-4 recovery-file behavior on a corrupted canonical
        file.
        """
        if not os.path.isdir(self._capture_dir):
            return

        orphan_dates: set[str] = set()
        for fname in os.listdir(self._capture_dir):
            # F-A3: `fname.endswith(".parquet")` also naturally excludes any
            # `{date}.partNNNN.parquet.merged` marker left by a prior merge's
            # commit-point rename (see `_merge_day_shards`) — those shards
            # were already durably folded into their canonical file and must
            # NEVER be picked up here again, or their rows would be
            # duplicated in the canonical file.
            if ".part" not in fname or not fname.endswith(".parquet"):
                continue
            date_str = fname.split(".part", 1)[0]
            orphan_dates.add(date_str)

        for date_str in sorted(orphan_dates):
            self._pending_shard_dates.add(date_str)
            try:
                self._merge_day_shards(date_str)
            except Exception as exc:
                logger.error(
                    "LiveTradeRecorder: orphan shard recovery failed for %s "
                    "(shards left in place, retried on next finalize): %s",
                    date_str,
                    exc,
                )

    def _flush_locked(self, finalize: bool = False) -> None:
        """Write-then-clear under flush lock, optionally finalizing (merging).

        Pattern from depth_hf_recorder.py:
          1. Snapshot the buffer (copy, do not clear yet).
          2. Attempt an append-only shard write (O(new rows) — never reads the
             day's accumulated data).
          3. On SUCCESS: discard only the rows that were written, preserving any
             rows that arrived during the write.
          4. On FAILURE: leave buffer intact for the next flush attempt.

        Protected by _flush_lock: periodic executor flush and on_stop/finalize
        flush never run concurrently on the same shard/parquet files.

        FIX 1: _flush_pending is cleared at the very start so new ticks can
        trigger a new submit as soon as this flush begins executing.

        Args:
            finalize: when True (public flush(), on_stop()), also merges every
                pending shard (this call's + any left over from prior periodic
                flushes) into the single canonical `{date}.parquet` file. When
                False (periodic/buffer-full auto-flush), only the cheap shard
                write happens — this is what keeps per-flush cost bounded over
                a long-running session (G8).
        """
        # FIX 1: clear the pending flag BEFORE acquiring the write lock so new
        # buffer-full ticks can schedule the next flush while this one runs.
        self._flush_pending.clear()
        with self._flush_lock:
            touched_dates: set[str] = set()
            if self._buffer:
                rows = self._buffer.copy()
                written = len(rows)
                try:
                    touched_dates = self._write_shards(rows)
                except Exception as exc:
                    logger.error(
                        "LiveTradeRecorder flush error (%d rows pending): %s",
                        len(self._buffer),
                        exc,
                    )
                    return
                # Discard exactly the rows we wrote; preserve rows added during the write
                del self._buffer[:written]

            if not finalize:
                return

            merge_dates = self._pending_shard_dates | touched_dates
            for date_str in sorted(merge_dates):
                try:
                    self._merge_day_shards(date_str)
                except Exception as exc:
                    logger.error(
                        "LiveTradeRecorder: merge error for %s (shards preserved "
                        "for retry on next finalize): %s",
                        date_str,
                        exc,
                    )

    def _next_shard_seq(self, date_str: str) -> int:
        """Return the next shard sequence number for date_str.

        G6 fix: on the FIRST call for a given date in this process's
        lifetime, seeds `_shard_seq[date_str]` from any existing
        `{date}.part<NNNNNNNN>.parquet` files already on disk (left by a
        prior process — e.g. orphan shards that recovery could not fold, see
        module docstring "G6"), so this process's next sequence number is
        strictly greater than any shard name already present. This guarantees
        the invariant: a restarted recorder can never `os.replace` over a
        shard written by a prior process, because it never reuses a seq
        number that already exists on disk for that date.

        Seeding runs at most once per date per process (subsequent calls hit
        the in-memory counter directly) — cheap `os.listdir` scan, not a
        parquet read.
        """
        if date_str not in self._shard_seq_seeded:
            self._shard_seq_seeded.add(date_str)
            prefix = f"{date_str}.part"
            max_existing = -1
            try:
                existing = os.listdir(self._capture_dir)
            except FileNotFoundError:
                existing = []
            for fname in existing:
                if not fname.startswith(prefix):
                    continue
                # Extract the digit run right after the prefix, ignoring any
                # further suffix (".parquet", ".parquet.merged", ".parquet.tmp").
                rest = fname[len(prefix):]
                seq_str = rest.split(".", 1)[0]
                if seq_str.isdigit():
                    max_existing = max(max_existing, int(seq_str))
            self._shard_seq[date_str] = max_existing + 1
        seq = self._shard_seq[date_str]
        self._shard_seq[date_str] = seq + 1
        return seq

    def _write_shards(self, rows: list[dict]) -> set[str]:
        """Write an append-only shard file per UTC date touched by this batch.

        O(len(rows)) — never reads any other shard or the existing canonical
        `{date}.parquet` file. This is the hot path invoked on every periodic
        and buffer-full auto-flush; keeping it append-only is what bounds
        per-flush cost independent of how much data has accumulated so far
        this session (G8).

        SAFETY: all writes go to _capture_dir which is under
        {capture_root}/{session_id}. This path can never equal
        data/btcusdt/aggTrades/ (different hierarchy, guarded in __init__).

        Returns:
            Set of UTC date strings ("YYYY-MM-DD") that received a new shard.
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

        touched: set[str] = set()
        for date_str, date_rows in by_date.items():
            seq = self._next_shard_seq(date_str)
            shard_path = os.path.join(
                self._capture_dir, f"{date_str}.part{seq:08d}.parquet"
            )
            tmp_path = shard_path + ".tmp"

            df = pd.DataFrame(date_rows, columns=_COLUMNS).astype(_DTYPES)
            # Batch-local stable sort: rows within one flush are already
            # near-time-ordered from the live stream; this only orders the
            # NEW rows, never touches any other shard or the canonical file.
            df.sort_values("timestamp", kind="mergesort", inplace=True)
            df.reset_index(drop=True, inplace=True)
            df.to_parquet(tmp_path, compression="snappy", index=False)
            os.replace(tmp_path, shard_path)  # atomic publish of the shard

            self._pending_shard_dates.add(date_str)
            touched.add(date_str)
            logger.debug(
                "LiveTradeRecorder: %d rows → shard %s",
                len(df),
                os.path.basename(shard_path),
            )
        return touched

    def _merge_day_shards(self, date_str: str) -> None:
        """Consolidate all pending shards for date_str into the canonical file.

        Runs ONLY at finalize time (public flush() / on_stop()) — never on the
        periodic/buffer-full hot path. This is the single place per date, per
        session, that reads the day's accumulated data — bounding the
        O(day-size) read+sort+rewrite cost to (at most) one occurrence instead
        of once per periodic flush (G8). Resulting canonical file content is
        row-equivalent to what the old whole-day-rewrite-per-flush produced:
        same rows, same mergesort-stable ascending timestamp order.

        SAFETY: atomic tmp+os.replace publish of the merged canonical file.
        Shards are only cleared from _pending_shard_dates AFTER the canonical
        file is durably published — if this raises partway through, shards
        remain on disk (unrenamed) and this date stays in _pending_shard_dates
        so the NEXT finalize retries the merge from scratch.

        F-A3 (RONDA 2, post-Judgment-Day) crash-safety fix: consumption of a
        shard is now a two-step commit, not a single best-effort delete.
          1. COMMIT POINT (must be crash-safe): each shard already folded into
             the just-published canonical file is atomically RENAMED to
             `{shard_path}.merged` via `os.replace`. A `.merged` suffix is
             NEVER matched by the orphan-shard glob (`_recover_orphan_shards`)
             nor by this method's own `shard_paths` glob below — both require
             an exact `.parquet` suffix — so once the rename succeeds, that
             shard can NEVER be re-folded into the canonical file again, even
             if the process crashes immediately afterward (before the sweep
             below ever runs).
          2. Best-effort cosmetic sweep: the now-harmless `.merged` file is
             deleted. Its rows are already durably committed via step 1, so a
             failure here (Windows AV/indexer file locks are realistic) is
             cosmetic only — a stray `.merged` file can never cause duplicate
             rows on a future load or merge.
        Invariant (once a shard's rename has executed): a shard renamed to
        `.merged` can never be re-merged — both globs require an exact
        `.parquet` suffix, so `.merged` files are ignored on every future merge
        and orphan-recovery. This fully closes the common failure the prior
        best-effort `os.remove(shard_path)` left open: a *locked-file DELETE
        failure* (Windows AV/indexer) used to leave the shard under its ORIGINAL
        `.parquet` name and get it re-folded on the next merge — now the rename
        is the durable commit point, so a delete/rename failure is cosmetic.

        RESIDUAL (narrow, capture-data only, never order execution): the
        canonical `os.replace` (publish) happens BEFORE the per-shard rename
        loop, one shard at a time. A hard process crash landing strictly between
        the canonical publish and a given shard's own rename leaves that shard
        as `.parquet` with its rows already durably in the canonical file, so
        orphan-recovery would re-fold it → duplicate rows for that shard. This
        window is microseconds-wide (vs the whole publish→delete interval
        before) and belongs to the capture/replay-parity files only. Full
        closure would require carrying `trade_id` into the shard schema and a
        merge-time `drop_duplicates` — deferred as disproportionate for a
        best-effort capture recorder.
        """
        shard_paths = sorted(
            os.path.join(self._capture_dir, fname)
            for fname in os.listdir(self._capture_dir)
            if fname.startswith(f"{date_str}.part") and fname.endswith(".parquet")
        )
        if not shard_paths:
            self._pending_shard_dates.discard(date_str)
            return

        canonical_path = os.path.join(self._capture_dir, f"{date_str}.parquet")
        frames: list[pd.DataFrame] = []

        if os.path.exists(canonical_path):
            try:
                frames.append(pd.read_parquet(canonical_path))
            except Exception as exc:
                # FIX 4: do NOT silently overwrite — that would discard all
                # previously-merged ticks. Write the pending shards' rows to a
                # recovery file so the original intact canonical file is
                # preserved. Shards are intentionally NOT deleted here so a
                # future manual/automated recovery can still reach them.
                recovery_path = os.path.join(
                    self._capture_dir,
                    f"{date_str}.parquet.recovery.{int(time.time() * 1000)}",
                )
                logger.error(
                    "LiveTradeRecorder: error reading canonical %s during merge: "
                    "%s — writing pending shards to %s to preserve prior data",
                    canonical_path,
                    exc,
                    recovery_path,
                )
                shard_frames = [pd.read_parquet(p) for p in shard_paths]
                merged_new = pd.concat(shard_frames, ignore_index=True)
                merged_new.sort_values("timestamp", kind="mergesort", inplace=True)
                merged_new.reset_index(drop=True, inplace=True)
                tmp_recovery = recovery_path + ".tmp"
                merged_new.to_parquet(tmp_recovery, compression="snappy", index=False)
                os.replace(tmp_recovery, recovery_path)
                return  # CRITICAL: skip overwriting/deleting; preserve for retry

        for shard_path in shard_paths:
            frames.append(pd.read_parquet(shard_path))

        combined = pd.concat(frames, ignore_index=True)
        combined.sort_values("timestamp", kind="mergesort", inplace=True)
        combined.reset_index(drop=True, inplace=True)
        combined = combined.astype(_DTYPES)

        tmp_path = canonical_path + ".tmp"
        combined.to_parquet(tmp_path, compression="snappy", index=False)
        os.replace(tmp_path, canonical_path)  # atomic publish of the canonical file

        for shard_path in shard_paths:
            merged_marker = shard_path + ".merged"
            try:
                # F-A3 commit point: rename FIRST (never delete-then-rename).
                # Once this succeeds, the shard is permanently immune to
                # reprocessing by any future merge/orphan-recovery pass.
                os.replace(shard_path, merged_marker)
            except OSError as exc:
                # Rename itself failed (e.g. locked file) — the shard's rows
                # are already durably in the canonical file above, but the
                # shard is STILL under its original ".parquet" name and could
                # be reprocessed by a future merge. Not silently swallowed:
                # log loudly so this residual risk is visible/investigable.
                logger.error(
                    "LiveTradeRecorder: failed to mark shard %s as merged "
                    "after its rows were durably committed to %s — shard "
                    "left under its original name and may be reprocessed "
                    "on a future merge: %s",
                    shard_path, canonical_path, exc,
                )
                continue
            # Best-effort cosmetic cleanup of the now-harmless `.merged`
            # marker. Its rows are already committed via the rename above,
            # so a delete failure here (AV/indexer lock) is purely cosmetic —
            # it is never matched by the canonical "{date}.parquet" name nor
            # by any shard-glob (both require an exact ".parquet" suffix), so
            # it can never cause duplicate rows on a future load or merge.
            try:
                os.remove(merged_marker)
            except OSError:
                pass

        self._pending_shard_dates.discard(date_str)
        logger.debug(
            "LiveTradeRecorder: merged %d shard(s) → %d rows → %s/%s.parquet",
            len(shard_paths),
            len(combined),
            self._symbol,
            date_str,
        )
