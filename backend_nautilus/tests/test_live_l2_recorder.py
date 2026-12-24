"""LiveL2Recorder tests — Phase 6.3, raw-L2 depth feed pilot side-car.

JD round1 LIVE-RAIL fix classes covered here:
  - fix #3 (CRITICAL): recorder I/O runs OFF the calling (feed/WS-consumer)
    thread, and writes NEVER re-read+rewrite a whole day (sharded, append-
    only instead).
  - fix #5 (WARNING): close() cannot race a concurrent flush / lose rows.

Layout changed from a single `{date}.parquet` file per day to
`{date}/<shard>.parquet` (one or more append-only shards per day) — see
`live_l2_recorder.py`'s module docstring. `_read_all_shards()` below reads
and concatenates every shard for a date, sorted by timestamp, so the
per-row assertions stay simple.
"""
from __future__ import annotations

import glob
import os
import time

import pandas as pd
import pytest

from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.live.live_l2_recorder import LiveL2Recorder


def _snapshot(instrument, ts_ms: int, *, gap: bool = False, no_data: bool = False) -> RawL2Snapshot:
    ts_ns = ts_ms * 1_000_000
    return RawL2Snapshot(
        instrument_id=instrument.id,
        bid_prices=[100.0, 99.0],
        bid_qtys=[1.0, 2.0],
        ask_prices=[101.0],
        ask_qtys=[1.5],
        gap=gap,
        no_data=no_data,
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _day_dir(tmp_path, session_id: str, symbol: str, date_str: str) -> str:
    return os.path.join(str(tmp_path), session_id, symbol, "depth_l2_raw_capture", date_str)


def _read_all_shards(day_dir: str) -> pd.DataFrame:
    shard_paths = sorted(glob.glob(os.path.join(day_dir, "*.parquet")))
    assert shard_paths, f"no shard parquet files found under {day_dir}"
    frames = [pd.read_parquet(p) for p in shard_paths]
    df = pd.concat(frames, ignore_index=True)
    df.sort_values("timestamp", kind="mergesort", inplace=True)
    df.reset_index(drop=True, inplace=True)
    return df


class TestCanonicalPathIsolation:
    def test_refuses_to_write_into_canonical_depth_l2_raw_dir(self, tmp_path):
        """`capture_root` accidentally set TO the canonical depth_l2_raw dir
        nests `_capture_dir` inside it -> the commonpath guard must trip
        (same shape as LiveTradeRecorder's aggTrades isolation check)."""
        from backend_nautilus.live import live_l2_recorder as mod

        original_root = mod._PROJECT_ROOT
        mod._PROJECT_ROOT = str(tmp_path)
        try:
            canonical = os.path.join(str(tmp_path), "data", "btcusdt", "depth_l2_raw")
            os.makedirs(canonical, exist_ok=True)
            with pytest.raises(ValueError, match="canonical"):
                LiveL2Recorder(
                    capture_root=canonical,
                    symbol="btcusdt",
                    session_id="testsession",
                )
        finally:
            mod._PROJECT_ROOT = original_root


class TestBufferingAndFlush:
    def test_on_snapshot_buffers_and_close_flushes_sharded_parquet(self, tmp_path):
        instrument = make_instrument()
        recorder = LiveL2Recorder(
            capture_root=str(tmp_path), symbol="btcusdt", session_id="testsession",
            buffer_size=2, periodic_flush_s=999999,
        )
        # Fixed anchor day (2026-07-09, matches this pilot's data validity window).
        base_ms = 1_783_611_141_205

        recorder.on_snapshot(_snapshot(instrument, base_ms))
        recorder.on_snapshot(_snapshot(instrument, base_ms + 1000))  # buffer_size=2 -> triggers flush
        recorder.close()  # deterministic drain — writer thread is async now (fix #3)

        day_dir = _day_dir(tmp_path, "testsession", "btcusdt", "2026-07-09")
        df = _read_all_shards(day_dir)
        assert len(df) == 2
        assert list(df.columns) == ["timestamp", "bid_prices", "bid_qtys", "ask_prices", "ask_qtys", "gap", "no_data"]
        assert df["timestamp"].tolist() == [base_ms, base_ms + 1000]
        assert df["gap"].tolist() == [False, False]
        assert df["no_data"].tolist() == [False, False]

    def test_close_flushes_remaining_buffer(self, tmp_path):
        instrument = make_instrument()
        recorder = LiveL2Recorder(
            capture_root=str(tmp_path), symbol="btcusdt", session_id="testsession2",
            buffer_size=1000, periodic_flush_s=999999,
        )
        base_ms = 1_783_611_141_205
        recorder.on_snapshot(_snapshot(instrument, base_ms, gap=True))
        recorder.close()

        day_dir = _day_dir(tmp_path, "testsession2", "btcusdt", "2026-07-09")
        df = _read_all_shards(day_dir)
        assert len(df) == 1
        assert bool(df["gap"].iloc[0]) is True

    def test_second_flush_writes_a_new_shard_never_overwrites(self, tmp_path):
        """JD round1 fix #3: a flush NEVER re-reads/rewrites an existing
        shard — a second flush for the same day writes a SEPARATE shard
        file. Reading+concatenating all shards yields the full row set."""
        instrument = make_instrument()
        recorder = LiveL2Recorder(
            capture_root=str(tmp_path), symbol="btcusdt", session_id="testsession3",
            buffer_size=1, periodic_flush_s=999999,
        )
        base_ms = 1_783_611_141_205
        recorder.on_snapshot(_snapshot(instrument, base_ms))
        recorder.on_snapshot(_snapshot(instrument, base_ms + 5000))
        recorder.close()

        day_dir = _day_dir(tmp_path, "testsession3", "btcusdt", "2026-07-09")
        shard_paths = sorted(glob.glob(os.path.join(day_dir, "*.parquet")))
        assert len(shard_paths) == 2, "buffer_size=1 must produce 2 separate shard flushes"

        df = _read_all_shards(day_dir)
        assert len(df) == 2
        assert df["timestamp"].tolist() == [base_ms, base_ms + 5000]

    def test_no_data_snapshot_round_trips_flag(self, tmp_path):
        instrument = make_instrument()
        recorder = LiveL2Recorder(
            capture_root=str(tmp_path), symbol="btcusdt", session_id="testsession4",
            buffer_size=1000, periodic_flush_s=999999,
        )
        base_ms = 1_783_611_141_205
        recorder.on_snapshot(_snapshot(instrument, base_ms, no_data=True))
        recorder.close()

        day_dir = _day_dir(tmp_path, "testsession4", "btcusdt", "2026-07-09")
        df = _read_all_shards(day_dir)
        assert bool(df["no_data"].iloc[0]) is True


class TestOffThreadNonBlocking:
    """JD round1 fix #3 (CRITICAL): `on_snapshot()` must be O(1) and NEVER
    perform I/O on the calling thread — a slow/stalled disk write must not
    stall the feed/WS-consumer thread that calls it."""

    def test_on_snapshot_returns_immediately_even_when_writer_is_slow(self, tmp_path, monkeypatch):
        instrument = make_instrument()
        recorder = LiveL2Recorder(
            capture_root=str(tmp_path), symbol="btcusdt", session_id="slowsession",
            buffer_size=1, periodic_flush_s=999999,
        )

        # Simulate a slow disk: the WRITER thread's parquet write blocks for
        # a while. `on_snapshot()` (called from the "feed thread", i.e. THIS
        # test thread) must still return near-instantly — it only enqueues.
        real_write = recorder._write_rows_sharded

        def _slow_write(rows):
            time.sleep(0.3)
            real_write(rows)

        monkeypatch.setattr(recorder, "_write_rows_sharded", _slow_write)

        base_ms = 1_783_611_141_205
        t0 = time.monotonic()
        recorder.on_snapshot(_snapshot(instrument, base_ms))
        elapsed = time.monotonic() - t0

        assert elapsed < 0.05, (
            f"on_snapshot() took {elapsed:.3f}s — must be O(1)/non-blocking "
            "even when the writer thread's disk I/O is slow (fix #3)"
        )
        recorder.close()  # drains the slow write before returning

    def test_writer_runs_on_a_separate_thread(self, tmp_path):
        instrument = make_instrument()
        recorder = LiveL2Recorder(
            capture_root=str(tmp_path), symbol="btcusdt", session_id="threadsession",
            buffer_size=1000, periodic_flush_s=999999,
        )
        assert recorder._writer_thread is not None
        assert recorder._writer_thread.is_alive()
        assert recorder._writer_thread.name == "LiveL2RecorderWriter"
        recorder.on_snapshot(_snapshot(instrument, 1_783_611_141_205))
        recorder.close()
        assert not recorder._writer_thread.is_alive()

    def test_queue_is_bounded_and_drops_oldest_on_overflow(self, tmp_path):
        """Fix #3's non-blocking guarantee requires a BOUNDED queue — an
        unbounded one would just move the stall from disk I/O to unbounded
        memory growth under sustained backpressure."""
        instrument = make_instrument()
        recorder = LiveL2Recorder(
            capture_root=str(tmp_path), symbol="btcusdt", session_id="boundedsession",
            buffer_size=1000, periodic_flush_s=999999, queue_maxsize=3,
        )
        # Freeze the writer thread so nothing drains the queue while we
        # push snapshots past the bound.
        recorder._stop_event.set()  # writer loop will exit after its next drain cycle
        recorder._writer_thread.join(timeout=2.0)

        base_ms = 1_783_611_141_205
        for i in range(10):
            recorder.on_snapshot(_snapshot(instrument, base_ms + i))

        assert recorder._queue.qsize() <= 3
        assert recorder._dropped_snapshots > 0


class TestCloseRaceSafety:
    """JD round1 fix #5 (WARNING): close() must not race a concurrent
    flush / lose rows."""

    def test_close_is_idempotent_and_final_row_count_is_exact(self, tmp_path):
        instrument = make_instrument()
        recorder = LiveL2Recorder(
            capture_root=str(tmp_path), symbol="btcusdt", session_id="closerace",
            buffer_size=5, periodic_flush_s=999999,
        )
        base_ms = 1_783_611_141_205
        for i in range(23):
            recorder.on_snapshot(_snapshot(instrument, base_ms + i))
        recorder.close()
        # Calling close() again must not raise or duplicate rows (writer
        # thread already stopped; belt-and-braces flush is a no-op).
        recorder.close()

        day_dir = _day_dir(tmp_path, "closerace", "btcusdt", "2026-07-09")
        df = _read_all_shards(day_dir)
        assert len(df) == 23
        assert sorted(df["timestamp"].tolist()) == [base_ms + i for i in range(23)]


class TestBoundedRequeueOnPersistentFlushFailure:
    """JD round2 fix C2 (CRITICAL): a persistent write failure (disk-full/
    ENOSPC, permission error, malformed row) used to requeue the WHOLE
    failing batch unconditionally on EVERY flush attempt, with no
    cap/drop/backoff -- unbounded memory growth (OOM risk of the process
    hosting the live TradingNode) since the writer thread keeps
    re-triggering the failing flush on every new row. Best-effort side-car
    capture must NEVER be able to OOM the trading process."""

    def test_requeue_buffer_is_capped_on_persistent_write_failure(self, tmp_path, monkeypatch):
        from backend_nautilus.live import live_l2_recorder as mod

        monkeypatch.setattr(mod, "_MAX_PENDING_FLUSH_ROWS", 50)

        instrument = make_instrument()
        recorder = LiveL2Recorder(
            capture_root=str(tmp_path), symbol="btcusdt", session_id="failsession",
            buffer_size=10, periodic_flush_s=999999, queue_maxsize=5000,
        )

        def _always_fail(rows):
            raise OSError("simulated disk-full (ENOSPC)")

        monkeypatch.setattr(recorder, "_write_rows_sharded", _always_fail)

        base_ms = 1_783_611_141_205
        for i in range(500):
            recorder.on_snapshot(_snapshot(instrument, base_ms + i))

        # Give the writer thread time to drain the queue and repeatedly
        # fail-and-requeue every flush attempt.
        deadline = time.monotonic() + 3.0
        while recorder._queue.qsize() > 0 and time.monotonic() < deadline:
            time.sleep(0.05)

        assert len(recorder._buffer) <= 50, (
            f"requeue buffer must be bounded on persistent write failure, "
            f"got {len(recorder._buffer)} rows pending (unbounded growth = "
            f"OOM risk on the live TradingNode process)"
        )

        recorder._stop_event.set()
        recorder._writer_thread.join(timeout=2.0)

    def test_malformed_row_timestamp_is_skipped_not_wedged_forever(self, tmp_path):
        """A single row with a malformed/out-of-range `timestamp` (would
        raise OverflowError/ValueError/OSError from `datetime.fromtimestamp`)
        must be dropped on its own, never let the WHOLE flush batch fail
        and requeue the other, VALID rows behind it forever."""
        instrument = make_instrument()
        recorder = LiveL2Recorder(
            capture_root=str(tmp_path), symbol="btcusdt", session_id="malformedsession",
            buffer_size=3, periodic_flush_s=999999,
        )
        base_ms = 1_783_611_141_205
        recorder.on_snapshot(_snapshot(instrument, base_ms))
        # Bypass on_snapshot()'s dict construction to directly simulate an
        # already-malformed row reaching the writer (out-of-range ms value
        # -> datetime.fromtimestamp raises).
        recorder._queue.put_nowait({
            "timestamp": 99_999_999_999_999_999,
            "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
            "gap": False, "no_data": False,
        })
        recorder.on_snapshot(_snapshot(instrument, base_ms + 1))
        recorder.close()

        day_dir = _day_dir(tmp_path, "malformedsession", "btcusdt", "2026-07-09")
        df = _read_all_shards(day_dir)
        assert sorted(df["timestamp"].tolist()) == [base_ms, base_ms + 1], (
            "the 2 VALID rows must survive the flush even though a 3rd "
            "row in the same batch had a malformed timestamp"
        )


class TestCloseDrainsQueueTOCTOU:
    """JD round2 fix W3 (WARNING): a row enqueued in the TOCTOU window
    right after `_writer_loop` evaluates its exit condition (but before
    the thread actually returns) used to be silently lost -- `close()`'s
    final flush only ever flushed `_buffer`, never drained `_queue`."""

    def test_close_drains_queue_not_just_buffer(self, tmp_path):
        instrument = make_instrument()
        recorder = LiveL2Recorder(
            capture_root=str(tmp_path), symbol="btcusdt", session_id="toctousession",
            buffer_size=1000, periodic_flush_s=999999,
        )
        base_ms = 1_783_611_141_205
        recorder.on_snapshot(_snapshot(instrument, base_ms))

        # Simulate the writer thread already fully stopped (its own final
        # flush already ran) while a row is enqueued in the TOCTOU window
        # right after -- i.e., directly onto `_queue`, bypassing the dead
        # writer thread entirely.
        recorder._stop_event.set()
        recorder._writer_thread.join(timeout=2.0)
        assert not recorder._writer_thread.is_alive()
        recorder._queue.put_nowait({
            "timestamp": base_ms + 1,
            "bid_prices": [], "bid_qtys": [], "ask_prices": [], "ask_qtys": [],
            "gap": False, "no_data": False,
        })

        recorder.close()

        day_dir = _day_dir(tmp_path, "toctousession", "btcusdt", "2026-07-09")
        df = _read_all_shards(day_dir)
        assert sorted(df["timestamp"].tolist()) == [base_ms, base_ms + 1], (
            "close() must drain rows still sitting in `_queue` (TOCTOU "
            "window), not just `_buffer`"
        )


def test_write_sharded_bounds_arrow_row_group_chunks(tmp_path):
    """T5e: the periodic flush must not hold the GIL in one giant conversion;
    each parquet row group is bounded to the chunk size and all rows survive."""
    import pyarrow.parquet as pq
    from backend_nautilus.live import live_l2_recorder as mod

    instrument = make_instrument()
    recorder = LiveL2Recorder(
        capture_root=str(tmp_path), symbol="btcusdt", session_id="chunkbounded",
        buffer_size=1000, periodic_flush_s=999999,
    )
    base_ms = 1_783_611_141_205
    for i in range(20):
        recorder.on_snapshot(_snapshot(instrument, base_ms + i * 1000))
    recorder.close()

    day_dir = _day_dir(tmp_path, "chunkbounded", "btcusdt", "2026-07-09")
    shard_paths = sorted(glob.glob(os.path.join(day_dir, "*.parquet")))
    assert len(shard_paths) == 1
    parquet_file = pq.ParquetFile(shard_paths[0])
    row_counts = [
        parquet_file.metadata.row_group(i).num_rows
        for i in range(parquet_file.metadata.num_row_groups)
    ]
    limit = int(getattr(mod, "_PARQUET_WRITE_CHUNK_ROWS", 8))
    assert limit <= 32
    assert sum(row_counts) == 20
    assert max(row_counts) <= limit, row_counts
    df = _read_all_shards(day_dir)
    assert sorted(df["timestamp"].tolist()) == [base_ms + i * 1000 for i in range(20)]
