"""Generic klines aggregation tests — Phase A gate for B and C.

Tests:
A.1  test_aggregation_1h       — 1h OHLCV aggregation from 60×1m rows
A.2  test_aggregation_5m       — 5m OHLCV aggregation from 5×1m rows
A.3  test_i8_boundary_straddle — bucket straddling replay_start excluded
A.4  test_partial_bucket       — last partial bucket excluded
A.5  test_sort_order           — output sorted ascending by timestamp
A.6  test_empty_dir            — missing dir returns []
A.7  test_klines_1d_untouched  — import klines_1d still works (zero-edit promise)
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from backend_nautilus.data.klines import (
    aggregate_klines,
    aggregate_klines_1h,
    aggregate_klines_5m,
)
from backend_nautilus.data.klines_1d import aggregate_klines_1d


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_parquet(tmp_dir: Path, rows: list[dict]) -> None:
    """Write klines_1m parquet rows to tmp_dir/btcusdt/klines_1m/test.parquet."""
    klines_dir = tmp_dir / "btcusdt" / "klines_1m"
    klines_dir.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(rows)
    df.to_parquet(klines_dir / "test.parquet", index=False)


def _1m_rows(start_ms: int, count: int, base_price: float = 100.0) -> list[dict]:
    """Generate count synthetic 1m rows starting from start_ms."""
    rows = []
    for i in range(count):
        ts = start_ms + i * 60_000
        rows.append({
            "open_time": ts,
            "open": base_price + i,
            "high": base_price + i + 2,
            "low": base_price + i - 1,
            "close": base_price + i + 1,
            "volume": float(i + 1),
            "taker_buy_volume": float(i + 1) * 0.5,
        })
    return rows


# ---------------------------------------------------------------------------
# A.1 — 1h aggregation: 60 × 1m rows → 1 bucket
# ---------------------------------------------------------------------------

def test_aggregation_1h(tmp_path: Path) -> None:
    """60 consecutive 1m bars → 1 hour bucket with correct OHLCV."""
    # 2026-01-01 00:00:00 UTC
    start_ms = 1_767_225_600_000
    rows = _1m_rows(start_ms, 60)

    _make_parquet(tmp_path, rows)

    # replay_start_ms = start_ms + 3_600_000 → bucket fully closed
    replay_start_ms = start_ms + 3_600_000
    result = aggregate_klines_1h(tmp_path, replay_start_ms)

    assert len(result) == 1, f"Expected 1 hourly bucket, got {len(result)}"
    r = result[0]

    assert r["timestamp"] == start_ms  # bucket_key * 3_600_000
    assert r["open"] == rows[0]["open"]     # first bar
    assert r["high"] == max(x["high"] for x in rows)  # max
    assert r["low"] == min(x["low"] for x in rows)    # min
    assert r["close"] == rows[-1]["close"]             # last bar
    assert abs(r["volume"] - sum(x["volume"] for x in rows)) < 1e-9
    assert abs(r["taker_buy_volume"] - sum(x["taker_buy_volume"] for x in rows)) < 1e-9
    assert set(r.keys()) == {"open", "high", "low", "close", "volume", "taker_buy_volume", "timestamp"}


# ---------------------------------------------------------------------------
# A.2 — 5m aggregation: 5 × 1m rows → 1 bucket
# ---------------------------------------------------------------------------

def test_aggregation_5m(tmp_path: Path) -> None:
    """5 consecutive 1m bars → 1 five-minute bucket with correct OHLCV."""
    # 2026-01-01 00:00:00 UTC
    start_ms = 1_767_225_600_000
    rows = _1m_rows(start_ms, 5)

    _make_parquet(tmp_path, rows)

    # replay_start_ms = start_ms + 300_000 → bucket fully closed
    replay_start_ms = start_ms + 300_000
    result = aggregate_klines_5m(tmp_path, replay_start_ms)

    assert len(result) == 1, f"Expected 1 five-minute bucket, got {len(result)}"
    r = result[0]

    assert r["timestamp"] == start_ms
    assert r["open"] == rows[0]["open"]
    assert r["high"] == max(x["high"] for x in rows)
    assert r["low"] == min(x["low"] for x in rows)
    assert r["close"] == rows[-1]["close"]
    assert abs(r["volume"] - sum(x["volume"] for x in rows)) < 1e-9


# ---------------------------------------------------------------------------
# A.3 — I-8: bucket straddling replay_start_ms excluded
# ---------------------------------------------------------------------------

def test_i8_boundary_straddle(tmp_path: Path) -> None:
    """Bucket that straddles replay_start_ms must be EXCLUDED.

    Bucket 0: [0h, 1h) → close_ms = 3_600_000 → included if replay_start >= 3_600_000
    Bucket 1: [1h, 2h) → close_ms = 7_200_000 → excluded if replay_start = 3_600_000
    """
    # Bucket 0 (hour 0)
    b0_start = 1_767_225_600_000  # 2026-01-01 00:00 UTC
    # Bucket 1 (hour 1) — first row at 1h mark
    b1_start = b0_start + 3_600_000

    rows_b0 = _1m_rows(b0_start, 60)    # fills bucket 0
    rows_b1 = _1m_rows(b1_start, 30)    # partial fill of bucket 1 (30 of 60 minutes)

    _make_parquet(tmp_path, rows_b0 + rows_b1)

    # replay_start_ms exactly at b1_start → bucket 0 close_ms == replay_start → included
    # bucket 1 close_ms = b1_start + 3_600_000 > replay_start → excluded
    replay_start_ms = b1_start
    result = aggregate_klines_1h(tmp_path, replay_start_ms)

    assert len(result) == 1, f"Only bucket 0 should be included, got {len(result)}"
    assert result[0]["timestamp"] == b0_start


# ---------------------------------------------------------------------------
# A.4 — Partial bucket at the end excluded
# ---------------------------------------------------------------------------

def test_partial_bucket(tmp_path: Path) -> None:
    """Last bucket that hasn't closed before replay_start must be excluded."""
    # Hour 0 complete (60 bars), hour 1 only 10 bars (partial)
    b0_start = 1_767_225_600_000
    b1_start = b0_start + 3_600_000

    rows_b0 = _1m_rows(b0_start, 60)
    rows_b1 = _1m_rows(b1_start, 10)  # partial

    _make_parquet(tmp_path, rows_b0 + rows_b1)

    # replay_start = b1_start + 10 * 60_000 (mid-bucket 1)
    # bucket 1 close = b1_start + 3_600_000 > replay_start → excluded
    replay_start_ms = b1_start + 10 * 60_000
    result = aggregate_klines_1h(tmp_path, replay_start_ms)

    assert len(result) == 1, "Only complete bucket 0 should be returned"
    assert result[0]["timestamp"] == b0_start


# ---------------------------------------------------------------------------
# A.5 — Output sorted ascending by timestamp
# ---------------------------------------------------------------------------

def test_sort_order(tmp_path: Path) -> None:
    """Output sorted ascending by timestamp regardless of input order."""
    b0 = 1_767_225_600_000           # hour 0
    b1 = b0 + 3_600_000              # hour 1
    b2 = b0 + 2 * 3_600_000         # hour 2

    # Write rows interleaved / out of order
    rows = (
        _1m_rows(b2, 60) +    # hour 2 first
        _1m_rows(b0, 60) +    # hour 0 second
        _1m_rows(b1, 60)      # hour 1 last
    )
    _make_parquet(tmp_path, rows)

    replay_start_ms = b2 + 3_600_000  # all 3 buckets closed
    result = aggregate_klines_1h(tmp_path, replay_start_ms)

    assert len(result) == 3
    timestamps = [r["timestamp"] for r in result]
    assert timestamps == sorted(timestamps), "Output must be ascending"
    assert timestamps[0] == b0
    assert timestamps[1] == b1
    assert timestamps[2] == b2


# ---------------------------------------------------------------------------
# A.6 — Missing dir returns []
# ---------------------------------------------------------------------------

def test_empty_dir(tmp_path: Path) -> None:
    """Missing klines_1m directory returns empty list."""
    result = aggregate_klines_1h(tmp_path / "nonexistent", replay_start_ms=9_999_999_999_999)
    assert result == []

    result5 = aggregate_klines_5m(tmp_path / "nonexistent", replay_start_ms=9_999_999_999_999)
    assert result5 == []


# ---------------------------------------------------------------------------
# A.7 — klines_1d.py untouched (zero-edit promise)
# ---------------------------------------------------------------------------

def test_klines_1d_untouched(tmp_path: Path) -> None:
    """aggregate_klines_1d still importable and returns [] for empty dir."""
    result = aggregate_klines_1d(tmp_path / "nonexistent", replay_start_ms=9_999_999_999_999)
    assert result == []


# ---------------------------------------------------------------------------
# A.8 — Generic aggregate_klines with explicit interval_ms
# ---------------------------------------------------------------------------

def test_aggregate_klines_generic(tmp_path: Path) -> None:
    """aggregate_klines with interval_ms=3_600_000 equals aggregate_klines_1h."""
    b0 = 1_767_225_600_000
    rows = _1m_rows(b0, 60)
    _make_parquet(tmp_path, rows)

    replay_start_ms = b0 + 3_600_000
    r1h = aggregate_klines_1h(tmp_path, replay_start_ms)
    r_generic = aggregate_klines(tmp_path, replay_start_ms, 3_600_000)

    assert len(r1h) == len(r_generic)
    for a, b in zip(r1h, r_generic):
        assert a == b, f"Mismatch: {a} vs {b}"
