"""klines_1d tests — Phase A (hard gate for B/C/D).

Tests:
A.1a  test_aggregation_basic     — simple 3-day OHLCV aggregation
A.1b  test_i8_boundary           — I-8: day exactly at boundary excluded
A.1c  test_empty_dir             — missing dir → empty list
A.1d  test_sort_order            — output is ascending by timestamp
A.2   test_real_data_structure   — real data_dir: first 5 rows have expected keys
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pandas as pd
import pytest

from backend_nautilus.data.klines_1d import aggregate_klines_1d
from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

# test_real_data_structure needs a REAL klines_1m parquet file, not just an
# existing `data/` directory — MASTER_DATA.is_dir() alone is a false-positive
# on a checkout where data/ exists but is empty of historical data (see
# CLAUDE.md "Datos descargados"). resolve_data_dir() prefers local data/ and
# falls back to the committed CI fixture (single day: 2026-03-09), raising
# only when neither candidate has the required file — guard that into a
# clean skip instead of a false "master data available" pass.
_REQUIRED_KLINES_FILES = ("btcusdt/klines_1m/2026-03-09.parquet",)
try:
    MASTER_DATA = resolve_data_dir(_REQUIRED_KLINES_FILES)
    _MASTER_DATA_AVAILABLE = True
except FileNotFoundError:
    MASTER_DATA = Path(str(Path(__file__).resolve().parents[2] / "data"))
    _MASTER_DATA_AVAILABLE = False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_parquet(tmp_dir: Path, rows: list[dict]) -> Path:
    """Write a single klines_1m parquet file to tmp_dir/btcusdt/klines_1m/."""
    klines_dir = tmp_dir / "btcusdt" / "klines_1m"
    klines_dir.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(rows)
    fpath = klines_dir / "test.parquet"
    df.to_parquet(fpath, index=False)
    return fpath


# ---------------------------------------------------------------------------
# A.1a — basic 3-day aggregation
# ---------------------------------------------------------------------------

def test_aggregation_basic(tmp_path: Path) -> None:
    """Aggregate 3 rows from 3 different UTC days. Volume sums, OHLCV correct."""
    # Day 0: 2020-01-01 00:00:00 UTC = 1577836800000
    d0 = 1577836800000
    # Day 1: d0 + 86_400_000
    d1 = d0 + 86_400_000
    # Day 2: d0 + 2 * 86_400_000
    d2 = d0 + 2 * 86_400_000

    rows = [
        # Day 0: 3 bars (verify open=first, high=max, low=min, close=last, vol=sum)
        {"open_time": d0,           "open": 100.0, "high": 110.0, "low": 90.0,  "close": 105.0, "volume": 10.0, "taker_buy_volume": 6.0},
        {"open_time": d0 + 60_000,  "open": 105.0, "high": 115.0, "low": 95.0,  "close": 108.0, "volume": 5.0,  "taker_buy_volume": 3.0},
        {"open_time": d0 + 120_000, "open": 108.0, "high": 120.0, "low": 92.0,  "close": 112.0, "volume": 8.0,  "taker_buy_volume": 4.0},
        # Day 1: single bar
        {"open_time": d1,           "open": 112.0, "high": 118.0, "low": 100.0, "close": 116.0, "volume": 20.0, "taker_buy_volume": 12.0},
        # Day 2: 2 bars
        {"open_time": d2,           "open": 116.0, "high": 125.0, "low": 110.0, "close": 120.0, "volume": 15.0, "taker_buy_volume": 8.0},
        {"open_time": d2 + 60_000,  "open": 120.0, "high": 130.0, "low": 115.0, "close": 128.0, "volume": 10.0, "taker_buy_volume": 5.0},
    ]

    _make_parquet(tmp_path, rows)

    # replay_start_ms = day3 open = d2 + 86_400_000 → all 3 days included
    replay_start_ms = d2 + 86_400_000
    result = aggregate_klines_1d(tmp_path, replay_start_ms)

    assert len(result) == 3

    # Day 0
    r0 = result[0]
    assert r0["timestamp"] == d0
    assert r0["open"] == 100.0          # first bar
    assert r0["high"] == 120.0          # max of 110, 115, 120
    assert r0["low"] == 90.0            # min of 90, 95, 92
    assert r0["close"] == 112.0         # last bar close
    assert abs(r0["volume"] - 23.0) < 1e-9
    assert abs(r0["taker_buy_volume"] - 13.0) < 1e-9

    # Day 1
    r1 = result[1]
    assert r1["timestamp"] == d1
    assert r1["open"] == 112.0
    assert r1["high"] == 118.0
    assert r1["low"] == 100.0
    assert r1["close"] == 116.0

    # Day 2
    r2 = result[2]
    assert r2["timestamp"] == d2
    assert r2["open"] == 116.0          # first bar
    assert r2["high"] == 130.0          # max of 125, 130
    assert r2["low"] == 110.0           # min of 110, 115
    assert r2["close"] == 128.0         # last bar close
    assert abs(r2["volume"] - 25.0) < 1e-9


# ---------------------------------------------------------------------------
# A.1b — I-8 boundary: day close exactly at replay_start_ms is EXCLUDED
# ---------------------------------------------------------------------------

def test_i8_boundary(tmp_path: Path) -> None:
    """I-8: day_close_ms = (day_key+1)*86_400_000. Included iff close_ms <= replay_start_ms."""
    d0 = 1577836800000  # 2020-01-01 UTC

    rows = [
        {"open_time": d0, "open": 100.0, "high": 110.0, "low": 90.0, "close": 105.0, "volume": 10.0, "taker_buy_volume": 5.0},
    ]
    _make_parquet(tmp_path, rows)

    # replay_start_ms exactly at day1 open = d0 + 86_400_000
    # day_close_ms = d0 + 86_400_000 <= replay_start_ms → included
    replay_start_ms = d0 + 86_400_000
    result = aggregate_klines_1d(tmp_path, replay_start_ms)
    assert len(result) == 1, "Day should be included when close_ms == replay_start_ms"

    # If replay_start_ms = d0 + 86_400_000 - 1 → day_close_ms > replay_start_ms → excluded
    result_excl = aggregate_klines_1d(tmp_path, d0 + 86_400_000 - 1)
    assert len(result_excl) == 0, "Day should be excluded when close_ms > replay_start_ms"


# ---------------------------------------------------------------------------
# A.1c — missing data_dir returns empty list
# ---------------------------------------------------------------------------

def test_empty_dir(tmp_path: Path) -> None:
    """Missing or empty klines_1m dir returns []."""
    result = aggregate_klines_1d(tmp_path / "nonexistent", replay_start_ms=9_999_999_999_999)
    assert result == []


# ---------------------------------------------------------------------------
# A.1d — output sorted ascending by timestamp
# ---------------------------------------------------------------------------

def test_sort_order(tmp_path: Path) -> None:
    """Output is sorted ascending by timestamp regardless of parquet order."""
    d0 = 1577836800000
    d1 = d0 + 86_400_000
    d2 = d0 + 2 * 86_400_000

    # Write in reverse order
    rows = [
        {"open_time": d2, "open": 120.0, "high": 130.0, "low": 110.0, "close": 125.0, "volume": 5.0, "taker_buy_volume": 3.0},
        {"open_time": d1, "open": 110.0, "high": 120.0, "low": 100.0, "close": 115.0, "volume": 8.0, "taker_buy_volume": 4.0},
        {"open_time": d0, "open": 100.0, "high": 115.0, "low": 90.0,  "close": 110.0, "volume": 10.0, "taker_buy_volume": 5.0},
    ]
    _make_parquet(tmp_path, rows)

    result = aggregate_klines_1d(tmp_path, d2 + 86_400_000)
    ts_list = [r["timestamp"] for r in result]
    assert ts_list == sorted(ts_list), "Output must be sorted ascending"
    assert ts_list[0] == d0


# ---------------------------------------------------------------------------
# A.2 — real data: expected keys and non-empty
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not _MASTER_DATA_AVAILABLE, reason="Master klines data not available (no local data/ and no committed fixture)")
def test_real_data_structure() -> None:
    """Real data_dir: first rows have all expected keys, volumes > 0."""
    # replay_start_ms = a recent date — use all historical data
    replay_start_ms = 9_999_999_999_999

    result = aggregate_klines_1d(MASTER_DATA, replay_start_ms)
    assert len(result) > 0, "Expected real klines data"

    expected_keys = {"open", "high", "low", "close", "volume", "taker_buy_volume", "timestamp"}
    for row in result[:5]:
        assert set(row.keys()) == expected_keys, f"Missing keys in row: {row.keys()}"
        assert row["high"] >= row["low"], "high must be >= low"
        assert row["high"] >= row["open"]
        assert row["high"] >= row["close"]
        assert row["low"] <= row["open"]
        assert row["low"] <= row["close"]
        assert row["volume"] > 0
        assert row["timestamp"] % 86_400_000 == 0, "timestamp must be UTC day boundary"
