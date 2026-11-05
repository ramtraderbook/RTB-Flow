"""Compatibilidad de append HF por su ciclo público, sobre datos aislados."""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pandas as pd
import pyarrow.parquet as pq
import pytest

from backend.recorder import depth_hf_recorder as hf

BASE_S = 1768478400  # 2026-01-15T12:00:00Z


class FakeDOM:
    def get_indicators(self):
        return {"dom_levels": [
            {"price": 50000.0, "bid_qty": 2.0, "ask_qty": 0.0},
            {"price": 50100.0, "bid_qty": 0.0, "ask_qty": 3.0},
        ]}


def frame(points):
    rows = []
    for second, price in points:
        row = {column: 0.0 for column in hf.ALL_COLS}
        row.update(timestamp=(BASE_S + second) * 1000, mark_price=float(price),
                   bid_price_0=50000.0, bid_qty_0=2.0,
                   ask_price_0=50100.0, ask_qty_0=3.0)
        rows.append(row)
    return pd.DataFrame(rows, columns=hf.ALL_COLS).astype({"timestamp": "int64"})


@pytest.fixture
def recording(tmp_path, monkeypatch):
    clock = {"now": BASE_S}
    monkeypatch.setattr(hf, "time", SimpleNamespace(
        time=lambda: clock["now"], time_ns=time.time_ns,
    ))
    monkeypatch.setattr(hf, "HF_WRITE_BATCH_ROWS", 2, raising=False)
    recorder = hf.DepthHFRecorder(data_dir=str(tmp_path), buffer_size=10000)
    recorder.initialize(FakeDOM())
    # Avoid timers: public stop performs the flush deterministically.
    monkeypatch.setattr(recorder, "PERIODIC_FLUSH_INTERVAL_S", 10**12)
    path = tmp_path / "btcusdt" / "depth_snapshots" / "2026-01-15.parquet"

    async def capture(points):
        assert await recorder.start() is True
        for second, price in points:
            clock["now"] = BASE_S + second
            recorder.set_price(float(price))
            recorder.on_depth()

    return recorder, path, capture


def test_ordered_append_uses_bounded_batches_and_preserves_all_columns(recording, monkeypatch):
    recorder, path, capture = recording
    old, new = [(i, i + 100) for i in range(4)], [(4, 104), (5, 105)]
    frame(old).to_parquet(path, index=False)
    full_reads, batch_sizes = [], []
    real_read, real_batches = pd.read_parquet, pq.ParquetFile.iter_batches

    def observed_read(source, *args, **kwargs):
        if str(source) == str(path) and kwargs.get("columns") is None:
            full_reads.append(str(source))
        return real_read(source, *args, **kwargs)

    def observed_batches(self, *args, **kwargs):
        for batch in real_batches(self, *args, **kwargs):
            batch_sizes.append(batch.num_rows)
            yield batch

    monkeypatch.setattr(pd, "read_parquet", observed_read)
    monkeypatch.setattr(pq.ParquetFile, "iter_batches", observed_batches)

    async def run():
        await capture(new)
        result = await recorder.stop()
        assert result["status"] == "stopped"
        assert result["session_snapshots"] == 2

    asyncio.run(run())
    pd.testing.assert_frame_equal(real_read(path), frame(old + new), check_exact=True)
    assert not (path.parent / ".writer_lock").exists()
    assert list(path.parent.glob("*.parquet")) == [path]
    assert full_reads == [], "normal append must not materialize the whole day's DataFrame"
    assert sum(batch_sizes) == len(old) and max(batch_sizes) <= 2


@pytest.mark.parametrize("old,new", [
    ([(0, 100), (1, 101)], [(1, 999), (2, 102)]),  # overlap: existing wins
    ([(2, 102), (0, 100)], [(3, 103)]),  # unordered existing file
    ([(0, 100), (0, 999)], [(1, 101)]),  # duplicate existing timestamp
    ([(0, 100), (1, 101), (1, 999), (2, 102)], [(3, 103)]),  # batch boundary
    ([(0, 100), (2, 102), (1, 101), (3, 103)], [(4, 104)]),  # cross-batch disorder
    ([(0, 100)], [(2, 102), (1, 101), (2, 999)]),  # unordered/duplicate new rows
])
def test_fallback_keeps_existing_first_wins_and_sorting(recording, old, new):
    recorder, path, capture = recording
    frame(old).to_parquet(path, index=False)
    expected = (pd.concat([frame(old), frame(new)], ignore_index=True)
                .drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True))

    async def run():
        await capture(new)
        result = await recorder.stop()
        assert result["status"] == "stopped"
        assert result["session_snapshots"] == len(new)

    asyncio.run(run())
    pd.testing.assert_frame_equal(pd.read_parquet(path), expected, check_exact=True)
    assert list(path.parent.glob("*.parquet")) == [path]


def test_new_day_preserves_original_unsorted_and_duplicate_behavior(recording):
    recorder, path, capture = recording
    points = [(2, 102), (1, 101), (2, 999)]

    async def run():
        await capture(points)
        assert (await recorder.stop())["status"] == "stopped"

    asyncio.run(run())
    pd.testing.assert_frame_equal(pd.read_parquet(path), frame(points), check_exact=True)


@pytest.mark.parametrize("fault", ["write", "mid_write", "replace"])
def test_failed_append_preserves_file_buffer_and_lock_until_retry(recording, monkeypatch, fault):
    recorder, path, capture = recording
    old, new = [(i, i + 100) for i in range(4)], [(4, 104)]
    frame(old).to_parquet(path, index=False)
    original_bytes = path.read_bytes()
    real_write, real_replace = pq.ParquetWriter.write_table, hf.os.replace

    writes = 0

    def failed_write(*args, **kwargs):
        nonlocal writes
        writes += 1
        if fault == "mid_write" and writes == 1:
            return real_write(*args, **kwargs)
        raise OSError("injected disk failure")

    def failed_replace(source, target):
        if str(target) == str(path):
            raise OSError("injected disk failure")
        return real_replace(source, target)

    async def run():
        await capture(new)
        with monkeypatch.context() as patch:
            if fault != "replace":
                patch.setattr(pq.ParquetWriter, "write_table", failed_write)
            else:
                patch.setattr(hf.os, "replace", failed_replace)
            result = await recorder.stop()
        assert result["status"] == "stop_failed"
        assert result["reason"] == "final_flush_failed"
        assert result["error"] == "injected disk failure"
        assert result["pending_buffer_count"] == 1
        assert result["dirty_buffer"] is True
        assert result["writer_lock_released"] is False
        assert path.read_bytes() == original_bytes
        assert (path.parent / ".writer_lock").exists()
        assert list(path.parent.glob("*.parquet")) == [path]
        retry = await recorder.stop()
        assert retry["status"] == "stopped"
        assert retry["session_snapshots"] == 1
        assert not (path.parent / ".writer_lock").exists()

    asyncio.run(run())
    pd.testing.assert_frame_equal(pd.read_parquet(path), frame(old + new), check_exact=True)


def test_partial_stream_read_failure_falls_back_without_losing_rows(recording, monkeypatch):
    recorder, path, capture = recording
    old, new = [(i, i + 100) for i in range(4)], [(4, 104)]
    frame(old).to_parquet(path, index=False)
    real_batches = pq.ParquetFile.iter_batches
    yielded = []

    def interrupted(self, *args, **kwargs):
        for batch in real_batches(self, *args, **kwargs):
            yielded.append(batch.num_rows)
            yield batch
            raise OSError("injected partial streaming read failure")

    monkeypatch.setattr(pq.ParquetFile, "iter_batches", interrupted)

    async def run():
        await capture(new)
        assert (await recorder.stop())["status"] == "stopped"

    asyncio.run(run())
    assert yielded == [2]
    pd.testing.assert_frame_equal(pd.read_parquet(path), frame(old + new), check_exact=True)
    assert list(path.parent.glob("*.parquet")) == [path]


def test_existing_extra_columns_use_original_merge(recording):
    recorder, path, capture = recording
    old, new = frame([(0, 100)]), frame([(1, 101)])
    old["legacy_extra"] = 7.0
    old.to_parquet(path, index=False)

    async def run():
        await capture([(1, 101)])
        assert (await recorder.stop())["status"] == "stopped"

    asyncio.run(run())
    pd.testing.assert_frame_equal(pd.read_parquet(path),
                                  pd.concat([old, new], ignore_index=True), check_exact=True)


def test_corrupt_existing_file_remains_untouched_and_new_rows_recover(recording):
    recorder, path, capture = recording
    path.write_bytes(b"corrupt existing parquet")
    points = [(0, 100)]

    async def run():
        await capture(points)
        assert (await recorder.stop())["status"] == "stopped"

    asyncio.run(run())
    assert path.read_bytes() == b"corrupt existing parquet"
    sidecars = list(path.parent.glob("*.recovery_*.parquet"))
    assert len(sidecars) == 1
    pd.testing.assert_frame_equal(pd.read_parquet(sidecars[0]), frame(points), check_exact=True)
    assert set(path.parent.glob("*.parquet")) == {path, sidecars[0]}
