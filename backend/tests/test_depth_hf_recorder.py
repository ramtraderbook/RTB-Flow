"""Regresiones del DepthHFRecorder: write-then-clear y lock entre flushes."""
from __future__ import annotations

import asyncio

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
