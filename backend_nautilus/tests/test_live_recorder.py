"""Unit tests for LiveTradeRecorder — T1 (RED → GREEN, SDD-3 PR2).

Tests:
  1. test_schema_columns_and_dtypes       — parquet has exact DataLoader-compatible schema
  2. test_timestamp_is_embedded_exchange_ts — timestamp = ts_event//1_000_000 (NOT wall-clock)
  3. test_is_buyer_maker_aggressor_seller  — SELLER maps to is_buyer_maker=True, BUYER=False
  4. test_utc_day_bucket                  — ticks spanning midnight split into two day files
  5. test_append_safety                   — two flushes → combined rows, monotone timestamp
  6. test_reconnect_dup_dropped_by_trade_id — same trade_id → one row; same values diff id → two rows

Run (must use .venv-nautilus):
    C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_live_recorder.py -v
"""
from __future__ import annotations

import os
from pathlib import Path

import pandas as pd
import pytest

from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TradeId
from nautilus_trader.model.objects import Price, Quantity

# RED: this import will fail with ImportError until T2 creates live_recorder.py
from backend_nautilus.live.live_recorder import LiveTradeRecorder
from backend_nautilus.backtest.data_loader import DataLoader

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

# 2026-06-10 08:00:00 UTC in nanoseconds
_BASE_TS_NS = 1_781_078_400_000_000_000


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_tick(
    ts_ns: int,
    price: float,
    qty: float,
    aggressor: AggressorSide,
    trade_id: str,
) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(f"{price:.1f}"),
        size=Quantity.from_str(f"{qty:.8f}"),
        aggressor_side=aggressor,
        trade_id=TradeId(trade_id),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def _make_recorder(tmp_path: Path, session_id: str = "test_session") -> LiveTradeRecorder:
    return LiveTradeRecorder(
        capture_root=str(tmp_path / "live_capture"),
        symbol="btcusdt",
        session_id=session_id,
        buffer_size=5000,
        periodic_flush_s=3600,  # suppress periodic flush during tests
    )


def _load_capture(tmp_path: Path, session_id: str, date: str) -> pd.DataFrame:
    data_dir = str(tmp_path / "live_capture" / session_id)
    loader = DataLoader(data_dir=data_dir)
    return loader.load_agg_trades(date, date)


# ---------------------------------------------------------------------------
# T1.1 — Schema columns and dtypes
# ---------------------------------------------------------------------------

def test_schema_columns_and_dtypes(tmp_path):
    """Parquet output has exactly the DataLoader-compatible columns and dtypes."""
    recorder = _make_recorder(tmp_path)

    ts_ns = _BASE_TS_NS  # 2026-06-10 08:00:00 UTC
    for i in range(5):
        tick = _make_tick(ts_ns + i * 1_000_000_000, 50000.0 + i, 0.1, AggressorSide.BUYER, f"T{i}")
        recorder._buffer_tick(tick)
    recorder.flush()

    df = _load_capture(tmp_path, "test_session", "2026-06-10")

    assert list(df.columns) == ["timestamp", "price", "quantity", "is_buyer_maker"], (
        f"Wrong columns: {list(df.columns)}"
    )
    assert df["timestamp"].dtype == "int64", f"timestamp dtype: {df['timestamp'].dtype}"
    assert df["price"].dtype == "float64", f"price dtype: {df['price'].dtype}"
    assert df["quantity"].dtype == "float64", f"quantity dtype: {df['quantity'].dtype}"
    assert df["is_buyer_maker"].dtype == bool, f"is_buyer_maker dtype: {df['is_buyer_maker'].dtype}"


# ---------------------------------------------------------------------------
# T1.2 — Embedded exchange timestamp
# ---------------------------------------------------------------------------

def test_timestamp_is_embedded_exchange_ts(tmp_path):
    """Stored timestamp = tick.ts_event // 1_000_000 (exchange ts), NOT wall-clock."""
    recorder = _make_recorder(tmp_path)

    ts_ns = _BASE_TS_NS + 12_345_678_000_000  # arbitrary embedded exchange ts
    expected_ms = ts_ns // 1_000_000

    tick = _make_tick(ts_ns, 50000.0, 0.1, AggressorSide.BUYER, "TX1")
    recorder._buffer_tick(tick)
    recorder.flush()

    df = _load_capture(tmp_path, "test_session", "2026-06-10")
    assert len(df) == 1
    stored_ms = int(df.iloc[0]["timestamp"])
    assert stored_ms == expected_ms, (
        f"timestamp mismatch: stored={stored_ms} expected={expected_ms}"
    )
    # The stored value must be ts_event//1_000_000, never wall-clock
    # (wall-clock would differ by thousands of ms from the synthetic ts_event)
    assert stored_ms == ts_ns // 1_000_000


# ---------------------------------------------------------------------------
# T1.3 — Aggressor-to-is_buyer_maker mapping
# ---------------------------------------------------------------------------

def test_is_buyer_maker_aggressor_seller(tmp_path):
    """SELLER aggressor → is_buyer_maker=True; BUYER aggressor → is_buyer_maker=False."""
    recorder = _make_recorder(tmp_path)

    ts_base = _BASE_TS_NS
    # SELLER tick → buyer_maker=True (maker was the buyer, aggressor is seller)
    recorder._buffer_tick(_make_tick(ts_base + 0, 50000.0, 0.1, AggressorSide.SELLER, "TS1"))
    # BUYER tick → buyer_maker=False (aggressor is buyer)
    recorder._buffer_tick(_make_tick(ts_base + 1_000_000_000, 50001.0, 0.1, AggressorSide.BUYER, "TB1"))
    recorder.flush()

    df = _load_capture(tmp_path, "test_session", "2026-06-10")
    df = df.sort_values("timestamp").reset_index(drop=True)

    assert bool(df.iloc[0]["is_buyer_maker"]) is True, "SELLER tick should have is_buyer_maker=True"
    assert bool(df.iloc[1]["is_buyer_maker"]) is False, "BUYER tick should have is_buyer_maker=False"


# ---------------------------------------------------------------------------
# T1.4 — UTC day bucketing across midnight
# ---------------------------------------------------------------------------

def test_utc_day_bucket(tmp_path):
    """Ticks spanning UTC midnight are split into two day-named parquet files."""
    recorder = _make_recorder(tmp_path)

    # 2026-06-10 23:59:00 UTC → belongs to 2026-06-10
    ts_day0_ns = 1_781_078_400_000_000_000 + (15 * 3600 + 59 * 60) * 1_000_000_000
    # 2026-06-11 00:01:00 UTC → belongs to 2026-06-11
    ts_day1_ns = ts_day0_ns + 2 * 60 * 1_000_000_000

    recorder._buffer_tick(_make_tick(ts_day0_ns, 50000.0, 0.1, AggressorSide.BUYER, "D0T1"))
    recorder._buffer_tick(_make_tick(ts_day1_ns, 50010.0, 0.1, AggressorSide.SELLER, "D1T1"))
    recorder.flush()

    capture_dir = str(tmp_path / "live_capture" / "test_session")
    loader = DataLoader(data_dir=capture_dir)

    # Each file must exist and contain exactly the rows for that UTC day
    df0 = loader.load_agg_trades("2026-06-10", "2026-06-10")
    df1 = loader.load_agg_trades("2026-06-11", "2026-06-11")

    assert len(df0) == 1, f"Expected 1 row for 2026-06-10, got {len(df0)}"
    assert len(df1) == 1, f"Expected 1 row for 2026-06-11, got {len(df1)}"

    # Verify correct day assignment by checking UTC date of stored timestamp
    from datetime import datetime, timezone
    ts0_utc = datetime.fromtimestamp(df0.iloc[0]["timestamp"] / 1000, tz=timezone.utc)
    ts1_utc = datetime.fromtimestamp(df1.iloc[0]["timestamp"] / 1000, tz=timezone.utc)
    assert ts0_utc.date().isoformat() == "2026-06-10"
    assert ts1_utc.date().isoformat() == "2026-06-11"


# ---------------------------------------------------------------------------
# T1.5 — Append safety
# ---------------------------------------------------------------------------

def test_append_safety(tmp_path):
    """Two flush calls within the same day produce a combined file, monotone timestamp."""
    recorder = _make_recorder(tmp_path)

    ts_base = _BASE_TS_NS

    # Flush 1: 3 ticks
    for i in range(3):
        recorder._buffer_tick(
            _make_tick(ts_base + i * 1_000_000_000, 50000.0 + i, 0.1, AggressorSide.BUYER, f"A{i}")
        )
    recorder.flush()

    # Flush 2: 3 more ticks (later timestamps)
    for i in range(3, 6):
        recorder._buffer_tick(
            _make_tick(ts_base + i * 1_000_000_000, 50000.0 + i, 0.1, AggressorSide.BUYER, f"A{i}")
        )
    recorder.flush()

    df = _load_capture(tmp_path, "test_session", "2026-06-10")

    assert len(df) == 6, f"Expected 6 rows after two flushes, got {len(df)}"
    # Timestamps must be monotonically non-decreasing
    ts_values = list(df["timestamp"])
    assert ts_values == sorted(ts_values), f"Timestamps not sorted: {ts_values}"


# ---------------------------------------------------------------------------
# T1.6 — Reconnect dedup by trade_id (NOT value columns)
# ---------------------------------------------------------------------------

def test_reconnect_dup_dropped_by_trade_id(tmp_path):
    """Exact trade_id duplicate → one row. Same values but different trade_ids → two rows."""
    recorder = _make_recorder(tmp_path)

    ts_ns = _BASE_TS_NS

    # First occurrence of trade_id "DUP1"
    recorder._buffer_tick(_make_tick(ts_ns, 50000.0, 0.1, AggressorSide.BUYER, "DUP1"))
    # Reconnect re-delivery of the exact same trade_id → must be dropped
    recorder._buffer_tick(_make_tick(ts_ns, 50000.0, 0.1, AggressorSide.BUYER, "DUP1"))

    # Two ticks with identical (ts, price, qty, side) but DIFFERENT trade_ids → both kept
    ts2_ns = ts_ns + 2_000_000_000
    recorder._buffer_tick(_make_tick(ts2_ns, 50000.0, 0.1, AggressorSide.SELLER, "SAME_VAL_A"))
    recorder._buffer_tick(_make_tick(ts2_ns, 50000.0, 0.1, AggressorSide.SELLER, "SAME_VAL_B"))

    recorder.flush()

    df = _load_capture(tmp_path, "test_session", "2026-06-10")

    # DUP1 appears once; SAME_VAL_A and SAME_VAL_B both appear → 3 total
    assert len(df) == 3, (
        f"Expected 3 rows (1 deduped DUP1 + 2 same-value different-id), got {len(df)}"
    )
