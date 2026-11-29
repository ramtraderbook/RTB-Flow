"""Tests del LiquidationRecorder: grabación, flush, DataLoader y gate de indicadores."""
from __future__ import annotations

import asyncio
import os
import tempfile

import pandas as pd
import pytest

from backend.recorder.liquidation_recorder import LiquidationRecorder
from backend.backtest.data_loader import DataLoader
from backend.backtest.indicator_availability import check_indicators_available


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _make_liq(ts_ms: int, price: float, qty: float, side: str = "SELL") -> dict:
    """Construye un evento de liquidación con el formato de parse_force_order()."""
    return {
        "timestamp": ts_ms,
        "price": price,
        "quantity": qty,
        "side": side,
    }


# ── Tests del recorder ────────────────────────────────────────────────────────

def test_on_liquidation_accumula_buffer() -> None:
    """on_liquidation debe agregar registros al buffer interno."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = LiquidationRecorder(data_dir=tmpdir, symbol="btcusdt")
        rec._running = True  # simular estado activo sin pasar por start()

        rec.on_liquidation(_make_liq(1_700_000_000_000, 50000.0, 0.1, "SELL"))
        rec.on_liquidation(_make_liq(1_700_000_001_000, 50100.0, 0.05, "BUY"))

        assert len(rec._buffer) == 2
        assert rec._session_count == 2


def test_on_liquidation_ignora_cuando_inactivo() -> None:
    """on_liquidation NO debe agregar registros cuando _running=False."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = LiquidationRecorder(data_dir=tmpdir, symbol="btcusdt")
        # _running=False es el estado por defecto antes de start()

        rec.on_liquidation(_make_liq(1_700_000_000_000, 50000.0, 0.1))

        assert len(rec._buffer) == 0
        assert rec.session_count == 0


def test_on_liquidation_ignora_precio_cero() -> None:
    """Registros con price=0 o qty=0 deben ignorarse silenciosamente."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = LiquidationRecorder(data_dir=tmpdir, symbol="btcusdt")
        rec._running = True

        rec.on_liquidation({"timestamp": 1_700_000_000_000, "price": 0.0, "quantity": 0.1, "side": "SELL"})
        rec.on_liquidation({"timestamp": 1_700_000_000_000, "price": 50000.0, "quantity": 0.0, "side": "SELL"})

        assert len(rec._buffer) == 0


def test_flush_preserva_buffer_cuando_escritura_falla() -> None:
    """Si _write_parquet falla, el buffer NO debe limpiarse."""

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = LiquidationRecorder(data_dir=tmpdir)
            rec._buffer = [
                {"timestamp": 1_700_000_000_000, "price": 50000.0, "quantity": 0.1, "side": "SELL"},
                {"timestamp": 1_700_000_001_000, "price": 50100.0, "quantity": 0.05, "side": "BUY"},
            ]

            def boom(_rows: list[dict]) -> None:
                raise RuntimeError("disco lleno")

            rec._write_parquet = boom  # type: ignore[method-assign]
            await rec._flush_async()

            assert len(rec._buffer) == 2, "buffer debe conservar filas si la escritura falla"

    asyncio.run(run())


@pytest.mark.parametrize("running", [True, False])
def test_shutdown_reports_failed_final_flush(tmp_path, running) -> None:
    async def run() -> None:
        rec = LiquidationRecorder(data_dir=str(tmp_path))
        rec._running = running
        rec._buffer = [_make_liq(1_700_000_000_000, 50000.0, 0.1)]

        def boom(_rows):
            raise OSError("disk full")

        rec._write_parquet = boom
        with pytest.raises(RuntimeError, match="final flush failed"):
            await rec.shutdown()
        assert len(rec._buffer) == 1

    asyncio.run(run())


def test_flush_conserva_filas_nuevas_durante_escritura() -> None:
    """Las filas que llegan DURANTE el flush no se pierden."""

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = LiquidationRecorder(data_dir=tmpdir)
            rec._buffer = [
                {"timestamp": 1_700_000_000_000, "price": 50000.0, "quantity": 0.1, "side": "SELL"},
            ]

            def fake_write(rows: list[dict]) -> None:
                # Simular que llega una fila nueva mientras "escribimos"
                rec._buffer.append(
                    {"timestamp": 1_700_000_002_000, "price": 50200.0, "quantity": 0.2, "side": "BUY"}
                )

            rec._write_parquet = fake_write  # type: ignore[method-assign]
            await rec._flush_async()

            # La fila original se descartó (escrita), la nueva persiste
            assert len(rec._buffer) == 1
            assert rec._buffer[0]["timestamp"] == 1_700_000_002_000

    asyncio.run(run())


def test_write_parquet_crea_archivo_diario() -> None:
    """_write_parquet debe crear un Parquet por día UTC con las columnas correctas."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = LiquidationRecorder(data_dir=tmpdir, symbol="btcusdt")

        # Timestamp: 2025-01-15 12:00:00 UTC
        ts_ms = 1_736_938_800_000
        rows = [
            {"timestamp": ts_ms, "price": 50000.0, "quantity": 0.1, "side": "SELL"},
            {"timestamp": ts_ms + 1000, "price": 50100.0, "quantity": 0.05, "side": "BUY"},
        ]
        rec._write_parquet(rows)

        path = os.path.join(tmpdir, "btcusdt", "liquidations", "2025-01-15.parquet")
        assert os.path.exists(path), f"Parquet no creado en {path}"

        df = pd.read_parquet(path)
        assert list(df.columns) == ["timestamp", "price", "quantity", "side"]
        assert len(df) == 2
        assert df["timestamp"].dtype.name == "int64"
        assert df["price"].dtype.name == "float64"
        assert df["quantity"].dtype.name == "float64"


def test_write_parquet_append_idempotente() -> None:
    """Escribir las mismas filas dos veces no duplica registros (dedup por timestamp+side+quantity)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        rec = LiquidationRecorder(data_dir=tmpdir, symbol="btcusdt")
        ts_ms = 1_736_938_800_000
        rows = [{"timestamp": ts_ms, "price": 50000.0, "quantity": 0.1, "side": "SELL"}]

        rec._write_parquet(rows)
        rec._write_parquet(rows)  # segunda escritura idéntica

        path = os.path.join(tmpdir, "btcusdt", "liquidations", "2025-01-15.parquet")
        df = pd.read_parquet(path)
        assert len(df) == 1, "no debe haber filas duplicadas"


def test_start_stop() -> None:
    """start() activa _running; stop() lo desactiva y flushea."""

    async def run() -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            rec = LiquidationRecorder(data_dir=tmpdir, symbol="btcusdt")
            assert not rec.is_running

            ok = await rec.start()
            assert ok
            assert rec.is_running

            # Segunda llamada a start() debe retornar False
            ok2 = await rec.start()
            assert not ok2

            summary = await rec.stop()
            assert summary["status"] == "stopped"
            assert not rec.is_running

    asyncio.run(run())


# ── Tests del DataLoader ───────────────────────────────────────────────────────

def _create_liquidation_parquet(tmpdir: str, date_str: str, rows: list[dict]) -> None:
    """Crea un Parquet de liquidaciones de prueba."""
    liq_dir = os.path.join(tmpdir, "btcusdt", "liquidations")
    os.makedirs(liq_dir, exist_ok=True)
    df = pd.DataFrame(rows, columns=["timestamp", "price", "quantity", "side"])
    df["timestamp"] = df["timestamp"].astype("int64")
    df["price"] = df["price"].astype("float64")
    df["quantity"] = df["quantity"].astype("float64")
    df.to_parquet(os.path.join(liq_dir, f"{date_str}.parquet"), index=False)


def test_data_loader_load_liquidations_retorna_df() -> None:
    """load_liquidations() debe retornar un DataFrame con las columnas correctas."""
    with tempfile.TemporaryDirectory() as tmpdir:
        ts_ms = 1_736_938_800_000  # 2025-01-15
        _create_liquidation_parquet(tmpdir, "2025-01-15", [
            {"timestamp": ts_ms, "price": 50000.0, "quantity": 0.1, "side": "SELL"},
            {"timestamp": ts_ms + 500, "price": 50050.0, "quantity": 0.2, "side": "BUY"},
        ])

        loader = DataLoader(data_dir=tmpdir)
        df = loader.load_liquidations("2025-01-15", "2025-01-15", symbol="btcusdt")

        assert not df.empty
        assert "timestamp" in df.columns
        assert "price" in df.columns
        assert "side" in df.columns
        assert len(df) == 2


def test_data_loader_load_liquidations_retorna_vacio_sin_datos() -> None:
    """load_liquidations() sin archivos debe retornar DataFrame vacío (no excepción)."""
    with tempfile.TemporaryDirectory() as tmpdir:
        loader = DataLoader(data_dir=tmpdir)
        df = loader.load_liquidations("2025-01-15", "2025-01-16", symbol="btcusdt")
        assert df.empty


def test_data_loader_has_liquidations_true() -> None:
    """has_liquidations() debe retornar True cuando existe al menos un Parquet en el rango."""
    with tempfile.TemporaryDirectory() as tmpdir:
        _create_liquidation_parquet(tmpdir, "2025-01-15", [
            {"timestamp": 1_736_938_800_000, "price": 50000.0, "quantity": 0.1, "side": "SELL"}
        ])

        loader = DataLoader(data_dir=tmpdir)
        assert loader.has_liquidations("2025-01-14", "2025-01-16", symbol="btcusdt")


def test_data_loader_has_liquidations_false() -> None:
    """has_liquidations() debe retornar False cuando no hay archivos en el rango."""
    with tempfile.TemporaryDirectory() as tmpdir:
        loader = DataLoader(data_dir=tmpdir)
        assert not loader.has_liquidations("2025-01-14", "2025-01-16", symbol="btcusdt")


def test_data_loader_iter_liquidations_by_day() -> None:
    """iter_liquidations_by_day() debe generar un DataFrame por día."""
    with tempfile.TemporaryDirectory() as tmpdir:
        ts1 = 1_736_938_800_000  # 2025-01-15
        ts2 = 1_737_025_200_000  # 2025-01-16
        _create_liquidation_parquet(tmpdir, "2025-01-15", [
            {"timestamp": ts1, "price": 50000.0, "quantity": 0.1, "side": "SELL"},
        ])
        _create_liquidation_parquet(tmpdir, "2025-01-16", [
            {"timestamp": ts2, "price": 51000.0, "quantity": 0.15, "side": "BUY"},
        ])

        loader = DataLoader(data_dir=tmpdir)
        days = list(loader.iter_liquidations_by_day("2025-01-15", "2025-01-16", symbol="btcusdt"))

        assert len(days) == 2
        dates = [d for d, _ in days]
        assert "2025-01-15" in dates
        assert "2025-01-16" in dates


# ── Tests del gate de indicadores ─────────────────────────────────────────────

def test_gate_bloquea_liq_sin_datos_liquidacion() -> None:
    """check_indicators_available debe marcar liq_* como no computable sin datos."""
    refs = {
        "orderflow": {"liq_total_volume_5m", "liq_signal_5m"},
    }
    offenders = check_indicators_available(refs, has_liquidation_data=False)
    assert len(offenders) == 2
    for off in offenders:
        assert off.startswith("orderflow.liq_")


def test_gate_permite_liq_con_datos_liquidacion() -> None:
    """check_indicators_available debe permitir liq_* cuando hay datos grabados."""
    refs = {
        "orderflow": {"liq_total_volume_5m", "liq_signal_5m"},
    }
    offenders = check_indicators_available(refs, has_liquidation_data=True)
    assert offenders == [], f"No debería haber offenders con datos de liquidaciones: {offenders}"


def test_gate_sigue_bloqueando_otros_trade_only_con_liq() -> None:
    """El flag has_liquidation_data no debe desbloquear indicadores que no son liq_*."""
    refs = {
        "orderflow": {"sweep_detected", "liq_signal_5m"},
    }
    offenders = check_indicators_available(refs, has_liquidation_data=True)
    # sweep_detected sigue siendo trade-only aunque haya liq data
    assert any("sweep_detected" in o for o in offenders)
    # liq_signal_5m ya NO es trade-only con has_liquidation_data=True
    assert not any("liq_signal_5m" in o for o in offenders)
