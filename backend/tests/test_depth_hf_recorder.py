"""Regresiones del DepthHFRecorder: write-then-clear, lock, recovery sidecar, y collision-safe naming."""
from __future__ import annotations

import asyncio
import os
import re
import tempfile
import threading
import time

import pandas as pd

from backend.recorder.depth_hf_recorder import DepthHFRecorder


def test_flush_preserves_buffer_when_write_fails() -> None:
    """Si _write_parquet falla, el buffer NO debe limpiarse — datos se reintentan."""

    async def run() -> None:
        rec = DepthHFRecorder(data_dir="data", symbol="btcusdt")
        rec._buffer = [{"timestamp": 1, "mark_price": 100.0}, {"timestamp": 2, "mark_price": 101.0}]

        def boom(_rows: list[dict]) -> None:
            raise RuntimeError("disk full")

        rec._write_parquet = boom  # type: ignore[method-assign]

        await rec._flush_async()

        assert len(rec._buffer) == 2, "buffer debe conservar filas si la escritura falla"

    asyncio.run(run())


def test_flush_only_drops_written_rows_keeps_new_arrivals() -> None:
    """Las filas que llegan DURANTE el flush no se pierden cuando se descarta el copy."""

    async def run() -> None:
        rec = DepthHFRecorder(data_dir="data", symbol="btcusdt")
        rec._buffer = [{"timestamp": i, "mark_price": float(i)} for i in range(3)]

        written: list[list[dict]] = []

        def fake_write(rows: list[dict]) -> None:
            # Mientras "escribimos", simulamos que llega una fila nueva al buffer.
            rec._buffer.append({"timestamp": 99, "mark_price": 999.0})
            written.append(rows)

        rec._write_parquet = fake_write  # type: ignore[method-assign]

        await rec._flush_async()

        assert len(written) == 1 and len(written[0]) == 3
        assert rec._buffer == [{"timestamp": 99, "mark_price": 999.0}], (
            "tras flush exitoso, solo deben quedar las filas llegadas durante el await"
        )

    asyncio.run(run())


def test_concurrent_flushes_serialize_via_lock() -> None:
    """Dos _flush_async() simultáneos no pueden entrar a _write_parquet en paralelo."""

    async def run() -> None:
        rec = DepthHFRecorder(data_dir="data", symbol="btcusdt")
        rec._buffer = [{"timestamp": 1, "mark_price": 100.0}]

        in_flight = 0
        max_in_flight = 0
        gate = asyncio.Event()

        def fake_write(rows: list[dict]) -> None:
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            # Bloquea brevemente para forzar solapamiento si el lock no funcionara.
            import time
            time.sleep(0.05)
            in_flight -= 1

        rec._write_parquet = fake_write  # type: ignore[method-assign]

        async def repopulate_and_flush() -> None:
            await gate.wait()
            rec._buffer.append({"timestamp": 2, "mark_price": 200.0})
            await rec._flush_async()

        # Disparar dos flush en paralelo
        t1 = asyncio.create_task(rec._flush_async())
        t2 = asyncio.create_task(repopulate_and_flush())
        gate.set()
        await asyncio.gather(t1, t2)

        assert max_in_flight == 1, "el lock debe serializar las escrituras a Parquet"

    asyncio.run(run())


def test_write_parquet_recovery_sidecar_when_existing_corrupt() -> None:
    """Si el Parquet existente está corrupto, NO se sobreescribe — se usa sidecar."""
    # Use a real tmp dir for the depth data
    with tempfile.TemporaryDirectory() as tmpdir:
        depth_dir = os.path.join(tmpdir, "btcusdt", "depth_snapshots")
        os.makedirs(depth_dir, exist_ok=True)

        rec = DepthHFRecorder(data_dir=tmpdir, symbol="btcusdt")

        # Create a corrupt existing parquet file
        date_str = "2026-01-15"
        corrupt_path = os.path.join(depth_dir, f"{date_str}.parquet")
        with open(corrupt_path, "wb") as f:
            f.write(b"garbage not parquet")

        # New rows to write — timestamp must map to 2026-01-15 UTC
        # 2026-01-15T12:00:00Z in ms = 1768478400000
        new_rows = [
            {
                "timestamp": 1768478400000,
                "mark_price": 50000.0,
                **{f"bid_price_{i}": 0.0 for i in range(20)},
                **{f"bid_qty_{i}": 0.0 for i in range(20)},
                **{f"ask_price_{i}": 0.0 for i in range(20)},
                **{f"ask_qty_{i}": 0.0 for i in range(20)},
            }
        ]

        rec._write_parquet(new_rows)

        # The corrupt file must NOT have been overwritten
        assert os.path.exists(corrupt_path)
        with open(corrupt_path, "rb") as f:
            assert f.read() == b"garbage not parquet", (
                "El Parquet corrupto original fue sobreescrito — viola data safety"
            )

        # A sidecar file must exist with the new data
        sidecars = [
            f for f in os.listdir(depth_dir)
            if f.startswith(f"{date_str}.recovery_") and f.endswith(".parquet")
        ]
        assert len(sidecars) == 1, (
            f"Se esperaba 1 archivo sidecar de recuperación, encontrados: {sidecars}"
        )

        # The sidecar must be readable and contain the new rows
        sidecar_path = os.path.join(depth_dir, sidecars[0])
        recovered = pd.read_parquet(sidecar_path)
        assert len(recovered) == 1
        assert recovered.iloc[0]["mark_price"] == 50000.0


def test_recovery_sidecar_uses_nanosecond_resolution() -> None:
    """Sidecar names use time_ns() so two flushes in the same second don't collide."""
    with tempfile.TemporaryDirectory() as tmpdir:
        depth_dir = os.path.join(tmpdir, "btcusdt", "depth_snapshots")
        os.makedirs(depth_dir, exist_ok=True)

        rec = DepthHFRecorder(data_dir=tmpdir, symbol="btcusdt")

        date_str = "2026-06-15"
        corrupt_path = os.path.join(depth_dir, f"{date_str}.parquet")
        with open(corrupt_path, "wb") as f:
            f.write(b"garbage")

        # 2026-06-15T12:00:00Z = 1781524800000 ms
        ts_ms = 1781524800000
        def make_row(price: float) -> dict:
            return {
                "timestamp": ts_ms,
                "mark_price": price,
                **{f"bid_price_{i}": 0.0 for i in range(20)},
                **{f"bid_qty_{i}": 0.0 for i in range(20)},
                **{f"ask_price_{i}": 0.0 for i in range(20)},
                **{f"ask_qty_{i}": 0.0 for i in range(20)},
            }

        # First flush creates sidecar A
        rec._write_parquet([make_row(50000.0)])
        # Second flush creates sidecar B (different nanos, no collision)
        rec._write_parquet([make_row(51000.0)])

        sidecars = sorted([
            f for f in os.listdir(depth_dir)
            if f.startswith(f"{date_str}.recovery_") and f.endswith(".parquet")
        ])
        assert len(sidecars) == 2, (
            f"Se esperaban 2 sidecars distintos, encontrados: {sidecars}"
        )
        # Verify each sidecar name contains a nano-resolution timestamp (> 10 digits)
        for sc in sidecars:
            match = re.search(r"recovery_(\d+)", sc)
            assert match, f"Sidecar {sc} no contiene timestamp numerico"
            ts_val = int(match.group(1))
            assert ts_val > 10_000_000_000_000_000, (
                f"Timestamp en {sc} parece de resolucion de segundos ({ts_val}), "
                f"se esperaba nanosegundos (> 1e16)"
            )


def test_stop_waits_for_inflight_executor_flush_before_final_flush(tmp_path) -> None:
    """stop() must join the active executor write before doing the final flush."""

    async def run() -> None:
        rec = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
        rec._running = True
        rec._recording_since = rec._recording_since
        rec._buffer = [{"timestamp": 1, "mark_price": 100.0}]

        started = threading.Event()
        allow_finish = threading.Event()
        calls: list[list[int]] = []
        in_flight = 0
        max_in_flight = 0

        def fake_write(rows: list[dict]) -> None:
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            calls.append([row["timestamp"] for row in rows])
            if len(calls) == 1:
                started.set()
                allow_finish.wait(timeout=2)
            time.sleep(0.02)
            in_flight -= 1

        rec._write_parquet = fake_write  # type: ignore[method-assign]

        rec._flush_task = asyncio.create_task(rec._flush_async())
        while not started.is_set():
            await asyncio.sleep(0.01)

        rec._buffer.append({"timestamp": 2, "mark_price": 200.0})
        stop_task = asyncio.create_task(rec.stop())
        await asyncio.sleep(0.05)
        allow_finish.set()
        await stop_task

        assert calls == [[1], [2]]
        assert max_in_flight == 1, "stop() no debe disparar un segundo write concurrente"
        assert rec._buffer == []

    asyncio.run(run())


def test_stop_waits_for_cancelled_executor_flush_before_final_flush(tmp_path) -> None:
    """Cancelling the flush task must not let stop() race a still-running executor write."""

    async def run() -> None:
        rec = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
        rec._running = True
        rec._buffer = [{"timestamp": 1, "mark_price": 100.0}]

        started = threading.Event()
        allow_finish = threading.Event()
        calls: list[list[int]] = []
        in_flight = 0
        max_in_flight = 0

        def fake_write(rows: list[dict]) -> None:
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            calls.append([row["timestamp"] for row in rows])
            if len(calls) == 1:
                started.set()
                allow_finish.wait(timeout=2)
            time.sleep(0.02)
            in_flight -= 1

        rec._write_parquet = fake_write  # type: ignore[method-assign]

        rec._flush_task = asyncio.create_task(rec._flush_async())
        while not started.is_set():
            await asyncio.sleep(0.01)

        rec._flush_task.cancel()
        await asyncio.sleep(0)
        rec._buffer.append({"timestamp": 2, "mark_price": 200.0})

        stop_task = asyncio.create_task(rec.stop())
        await asyncio.sleep(0.05)
        allow_finish.set()
        await stop_task

        assert calls == [[1], [2]]
        assert max_in_flight == 1, "stop() no debe correr un segundo executor write concurrente"
        assert rec._buffer == []

    asyncio.run(run())


def test_stop_reports_final_flush_failure_and_keeps_writer_marker(tmp_path) -> None:
    """A failed final flush must stay visible and keep the writer marker in place."""

    async def run() -> None:
        rec = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
        await rec.start()
        rec._buffer = [{"timestamp": 1, "mark_price": 100.0}]

        def boom(_rows: list[dict]) -> None:
            raise RuntimeError("disk full")

        rec._write_parquet = boom  # type: ignore[method-assign]

        result = await rec.stop()

        assert result["status"] == "stop_failed"
        assert result["reason"] == "final_flush_failed"
        assert "disk full" in result["error"]
        assert result["buffered_snapshots"] == 1
        assert result["dirty_buffer"] is True
        assert result["pending_buffer_count"] == 1
        assert os.path.exists(rec._writer_marker_path), "failed stop must preserve .writer_lock"
        assert rec._buffer == [{"timestamp": 1, "mark_price": 100.0}]

        status = rec.get_status()
        assert status["status"] == "stop_failed"
        assert status["stop_failed"] is True
        assert status["dirty_buffer"] is True
        assert status["pending_buffer_count"] == 1
        assert status["writer_lock"] is True

    asyncio.run(run())


def test_stop_retries_failed_final_flush_until_buffer_persists_cleanly(tmp_path) -> None:
    """A failed final stop must stay retryable until the dirty buffer is flushed safely."""

    async def run() -> None:
        rec = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
        await rec.start()
        rec._buffer = [{"timestamp": 1, "mark_price": 100.0}]
        calls = {"count": 0}

        def flaky(rows: list[dict]) -> None:
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("disk full")

        rec._write_parquet = flaky  # type: ignore[method-assign]

        first = await rec.stop()
        assert first["status"] == "stop_failed"
        assert rec._running is False
        assert os.path.exists(rec._writer_marker_path)

        second = await rec.stop()

        assert second["status"] == "stopped"
        assert calls["count"] == 2
        assert rec._buffer == []
        assert not os.path.exists(rec._writer_marker_path)
        status = rec.get_status()
        assert status["status"] == "stopped"
        assert status["stop_failed"] is False
        assert status["dirty_buffer"] is False
        assert status["pending_buffer_count"] == 0

    asyncio.run(run())


def test_start_preserves_fresh_partial_writer_marker(tmp_path) -> None:
    """A fresh partial marker may belong to a live writer and must not be deleted."""
    rec = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
    os.makedirs(rec._depth_dir, exist_ok=True)

    marker_path = rec._writer_marker_path
    with open(marker_path, "w", encoding="utf-8") as fh:
        fh.write("")

    started = asyncio.run(rec.start())

    assert started is False
    assert os.path.exists(marker_path), "fresh partial .writer_lock must be preserved"


def test_start_preserves_fresh_non_dict_writer_marker(tmp_path) -> None:
    """Fresh valid-JSON markers with the wrong shape must be preserved."""
    rec = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
    os.makedirs(rec._depth_dir, exist_ok=True)

    marker_path = rec._writer_marker_path
    with open(marker_path, "w", encoding="utf-8") as fh:
        fh.write('["not", "metadata"]')

    started = asyncio.run(rec.start())

    assert started is False
    assert os.path.exists(marker_path), "fresh non-dict .writer_lock must be preserved"


def test_start_cleans_stale_non_int_pid_writer_marker(tmp_path, monkeypatch) -> None:
    """Stale malformed markers with non-int pid should be replaced safely."""
    rec = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
    os.makedirs(rec._depth_dir, exist_ok=True)

    marker_path = rec._writer_marker_path
    with open(marker_path, "w", encoding="utf-8") as fh:
        fh.write('{"pid": "oops", "started_at": "2026-06-27T00:00:00+00:00"}')

    monkeypatch.setattr(
        "backend.recorder.depth_hf_recorder.time.time",
        lambda: os.path.getmtime(marker_path) + 10.0,
    )

    started = asyncio.run(rec.start())

    assert started is True
    with open(marker_path, encoding="utf-8") as fh:
        metadata = __import__("json").load(fh)
    assert metadata["pid"] == os.getpid()
    asyncio.run(rec.stop())


def test_release_writer_marker_keeps_foreign_owner_file(tmp_path) -> None:
    """Orderly stop must not delete another process' writer marker."""
    rec = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
    os.makedirs(rec._depth_dir, exist_ok=True)

    marker_path = rec._writer_marker_path
    with open(marker_path, "w", encoding="utf-8") as fh:
        fh.write('{"pid": 999999, "started_at": "2026-06-27T00:00:00+00:00"}')

    rec._release_writer_marker()

    assert os.path.exists(marker_path), "solo el proceso dueño debe remover .writer_lock"


def test_get_data_info_excludes_recovery_sidecars_from_canonical_totals(tmp_path) -> None:
    """Recorder canonical counts/ranges must ignore recovery sidecars."""
    rec = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
    os.makedirs(rec._depth_dir, exist_ok=True)

    pd.DataFrame({"timestamp": [1], "mark_price": [100.0]}).to_parquet(
        os.path.join(rec._depth_dir, "2026-06-27.parquet"), index=False
    )
    pd.DataFrame({"timestamp": [2], "mark_price": [101.0]}).to_parquet(
        os.path.join(rec._depth_dir, "2026-06-26.recovery_1.parquet"), index=False
    )

    info = rec.get_data_info()
    status = rec.get_status()

    assert info["total_days"] == 1
    assert info["date_range"] == {"from": "2026-06-27", "to": "2026-06-27"}
    assert [file_info["date"] for file_info in info["files"]] == ["2026-06-27"]
    assert status["recovery_sidecars_count"] == 1
    assert status["recovery_sidecars"][0]["path"] == "2026-06-26.recovery_1.parquet"


def test_delete_before_preserves_recovery_sidecars(tmp_path) -> None:
    """Automatic deletion must skip recovery sidecars entirely."""
    rec = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
    os.makedirs(rec._depth_dir, exist_ok=True)

    canonical_path = os.path.join(rec._depth_dir, "2026-06-27.parquet")
    sidecar_path = os.path.join(rec._depth_dir, "2026-06-27.recovery_1.parquet")
    pd.DataFrame({"timestamp": [1], "mark_price": [100.0]}).to_parquet(
        canonical_path, index=False
    )
    pd.DataFrame({"timestamp": [2], "mark_price": [101.0]}).to_parquet(
        sidecar_path, index=False
    )

    result = asyncio.run(rec.delete_before("2026-06-28"))

    assert result["deleted_files"] == 1
    assert result["remaining_files"] == 0
    assert not os.path.exists(canonical_path)
    assert os.path.exists(sidecar_path)
