"""LiveL2Recorder — Side-car that records live `RawL2Snapshot` objects to
parquet, for the Phase 7 (fidelity gates, future work unit) backtest==live
parity comparison — mold `live_recorder.py` (`LiveTradeRecorder`), scoped
DOWN to this pilot's actual near-term need.

Writes to: {capture_root}/{session_id}/{symbol}/depth_l2_raw_capture/YYYY-MM-DD/<shard>.parquet
NEVER to:  data/{symbol}/depth_l2_raw/ (canonical recorded L2 history —
INVIOLABLE, same isolation contract `LiveTradeRecorder` enforces for
aggTrades).

Loader-schema columns (`RawL2Snapshot` field-for-field, load-bearing names):
  timestamp   int64   snapshot.ts_event // 1_000_000  (embedded exchange ts, ms)
  bid_prices  list[float64]
  bid_qtys    list[float64]
  ask_prices  list[float64]
  ask_qtys    list[float64]
  gap         bool
  no_data     bool

JD round1 LIVE-RAIL fix #3/#5 (CRITICAL/WARNING — this recorder used to be
a read-concat-rewrite-whole-day writer called SYNCHRONOUSLY on the SAME
`LiveL2FeedThread` that also feeds `LayeringActor`. `_write_rows`'s
read-existing-parquet + concat + rewrite-whole-day I/O is O(day^2) as the
day's file grows, and running it on the WS-consumer thread stalled that
thread for multi-second windows — long enough to blow the WS
`ping_timeout` and force a reconnect/resync churn on the actual indicator
feed. Fixed by TWO changes, together:

  1. `on_snapshot()` is now O(1) and NEVER does I/O itself — it only
     enqueues a row onto a bounded `queue.Queue` (drop-oldest on overflow,
     rate-limited warning). A DEDICATED writer thread (`_writer_loop`)
     owns ALL parquet I/O, completely off the feed/WS-consumer thread —
     `on_snapshot()` returning is now independent of disk speed.
  2. `_write_rows` no longer reads the existing day file back in. It
     writes a brand-new, uniquely-named shard parquet under a per-day
     subdirectory (append-only — mirrors the shard-naming convention
     `DepthL2RawRecorder` uses, `backend/recorder/depth_l2_raw_recorder.py`
     `_write_rows_by_date`, scoped down: no requeue-on-partial-failure
     machinery, since this side-car still has no production consumer —
     Phase 7 is the first reader, and reading N small shards per day is
     no harder than reading 1). A shard is NEVER re-read or rewritten
     once written — O(rows-in-this-flush) I/O per flush, not O(day size).

`close()` stops the writer thread and blocks (up to `_WRITER_JOIN_TIMEOUT_S`)
until it reports fully stopped, then drains any rows still sitting in
`_queue` (JD round2 fix W3 — a row enqueued in the TOCTOU window between
`_writer_loop`'s exit-condition check and the thread actually returning
would otherwise be silently lost, since the writer's own final flush only
ever flushed what had already made it into `_buffer`) before doing one
final synchronous flush under the same lock the writer thread uses. This
makes `close()` race-safe in the NORMAL case (writer thread confirmed
stopped within the join timeout). If the writer thread does NOT stop in
time (logged loudly), the drain+flush still runs as a best-effort safety
net, but it can no longer make the same never-race guarantee — corrected
from this docstring's previous over-promise (fix W3).

JD round2 fix C2 (CRITICAL): a persistent write failure (disk-full/ENOSPC,
permission error, or a malformed `row["timestamp"]` making
`datetime.fromtimestamp` raise) used to requeue the WHOLE failing batch
unconditionally on EVERY flush attempt with no cap/drop/backoff — unbounded
memory growth (OOM risk of the process hosting the live TradingNode) since
the writer thread keeps re-triggering the failing flush on every new row.
Fixed by THREE changes, together: (1) the requeue buffer is bounded
(`_MAX_PENDING_FLUSH_ROWS`, drop-OLDEST past the cap, rate-limited
warning — mirrors the ingestion `_queue`'s own drop-oldest policy);
(2) exponential backoff between repeated flush-failure retries (never
hammer a persistently-failing disk); (3) a single malformed row's
timestamp is dropped/skipped on its own inside `_write_rows_sharded`
instead of raising and wedging the WHOLE batch (including otherwise-valid
rows) behind it forever. Best-effort capture must NEVER be able to OOM the
trading process.

Delivery idiom: `on_snapshot()` is still called directly from
`LiveL2FeedThread`'s background thread (mirrors that feed's direct-
injection convention, NOT a Nautilus `Actor` subscribing via msgbus) — but
it is now a cheap, non-blocking enqueue, never I/O. See `live_l2_feed.py`'s
module docstring for the injection-idiom rationale.

Sim-time discipline: the `timestamp` column is ALWAYS
`snapshot.ts_event // 1_000_000` — the exchange-embedded timestamp the
snapshot already carries (fidelity CORE rule). Wall-clock
(`time.monotonic()`/`time.time_ns()`) is used ONLY for periodic-flush I/O
scheduling and shard-filename uniqueness, same carve-out `LiveTradeRecorder`/
`DepthL2RawRecorder` document for their own periodic-flush/shard-naming.
"""
from __future__ import annotations

import logging
import os
import queue
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Optional

import pyarrow as pa
import pyarrow.parquet as pq

from backend_nautilus.data.depth_data import RawL2Snapshot

logger = logging.getLogger(__name__)

_PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)

# Loader-schema column names — MUST match RawL2Snapshot field-for-field.
_COLUMNS = ["timestamp", "bid_prices", "bid_qtys", "ask_prices", "ask_qtys", "gap", "no_data"]
_DTYPES: dict[str, str] = {
    "timestamp": "int64",
    "gap": "bool",
    "no_data": "bool",
}

# Bounded queue between `on_snapshot()` (feed thread) and the dedicated
# writer thread — best-effort side-car: drop-oldest on overflow rather than
# ever blocking the caller (fix #3). At the ~100ms live L2 cadence, 20000
# entries is ~33 minutes of buffered snapshots before drop-oldest kicks in.
_QUEUE_MAXSIZE = 20_000
_DROP_WARN_INTERVAL_S = 5.0
_WRITER_JOIN_TIMEOUT_S = 10.0
_QUEUE_GET_TIMEOUT_S = 0.5

# JD round2 fix C2: the requeue-on-flush-failure buffer is bounded too —
# same rationale/order of magnitude as `_QUEUE_MAXSIZE` (drop-OLDEST past
# the cap, rate-limited warning). A persistent write failure (disk-full,
# permission error) must never let `_buffer` grow unbounded.
_MAX_PENDING_FLUSH_ROWS = _QUEUE_MAXSIZE
# T5e: convert/write the batch in bounded Arrow chunks so the periodic flush
# never holds the GIL long enough to stall the TradingNode event loop.
_PARQUET_WRITE_CHUNK_ROWS = 8
_PARQUET_SCHEMA = pa.schema([
    ("timestamp", pa.int64()),
    ("bid_prices", pa.list_(pa.float64())),
    ("bid_qtys", pa.list_(pa.float64())),
    ("ask_prices", pa.list_(pa.float64())),
    ("ask_qtys", pa.list_(pa.float64())),
    ("gap", pa.bool_()),
    ("no_data", pa.bool_()),
])
_FLUSH_FAILURE_BACKOFF_BASE_S = 1.0
_FLUSH_FAILURE_BACKOFF_MAX_S = 30.0
_FLUSH_DROP_WARN_INTERVAL_S = 5.0


class LiveL2Recorder:
    """Records live `RawL2Snapshot` objects to day-bucketed, append-only
    shard parquet — via a dedicated writer thread, off the feed/WS-consumer
    thread.

    Usage (run_live_nautilus.py, mirrors LiveTradeRecorder's call-site shape):
        recorder = LiveL2Recorder(capture_root="data/live_capture", session_id=recorder.session_id)
        # fan-out target of LiveL2FeedThread's on_snapshot callback:
        feed_thread = LiveL2FeedThread(..., on_snapshot=recorder.on_snapshot)
        # In shutdown finally block (before node.dispose()):
        recorder.close()  # stops the writer thread + final flush
    """

    def __init__(
        self,
        capture_root: str,
        symbol: str = "btcusdt",
        session_id: Optional[str] = None,
        buffer_size: int = 2000,
        periodic_flush_s: int = 60,
        queue_maxsize: int = _QUEUE_MAXSIZE,
    ) -> None:
        self._capture_root = capture_root
        self._symbol = symbol.lower()
        self._session_id = session_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self._buffer_size = buffer_size
        self._periodic_flush_s = periodic_flush_s

        # Only the writer thread ever touches `_buffer` — no lock needed
        # for buffer membership, only for the write itself (fix #5).
        self._buffer: list[dict] = []
        self._write_lock = threading.Lock()
        self._last_flush_wall: float = time.monotonic()
        self._last_drop_warn_wall: float = 0.0
        self._total_snapshots: int = 0
        self._dropped_snapshots: int = 0

        # JD round2 fix C2: flush-failure backoff/requeue-cap bookkeeping.
        self._consecutive_flush_failures: int = 0
        self._last_flush_attempt_wall: float = 0.0
        self._last_flush_drop_warn_wall: float = 0.0
        self._dropped_flush_rows: int = 0

        self._queue: "queue.Queue[dict]" = queue.Queue(maxsize=queue_maxsize)
        self._stop_event = threading.Event()

        # SAFETY: never resolve to the canonical recorded L2 directory (same
        # guard shape as LiveTradeRecorder's aggTrades isolation check).
        _abs_capture = os.path.normcase(os.path.realpath(self._capture_dir))
        _canonical = os.path.normcase(os.path.realpath(
            os.path.join(_PROJECT_ROOT, "data", self._symbol, "depth_l2_raw")
        ))
        if _abs_capture == _canonical:
            raise ValueError(
                f"capture_dir {_abs_capture!r} resolves to the canonical "
                f"depth_l2_raw directory {_canonical!r}. This would clobber "
                "real recorded L2 history. Set a distinct capture_root/session_id."
            )
        try:
            _common = os.path.commonpath([_abs_capture, _canonical])
        except ValueError:
            _common = None
        if _common is not None and _common == _canonical:
            raise ValueError(
                f"capture_dir {_abs_capture!r} is inside the canonical "
                f"depth_l2_raw directory {_canonical!r}. Set a distinct "
                "capture_root/session_id."
            )

        os.makedirs(self._capture_dir, exist_ok=True)
        logger.info(
            "LiveL2Recorder session=%s capture_dir=%s", self._session_id, self._capture_dir,
        )

        # JD round1 fix #3: dedicated writer thread — owns ALL parquet I/O,
        # off the feed/WS-consumer thread that calls `on_snapshot()`.
        self._writer_thread = threading.Thread(
            target=self._writer_loop, name="LiveL2RecorderWriter", daemon=True,
        )
        self._writer_thread.start()

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def _capture_dir(self) -> str:
        return os.path.join(
            self._capture_root, self._session_id, self._symbol, "depth_l2_raw_capture",
        )

    # ── Public API ────────────────────────────────────────────────────────

    def on_snapshot(self, snapshot: RawL2Snapshot) -> None:
        """Enqueue one `RawL2Snapshot` — O(1), NEVER does I/O (fix #3).
        Called directly from `LiveL2FeedThread`'s background thread, the
        SAME thread that feeds `LayeringActor` — this must stay cheap and
        non-blocking no matter how slow the disk is."""
        row = {
            "timestamp": int(snapshot.ts_event) // 1_000_000,
            "bid_prices": list(snapshot.bid_prices),
            "bid_qtys": list(snapshot.bid_qtys),
            "ask_prices": list(snapshot.ask_prices),
            "ask_qtys": list(snapshot.ask_qtys),
            "gap": bool(snapshot.gap),
            "no_data": bool(snapshot.no_data),
        }
        try:
            self._queue.put_nowait(row)
        except queue.Full:
            # Drop-oldest: best-effort side-car, must never block/stall the
            # caller thread (fix #3) — pop one, then enqueue the newest.
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(row)
            except queue.Full:
                pass
            self._dropped_snapshots += 1
            self._warn_drop_rate_limited()

    def close(self) -> None:
        """Stop the writer thread and do the final flush. Blocks until the
        writer thread has fully stopped (up to `_WRITER_JOIN_TIMEOUT_S`),
        so `close()` can never race a concurrent write in the NORMAL case —
        any write still in flight when `close()` is called finishes under
        the SAME lock before this returns. Also drains any row still
        sitting in `_queue` (JD round2 fix W3) — a row enqueued in the
        TOCTOU window between `_writer_loop`'s exit-condition check and
        the thread actually returning would otherwise be silently lost,
        since the writer thread's own final flush only ever flushed what
        had already made it into `_buffer`."""
        self._stop_event.set()
        self._writer_thread.join(timeout=_WRITER_JOIN_TIMEOUT_S)
        if self._writer_thread.is_alive():
            logger.warning(
                "LiveL2Recorder: writer thread did not stop within %.0fs — "
                "draining + flushing anyway (best-effort, may race).",
                _WRITER_JOIN_TIMEOUT_S,
            )
        # JD round2 fix W3: drain `_queue` into `_buffer` BEFORE the final
        # flush — the writer thread's own final flush (at the end of
        # `_writer_loop`) only flushes `_buffer`, never `_queue` directly.
        self._drain_queue_into_buffer()
        # Belt-and-braces final flush (no-op if nothing pending) — same
        # lock as the writer thread uses.
        self._flush_locked()
        logger.info(
            "LiveL2Recorder closed — session=%s total_snapshots=%d dropped=%d",
            self._session_id, self._total_snapshots, self._dropped_snapshots,
        )

    # ── Writer thread (fix #3: OFF the feed/WS-consumer thread) ────────────

    def _writer_loop(self) -> None:
        """Drains `_queue`, batches rows into `_buffer`, and flushes sharded
        parquet — entirely on this dedicated thread. Keeps draining after
        `_stop_event` is set until the queue is empty, then does one final
        flush before returning (so `close()` never loses queued-but-
        unwritten rows)."""
        while not self._stop_event.is_set() or not self._queue.empty():
            try:
                row = self._queue.get(timeout=_QUEUE_GET_TIMEOUT_S)
            except queue.Empty:
                self._maybe_periodic_flush()
                continue
            self._append_row_to_buffer(row)
            if len(self._buffer) >= self._buffer_size and not self._flush_backoff_active():
                self._flush_locked()
            else:
                self._maybe_periodic_flush()
        self._flush_locked()

    def _append_row_to_buffer(self, row: dict) -> None:
        """Append `row` to `_buffer`, BOUNDED (JD round2 fix C2) —
        drop-OLDEST past `_MAX_PENDING_FLUSH_ROWS` regardless of WHY the
        buffer is growing (queue draining faster than a backoff-throttled
        flush can drain it, or a persistent write failure's own requeue —
        see `_flush_locked`). A slow/failing disk must never be able to
        grow `_buffer` unboundedly (OOM risk on the live TradingNode
        process)."""
        self._buffer.append(row)
        self._total_snapshots += 1
        if len(self._buffer) > _MAX_PENDING_FLUSH_ROWS:
            dropped = len(self._buffer) - _MAX_PENDING_FLUSH_ROWS
            self._buffer = self._buffer[-_MAX_PENDING_FLUSH_ROWS:]  # drop OLDEST
            self._dropped_flush_rows += dropped
            self._warn_flush_requeue_drop_rate_limited(dropped)

    def _drain_queue_into_buffer(self) -> None:
        """Move every row currently sitting in `_queue` into `_buffer`,
        non-blocking (JD round2 fix W3). Only safe to call once the writer
        thread is confirmed stopped — `_buffer` is otherwise writer-thread-
        owned. `close()` calls this as a best-effort safety net even when
        the writer thread did not stop within the join timeout (rare,
        logged loudly — see `close()`)."""
        while True:
            try:
                row = self._queue.get_nowait()
            except queue.Empty:
                break
            self._append_row_to_buffer(row)

    def _flush_backoff_active(self) -> bool:
        """JD round2 fix C2: exponential backoff between repeated
        flush-failure retries — never hammer a persistently-failing disk
        (disk-full/ENOSPC, permission error) on every single new row."""
        if self._consecutive_flush_failures <= 0:
            return False
        delay = min(
            _FLUSH_FAILURE_BACKOFF_MAX_S,
            _FLUSH_FAILURE_BACKOFF_BASE_S * (2 ** (self._consecutive_flush_failures - 1)),
        )
        return (time.monotonic() - self._last_flush_attempt_wall) < delay

    def _maybe_periodic_flush(self) -> None:
        now = time.monotonic()  # I/O scheduling only, never the data path.
        if (now - self._last_flush_wall) < self._periodic_flush_s or not self._buffer:
            return
        if self._flush_backoff_active():
            return
        self._last_flush_wall = now
        self._flush_locked()

    def _warn_drop_rate_limited(self) -> None:
        now = time.monotonic()  # I/O-scheduling diagnostic only.
        if now - self._last_drop_warn_wall >= _DROP_WARN_INTERVAL_S:
            self._last_drop_warn_wall = now
            logger.warning(
                "LiveL2Recorder: queue full (maxsize=%d) — dropping oldest "
                "buffered snapshot(s) (rate-limited warning; writer thread "
                "falling behind the feed).",
                self._queue.maxsize,
            )

    def _warn_flush_requeue_drop_rate_limited(self, dropped: int) -> None:
        now = time.monotonic()  # I/O-scheduling diagnostic only.
        if now - self._last_flush_drop_warn_wall >= _FLUSH_DROP_WARN_INTERVAL_S:
            self._last_flush_drop_warn_wall = now
            logger.warning(
                "LiveL2Recorder: requeue buffer full (cap=%d) after a "
                "persistent flush failure — dropped %d OLDEST pending "
                "row(s) (rate-limited warning; total dropped this "
                "session=%d). Best-effort side-car must never OOM the "
                "trading process.",
                _MAX_PENDING_FLUSH_ROWS, dropped, self._dropped_flush_rows,
            )

    # ── Internal (writer-thread-owned; close() may also call this once the
    #    writer thread is confirmed stopped) ────────────────────────────────

    def _flush_locked(self) -> None:
        with self._write_lock:
            if not self._buffer:
                return
            rows = self._buffer
            self._buffer = []
            self._last_flush_attempt_wall = time.monotonic()
            try:
                self._write_rows_sharded(rows)
            except Exception as exc:
                self._consecutive_flush_failures += 1
                logger.error(
                    "LiveL2Recorder flush error (%d rows, consecutive failures=%d): %s",
                    len(rows), self._consecutive_flush_failures, exc,
                )
                # JD round2 fix C2: best-effort side-car must NEVER be able
                # to OOM the trading process. Requeue at the FRONT for the
                # next flush (still under the lock, so no interleaving
                # write) — but BOUNDED, drop-OLDEST past the cap, same
                # policy as the ingestion `_queue`'s own overflow handling.
                # Before the fix this requeued the WHOLE failing batch
                # unconditionally on every flush attempt, growing
                # unbounded as new rows kept arriving faster than the
                # failing flush could ever succeed.
                merged = rows + self._buffer
                if len(merged) > _MAX_PENDING_FLUSH_ROWS:
                    dropped = len(merged) - _MAX_PENDING_FLUSH_ROWS
                    merged = merged[-_MAX_PENDING_FLUSH_ROWS:]  # drop OLDEST
                    self._dropped_flush_rows += dropped
                    self._warn_flush_requeue_drop_rate_limited(dropped)
                self._buffer = merged
            else:
                self._consecutive_flush_failures = 0

    def _write_rows_sharded(self, rows: list[dict]) -> None:
        """Write `rows` as brand-new shard parquet(s), one per day —
        NEVER reads an existing file back in, NEVER rewrites a shard once
        written (fix #3: eliminates the O(day^2) read-concat-rewrite that
        used to stall the caller thread). Mirrors `DepthL2RawRecorder`'s
        shard-naming convention (`{first_ts}-{last_ts}.{time_ns}.parquet`),
        scoped down: no partial-failure requeue-by-date splitting, since
        `_flush_locked` already requeues the WHOLE flush on any error.

        JD round2 fix C2: a single row with a malformed/out-of-range
        `timestamp` (raises OverflowError/ValueError/OSError from
        `datetime.fromtimestamp`) is dropped on its own here, instead of
        letting the exception bubble and wedge the WHOLE batch — including
        otherwise-valid rows — behind a permanently-failing flush forever."""
        by_date: dict[str, list[dict]] = defaultdict(list)
        skipped = 0
        for row in rows:
            try:
                date_str = datetime.fromtimestamp(row["timestamp"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
            except (OverflowError, ValueError, OSError, TypeError) as exc:
                skipped += 1
                logger.warning(
                    "LiveL2Recorder: dropping row with malformed timestamp %r: %s",
                    row.get("timestamp"), exc,
                )
                continue
            by_date[date_str].append(row)
        if skipped:
            logger.warning(
                "LiveL2Recorder: skipped %d row(s) with malformed timestamp during this flush.",
                skipped,
            )

        for date_str, date_rows in by_date.items():
            date_rows = sorted(date_rows, key=lambda r: r["timestamp"])
            day_dir = os.path.join(self._capture_dir, date_str)
            os.makedirs(day_dir, exist_ok=True)

            first_ts = date_rows[0]["timestamp"]
            last_ts = date_rows[-1]["timestamp"]
            shard_name = f"{first_ts:013d}-{last_ts:013d}.{time.time_ns()}.parquet"
            path = os.path.join(day_dir, shard_name)
            # Never overwrite an existing shard — append-only invariant
            # (same idiom as DepthL2RawRecorder's W9 guard). A filename
            # collision is astronomically unlikely (time_ns() suffix) but
            # fail-safe rather than clobber if it ever happens.
            seq = 0
            while os.path.exists(path):
                seq += 1
                shard_name = f"{first_ts:013d}-{last_ts:013d}.{time.time_ns()}-{seq}.parquet"
                path = os.path.join(day_dir, shard_name)

            tmp_path = path + ".tmp"
            try:
                writer = pq.ParquetWriter(
                    tmp_path, _PARQUET_SCHEMA, compression="snappy",
                )
                try:
                    for start in range(0, len(date_rows), _PARQUET_WRITE_CHUNK_ROWS):
                        chunk = date_rows[start:start + _PARQUET_WRITE_CHUNK_ROWS]
                        table = pa.Table.from_pydict(
                            {
                                name: [row[name] for row in chunk]
                                for name in _COLUMNS
                            },
                            schema=_PARQUET_SCHEMA,
                        )
                        writer.write_table(table)
                finally:
                    writer.close()
                os.replace(tmp_path, path)
            except Exception:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
            logger.debug(
                "LiveL2Recorder: %d rows -> new shard %s", len(date_rows), path,
            )
