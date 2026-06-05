"""Generic klines aggregation tests — Phases A through E.

Tests:
A.1  test_aggregation_1h       — 1h OHLCV aggregation from 60×1m rows
A.2  test_aggregation_5m       — 5m OHLCV aggregation from 5×1m rows
A.3  test_i8_boundary_straddle — bucket straddling replay_start excluded
A.4  test_partial_bucket       — last partial bucket excluded
A.5  test_sort_order           — output sorted ascending by timestamp
A.6  test_empty_dir            — missing dir returns []
A.7  test_klines_1d_untouched  — import klines_1d still works
A.8  test_aggregate_klines_generic — generic interval_ms equals convenience wrapper
B.1  test_klines_cache_identity — two calls with same args return same DataFrame id
B.2  test_klines_cache_clear   — clear_klines_cache empties the dict
B.3  test_klines_cache_no_dir  — load_klines_1m_df returns None for missing dir
C.1  test_cache_key_isolates_different_bounds — different bounds use different cache keys
C.2  test_cache_key_force_full_vs_null_bounds — force_full and None share cache bucket
C.3  test_delta_actor_declares_bounds — DeltaActor.WARMUP_MAX_BARS_BY_TF is correct
C.4  test_general_accumulators_declares_bounds — GeneralAccumulatorsActor.WARMUP_MAX_BARS_BY_TF
C.5  test_cvd_actor_unbounded — CVDActor must NOT declare bounds
C.6  test_bounded_loader_subset — bounded load ≤ full load for same data
C.7  test_bounded_loader_same_identity — same bounds share cache entry
D.1  test_vectorized_vs_iterrows_1h — vectorized aggregate_klines 1h == iterrows reference
D.2  test_vectorized_vs_iterrows_5m — vectorized aggregate_klines 5m == iterrows reference
D.3  test_vectorized_vs_iterrows_all_tfs — vectorized == iterrows reference for all TFs
E.1  test_cached_aggr_1h_matches_direct_parquet — cached aggregate_klines_1h == direct ref
E.2  test_cached_aggr_1d_matches_direct_parquet — cached aggregate_klines_1d == direct ref
E.3  test_aggr_1h_no_redundant_parquet_on_cache_hit — no pd.read_parquet on 2nd call
E.4  test_aggr_1d_no_redundant_parquet_on_cache_hit — no pd.read_parquet on 2nd call
E.5  test_aggr_1d_cache_cold_vs_hot_identity — cold cache output == hot cache output
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from backend_nautilus.data.klines import (
    aggregate_klines,
    aggregate_klines_1h,
    aggregate_klines_5m,
    load_klines_1m_df,
    clear_klines_cache,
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


# ---------------------------------------------------------------------------
# B.1 — Shared klines cache: same args → same DataFrame identity
# ---------------------------------------------------------------------------

def test_klines_cache_identity(tmp_path: Path) -> None:
    """Two calls with same args return the SAME DataFrame object (cache hit)."""
    start_ms = 1_767_225_600_000
    rows = _1m_rows(start_ms, 60)
    _make_parquet(tmp_path, rows)

    replay_start_ms = start_ms + 3_600_000

    # Clear any existing cache from previous tests
    clear_klines_cache()

    df1 = load_klines_1m_df(tmp_path, replay_start_ms)
    df2 = load_klines_1m_df(tmp_path, replay_start_ms)

    assert df1 is not None, "Should return a DataFrame"
    assert df2 is not None, "Should return a DataFrame"
    assert df1 is df2, "Cache hit: must return the same object"


# ---------------------------------------------------------------------------
# B.2 — clear_klines_cache empties the dict
# ---------------------------------------------------------------------------

def test_klines_cache_clear(tmp_path: Path) -> None:
    """clear_klines_cache() empties the internal cache dict."""
    start_ms = 1_767_225_600_000
    rows = _1m_rows(start_ms, 60)
    _make_parquet(tmp_path, rows)

    replay_start_ms = start_ms + 3_600_000

    clear_klines_cache()
    df1 = load_klines_1m_df(tmp_path, replay_start_ms)
    assert df1 is not None

    clear_klines_cache()
    df2 = load_klines_1m_df(tmp_path, replay_start_ms)
    assert df2 is not None
    assert df1 is not df2, "After clear, must return a new DataFrame object"


# ---------------------------------------------------------------------------
# B.3 — load_klines_1m_df returns None for missing directory
# ---------------------------------------------------------------------------

def test_klines_cache_no_dir(tmp_path: Path) -> None:
    """load_klines_1m_df returns None when no klines_1m directory exists."""
    clear_klines_cache()
    nonexistent = tmp_path / "nodata"
    result = load_klines_1m_df(nonexistent, 9_999_999_999_999)
    assert result is None


# ---------------------------------------------------------------------------
# C.1 — Cache key isolates different warmup bounds (prevents underfill)
# ---------------------------------------------------------------------------

def test_cache_key_isolates_different_bounds(tmp_path: Path) -> None:
    """Different max_bars_by_tf values produce different cache entries.

    Regression: if the cache key only uses (data_dir, symbol, replay_start_ms),
    a bounded caller that loads fewer files can underfill a later full-history
    caller.  Including bounds in the key prevents this.
    """
    start_ms = 1_767_225_600_000  # 2026-01-01 00:00 UTC
    rows = _1m_rows(start_ms, 60)
    _make_parquet(tmp_path, rows)

    replay_start_ms = start_ms + 3_600_000
    clear_klines_cache()

    df_full = load_klines_1m_df(tmp_path, replay_start_ms)
    assert df_full is not None

    df_bounded_a = load_klines_1m_df(
        tmp_path, replay_start_ms, max_bars_by_tf={"5m": 10},
    )
    assert df_bounded_a is not None

    df_bounded_b = load_klines_1m_df(
        tmp_path, replay_start_ms, max_bars_by_tf={"5m": 20},
    )
    assert df_bounded_b is not None

    # Different bounds → different cache entries → different object identity
    assert df_full is not df_bounded_a, (
        "Full-history and bounded must use separate cache entries"
    )
    assert df_bounded_a is not df_bounded_b, (
        "Different bounds must use separate cache entries"
    )


def test_cache_key_force_full_vs_null_bounds(tmp_path: Path) -> None:
    """force_full=True and max_bars_by_tf=None share the same cache bucket."""
    start_ms = 1_767_225_600_000
    rows = _1m_rows(start_ms, 60)
    _make_parquet(tmp_path, rows)

    replay_start_ms = start_ms + 3_600_000
    clear_klines_cache()

    df_null = load_klines_1m_df(tmp_path, replay_start_ms, max_bars_by_tf=None)
    assert df_null is not None

    df_force = load_klines_1m_df(
        tmp_path, replay_start_ms, max_bars_by_tf={"5m": 10}, force_full=True,
    )
    assert df_force is not None

    # None and force_full=True both use bounds_key=None → same cache entry
    assert df_null is df_force, (
        "None bounds and force_full=True must share full-history cache entry"
    )


# ---------------------------------------------------------------------------
# C.2 — Delta and General declare expected warmup bounds
# ---------------------------------------------------------------------------

def test_delta_actor_declares_bounds() -> None:
    """DeltaActor.WARMUP_MAX_BARS_BY_TF matches audited values."""
    from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor

    bounds = DeltaActor.WARMUP_MAX_BARS_BY_TF
    assert bounds is not None, "DeltaActor must declare warmup bounds"
    assert bounds == {
        "5m": 106,
        "15m": 74,
        "1h": 34,
        "4h": 52,
        "1D": 40,
    }, f"Unexpected DeltaActor bounds: {bounds}"
    assert set(bounds.keys()) == {"5m", "15m", "1h", "4h", "1D"}


def test_general_accumulators_declares_bounds() -> None:
    """GeneralAccumulatorsActor.WARMUP_MAX_BARS_BY_TF matches audited values."""
    from backend_nautilus.indicators.general.general_accumulators_actor import (
        GeneralAccumulatorsActor,
    )

    bounds = GeneralAccumulatorsActor.WARMUP_MAX_BARS_BY_TF
    assert bounds is not None, "GeneralAccumulatorsActor must declare warmup bounds"
    assert bounds == {
        "5m": 912,
        "15m": 1488,
        "1h": 408,
        "4h": 228,
        "1D": 138,
    }, f"Unexpected GeneralAccumulatorsActor bounds: {bounds}"
    assert set(bounds.keys()) == {"5m", "15m", "1h", "4h", "1D"}


# ---------------------------------------------------------------------------
# C.3 — CVD remains unbounded / full-history
# ---------------------------------------------------------------------------

def test_cvd_actor_unbounded() -> None:
    """CVDActor must NOT declare WARMUP_MAX_BARS_BY_TF (absolute CVD values)."""
    from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor

    assert CVDActor.WARMUP_MAX_BARS_BY_TF is None, (
        "CVDActor must remain unbounded — CVD uses absolute values"
    )


# ---------------------------------------------------------------------------
# C.4 — Bounded loader returns subset no larger than full
# ---------------------------------------------------------------------------

def _make_dated_parquet_files(
    tmp_dir: Path, dates: list[str], base_ts_ms: int = 1_767_225_600_000
) -> None:
    """Create one klines_1m parquet per date with 60 synthetic 1m rows."""
    klines_dir = tmp_dir / "btcusdt" / "klines_1m"
    klines_dir.mkdir(parents=True, exist_ok=True)
    for i, date_str in enumerate(dates):
        ts = base_ts_ms + i * 86_400_000  # advance one day
        rows = _1m_rows(ts, 60)
        df = pd.DataFrame(rows)
        df.to_parquet(klines_dir / f"{date_str}.parquet", index=False)


def test_bounded_loader_subset(tmp_path: Path) -> None:
    """Bounded load returns no more rows than full-history load."""
    # 5 consecutive days of 1m data (2026-01-01 through 2026-01-05)
    dates = ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04", "2026-01-05"]
    _make_dated_parquet_files(tmp_path, dates)

    clear_klines_cache()

    # replay_start_ms = end of day 5
    from datetime import datetime, timezone
    replay_dt = datetime(2026, 1, 5, 23, 59, 59, tzinfo=timezone.utc)
    replay_start_ms = int(replay_dt.timestamp() * 1000)

    df_full = load_klines_1m_df(tmp_path, replay_start_ms)
    assert df_full is not None, "Full load must return data"
    full_len = len(df_full)

    # Bounded with tiny max_bars (should load ~2 days worth)
    df_bounded = load_klines_1m_df(
        tmp_path, replay_start_ms,
        max_bars_by_tf={"5m": 48},  # 48 × 5m = 240 min = 0.167 days; +2 = ~2 days
    )
    assert df_bounded is not None, "Bounded load must return data"
    bounded_len = len(df_bounded)

    assert bounded_len <= full_len, (
        f"Bounded ({bounded_len}) must not exceed full ({full_len})"
    )
    assert bounded_len < full_len, (
        f"Bounded ({bounded_len}) should be less than full ({full_len}) "
        "for max_bars=48 on 5-day dataset"
    )


def test_bounded_loader_same_identity(tmp_path: Path) -> None:
    """Most-restrictive bounded actors share cache entry for same bounds."""
    dates = ["2026-01-01", "2026-01-02", "2026-01-03"]
    _make_dated_parquet_files(tmp_path, dates)

    from datetime import datetime, timezone
    replay_dt = datetime(2026, 1, 3, 12, 0, 0, tzinfo=timezone.utc)
    replay_start_ms = int(replay_dt.timestamp() * 1000)

    clear_klines_cache()

    delta_bounds = {"5m": 106, "15m": 74, "1h": 34, "4h": 52, "1D": 40}
    df1 = load_klines_1m_df(
        tmp_path, replay_start_ms, max_bars_by_tf=delta_bounds,
    )
    df2 = load_klines_1m_df(
        tmp_path, replay_start_ms, max_bars_by_tf=delta_bounds,
    )
    assert df1 is df2, "Same bounds must share cache entry"


# ---------------------------------------------------------------------------
# D.1–D.3 — Vectorized aggregate_klines equivalence (Phase 4 — Task 4.5)
# ---------------------------------------------------------------------------

_TF_INTERVAL_MS: dict[str, int] = {
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1D": 86_400_000,
}


def _aggregate_klines_reference(
    parquet_dir: Path,
    replay_start_ms: int,
    interval_ms: int,
) -> list[dict]:
    """Reference implementation: per-group loop with sort_values (pre-vectorization).

    This is the exact logic that was replaced by the vectorized groupby().agg()
    path. Used to verify fidelity.
    """
    klines_dir = parquet_dir / "btcusdt" / "klines_1m"
    if not klines_dir.is_dir():
        return []

    parquet_files = sorted(klines_dir.glob("*.parquet"))
    if not parquet_files:
        return []

    frames = []
    for fpath in parquet_files:
        try:
            frames.append(pd.read_parquet(fpath))
        except Exception:
            continue
    if not frames:
        return []

    all_df = pd.concat(frames, ignore_index=True)
    if "open_time" not in all_df.columns:
        return []

    all_df["open_time"] = all_df["open_time"].astype("int64")
    all_df["bucket_key"] = all_df["open_time"] // interval_ms
    max_bucket_key = (replay_start_ms // interval_ms) - 1
    filtered = all_df[all_df["bucket_key"] <= max_bucket_key]

    if filtered.empty:
        return []

    has_taker_buy = "taker_buy_volume" in filtered.columns

    result: list[dict] = []
    for bucket_key, group in filtered.groupby("bucket_key", sort=True):
        group_sorted = group.sort_values("open_time")
        open_price = float(group_sorted["open"].iloc[0])
        high_price = float(group_sorted["high"].max())
        low_price = float(group_sorted["low"].min())
        close_price = float(group_sorted["close"].iloc[-1])
        volume = float(group_sorted["volume"].sum())
        taker_buy = float(group_sorted["taker_buy_volume"].sum()) if has_taker_buy else 0.0
        timestamp = int(bucket_key) * interval_ms
        result.append({
            "open": open_price,
            "high": high_price,
            "low": low_price,
            "close": close_price,
            "volume": volume,
            "taker_buy_volume": taker_buy,
            "timestamp": timestamp,
        })
    return result


def _make_synthetic_parquet_dir_1m(
    tmp_path: Path, start_ms: int, n_bars: int, base_price: float = 100.0,
) -> Path:
    """Create a self-contained parquet dir so ref+vec use the same data on disk."""
    rows = _1m_rows(start_ms, n_bars, base_price)
    _make_parquet(tmp_path, rows)
    return tmp_path


def _compare_aggr_results(
    vec: list[dict], ref: list[dict], tf_label: str,
) -> None:
    """Assert two aggregate_klines outputs match field-by-field within 1e-10."""
    assert len(vec) == len(ref), (
        f"[{tf_label}] Count mismatch: {len(vec)} vs {len(ref)}"
    )
    keys = ("open", "high", "low", "close", "volume", "taker_buy_volume", "timestamp")
    for i, (v, r) in enumerate(zip(vec, ref)):
        assert set(v.keys()) == set(keys), f"[{tf_label}] Bar {i} key set mismatch"
        for key in keys:
            delta = abs(v[key] - r[key])
            assert delta < 1e-10, (
                f"[{tf_label}] Bar {i} key={key}: {v[key]} vs {r[key]} (delta={delta})"
            )


class TestVectorizedVsIterrows:
    """Vectorized aggregate_klines() output == iterrows reference output."""

    def test_1h_synthetic_matches_reference(self, tmp_path: Path) -> None:
        """1h aggregation on 120 × 1m bars → 2 buckets match reference."""
        start_ms = 1_767_225_600_000
        _make_synthetic_parquet_dir_1m(tmp_path, start_ms, 120)

        interval_ms = 3_600_000
        replay_start_ms = start_ms + 2 * interval_ms  # both buckets closed

        vec = aggregate_klines(
            tmp_path, replay_start_ms, interval_ms,
        )
        ref = _aggregate_klines_reference(
            tmp_path, replay_start_ms, interval_ms,
        )
        _compare_aggr_results(vec, ref, "1h")

    def test_5m_synthetic_matches_reference(self, tmp_path: Path) -> None:
        """5m aggregation on 15 × 1m bars → 3 buckets match reference."""
        start_ms = 1_767_225_600_000
        _make_synthetic_parquet_dir_1m(tmp_path, start_ms, 15)

        interval_ms = 300_000
        replay_start_ms = start_ms + 3 * interval_ms

        vec = aggregate_klines(
            tmp_path, replay_start_ms, interval_ms,
        )
        ref = _aggregate_klines_reference(
            tmp_path, replay_start_ms, interval_ms,
        )
        _compare_aggr_results(vec, ref, "5m")

    @pytest.mark.parametrize("tf,tf_interval_ms", list(_TF_INTERVAL_MS.items()))
    def test_all_tfs_synthetic_matches_reference(
        self, tmp_path: Path, tf: str, tf_interval_ms: int,
    ) -> None:
        """Every TF: N × 1m bars → vectorized output == iterrows reference."""
        start_ms = 1_767_225_600_000
        # Generate enough 1m bars to produce multiple buckets per TF
        n_bars = max(1440, (tf_interval_ms // 60_000) * 3)  # ~1 day or 3 buckets
        _make_synthetic_parquet_dir_1m(tmp_path, start_ms, n_bars)

        replay_start_ms = start_ms + tf_interval_ms * (
            n_bars // (tf_interval_ms // 60_000)
        )

        vec = aggregate_klines(
            tmp_path, replay_start_ms, tf_interval_ms,
        )
        ref = _aggregate_klines_reference(
            tmp_path, replay_start_ms, tf_interval_ms,
        )
        _compare_aggr_results(vec, ref, tf)

    def test_1h_random_jitter_matches_reference(self, tmp_path: Path) -> None:
        """Synthetic 1m bars with random OHLCV jitter: vectorized == reference."""
        rng = np.random.default_rng(42)

        start_ms = 1_767_225_600_000
        n = 120
        rows = []
        for i in range(n):
            ts = start_ms + i * 60_000
            rows.append({
                "open_time": ts,
                "open": 100.0 + rng.uniform(-5, 5),
                "high": 100.0 + rng.uniform(0, 10),
                "low": 100.0 + rng.uniform(-5, 5),
                "close": 100.0 + rng.uniform(-5, 5),
                "volume": rng.uniform(0.1, 10.0),
                "taker_buy_volume": rng.uniform(0, 2.0),
            })
        _make_parquet(tmp_path, rows)

        interval_ms = 3_600_000
        replay_start_ms = start_ms + 2 * interval_ms

        vec = aggregate_klines(
            tmp_path, replay_start_ms, interval_ms,
        )
        ref = _aggregate_klines_reference(
            tmp_path, replay_start_ms, interval_ms,
        )
        _compare_aggr_results(vec, ref, "1h-jitter")


# ============================================================================
# Phase E — aggregate_klines* reuse shared klines cache
# ============================================================================

def _aggregate_klines_1d_direct_parquet(
    parquet_dir: Path, replay_start_ms: int,
) -> list[dict]:
    """Pre-refactor direct parquet reader for 1D (no cache, per-group loop).

    Serves as fidelity reference for the cached + vectorized path.
    """
    klines_dir = parquet_dir / "btcusdt" / "klines_1m"
    if not klines_dir.is_dir():
        return []
    parquet_files = sorted(klines_dir.glob("*.parquet"))
    if not parquet_files:
        return []
    frames = [pd.read_parquet(f) for f in parquet_files]
    all_df = pd.concat(frames, ignore_index=True)
    if "open_time" not in all_df.columns:
        return []
    all_df["open_time"] = all_df["open_time"].astype("int64")
    all_df["day_key"] = all_df["open_time"] // 86_400_000
    max_day_key = (replay_start_ms // 86_400_000) - 1
    filtered = all_df[all_df["day_key"] <= max_day_key]
    if filtered.empty:
        return []
    has_tb = "taker_buy_volume" in filtered.columns
    result: list[dict] = []
    for dk, g in filtered.groupby("day_key", sort=True):
        gs = g.sort_values("open_time")
        result.append({
            "open": float(gs["open"].iloc[0]),
            "high": float(gs["high"].max()),
            "low": float(gs["low"].min()),
            "close": float(gs["close"].iloc[-1]),
            "volume": float(gs["volume"].sum()),
            "taker_buy_volume": float(gs["taker_buy_volume"].sum()) if has_tb else 0.0,
            "timestamp": int(dk) * 86_400_000,
        })
    return result


class TestPhaseE_CachedAggregate:
    """Phase 6: aggregate_klines* reuse shared _klines_cache."""

    def test_cached_aggr_1h_matches_direct_parquet(self, tmp_path: Path) -> None:
        """aggregate_klines_1h via cache == direct parquet-read reference."""
        start_ms = 1_767_225_600_000
        rows = _1m_rows(start_ms, 60)
        _make_parquet(tmp_path, rows)
        replay_start_ms = start_ms + 3_600_000
        clear_klines_cache()

        cached = aggregate_klines_1h(tmp_path, replay_start_ms)
        ref = _aggregate_klines_reference(tmp_path, replay_start_ms, 3_600_000)

        assert len(cached) == len(ref) == 1
        for key in ("open", "high", "low", "close", "volume", "taker_buy_volume", "timestamp"):
            assert abs(cached[0][key] - ref[0][key]) < 1e-10, f"{key} mismatch"

    def test_cached_aggr_1d_matches_direct_parquet(self, tmp_path: Path) -> None:
        """aggregate_klines_1d via cache == direct parquet-read reference."""
        d0 = 1_767_225_600_000
        d1 = d0 + 86_400_000
        rows = [
            {"open_time": d0, "open": 100.0, "high": 110.0, "low": 90.0,
             "close": 105.0, "volume": 10.0, "taker_buy_volume": 5.0},
            {"open_time": d1, "open": 105.0, "high": 115.0, "low": 95.0,
             "close": 110.0, "volume": 8.0, "taker_buy_volume": 4.0},
        ]
        _make_parquet(tmp_path, rows)
        replay_start_ms = d1 + 86_400_000
        clear_klines_cache()

        cached = aggregate_klines_1d(tmp_path, replay_start_ms)
        ref = _aggregate_klines_1d_direct_parquet(tmp_path, replay_start_ms)

        assert len(cached) == len(ref) == 2
        for i, (c, r) in enumerate(zip(cached, ref)):
            for key in c:
                assert abs(c[key] - r[key]) < 1e-10, f"Day {i} {key}: {c[key]} vs {r[key]}"

    def test_aggr_1h_no_redundant_parquet_on_cache_hit(self, tmp_path: Path) -> None:
        """Second aggregate_klines_1h call does NOT read parquet (cache hit)."""
        start_ms = 1_767_225_600_000
        rows = _1m_rows(start_ms, 60)
        _make_parquet(tmp_path, rows)
        replay_start_ms = start_ms + 3_600_000
        clear_klines_cache()

        r1 = aggregate_klines_1h(tmp_path, replay_start_ms)
        assert len(r1) == 1

        with patch("backend_nautilus.data.klines.pd.read_parquet") as mock_read:
            mock_read.side_effect = RuntimeError("BUG: redundant parquet read on cache hit")
            r2 = aggregate_klines_1h(tmp_path, replay_start_ms)
            assert mock_read.call_count == 0, "Cache hit must not trigger pd.read_parquet"
            assert r1 == r2

    def test_aggr_1d_no_redundant_parquet_on_cache_hit(self, tmp_path: Path) -> None:
        """Second aggregate_klines_1d call does NOT read parquet (cache hit)."""
        d0 = 1_767_225_600_000
        rows = [
            {"open_time": d0, "open": 100.0, "high": 110.0, "low": 90.0,
             "close": 105.0, "volume": 10.0, "taker_buy_volume": 5.0},
        ]
        _make_parquet(tmp_path, rows)
        replay_start_ms = d0 + 86_400_000
        clear_klines_cache()

        r1 = aggregate_klines_1d(tmp_path, replay_start_ms)
        assert len(r1) == 1

        with patch("backend_nautilus.data.klines.pd.read_parquet") as mock_read:
            mock_read.side_effect = RuntimeError("BUG: redundant parquet read on cache hit")
            r2 = aggregate_klines_1d(tmp_path, replay_start_ms)
            assert mock_read.call_count == 0, "Cache hit must not trigger pd.read_parquet"
            assert r1 == r2

    def test_aggr_1d_cache_cold_vs_hot_identity(self, tmp_path: Path) -> None:
        """Cache hit output == cache miss output bit-for-bit."""
        d0 = 1_767_225_600_000
        d1 = d0 + 86_400_000
        d2 = d1 + 86_400_000
        rows = [
            {"open_time": d0, "open": 100.0, "high": 110.0, "low": 90.0,
             "close": 105.0, "volume": 10.0, "taker_buy_volume": 5.0},
            {"open_time": d1, "open": 105.0, "high": 115.0, "low": 95.0,
             "close": 110.0, "volume": 8.0, "taker_buy_volume": 4.0},
            {"open_time": d2, "open": 110.0, "high": 120.0, "low": 100.0,
             "close": 115.0, "volume": 12.0, "taker_buy_volume": 6.0},
        ]
        _make_parquet(tmp_path, rows)
        replay_start_ms = d2 + 86_400_000

        clear_klines_cache()
        cold = aggregate_klines_1d(tmp_path, replay_start_ms)
        hot = aggregate_klines_1d(tmp_path, replay_start_ms)

        assert cold == hot, "Cold-cache vs hot-cache aggregate_klines_1d must be identical"
        assert len(cold) == 3

    def test_aggr_1d_max_days_truncation_preserved(self, tmp_path: Path) -> None:
        """max_days truncation works correctly through the cache path."""
        d0 = 1_767_225_600_000
        d1 = d0 + 86_400_000
        d2 = d1 + 86_400_000
        rows = [
            {"open_time": d0, "open": 100.0, "high": 110.0, "low": 90.0,
             "close": 105.0, "volume": 10.0, "taker_buy_volume": 5.0},
            {"open_time": d1, "open": 105.0, "high": 115.0, "low": 95.0,
             "close": 110.0, "volume": 8.0, "taker_buy_volume": 4.0},
            {"open_time": d2, "open": 110.0, "high": 120.0, "low": 100.0,
             "close": 115.0, "volume": 12.0, "taker_buy_volume": 6.0},
        ]
        _make_parquet(tmp_path, rows)
        replay_start_ms = d2 + 86_400_000
        clear_klines_cache()

        full = aggregate_klines_1d(tmp_path, replay_start_ms, max_days=None)
        truncated = aggregate_klines_1d(tmp_path, replay_start_ms, max_days=2)

        assert len(full) == 3
        assert len(truncated) == 2
        assert truncated == full[-2:], "max_days=2 must return the last 2 days"

    def test_aggr_1h_max_bars_truncation_preserved(self, tmp_path: Path) -> None:
        """max_bars truncation works correctly through the cache path."""
        start_ms = 1_767_225_600_000
        rows = _1m_rows(start_ms, 120)
        _make_parquet(tmp_path, rows)
        replay_start_ms = start_ms + 2 * 3_600_000
        clear_klines_cache()

        full = aggregate_klines_1h(tmp_path, replay_start_ms, max_bars=None)
        truncated = aggregate_klines_1h(tmp_path, replay_start_ms, max_bars=1)

        assert len(full) == 2
        assert len(truncated) == 1
        assert truncated == full[-1:], "max_bars=1 must return the last hour"

    def test_aggr_5m_via_cache_matches_wrapper(self, tmp_path: Path) -> None:
        """aggregate_klines_5m via cache == direct reference."""
        start_ms = 1_767_225_600_000
        rows = _1m_rows(start_ms, 10)
        _make_parquet(tmp_path, rows)
        replay_start_ms = start_ms + 2 * 300_000
        clear_klines_cache()

        cached = aggregate_klines_5m(tmp_path, replay_start_ms)
        ref = _aggregate_klines_reference(tmp_path, replay_start_ms, 300_000)

        assert len(cached) == len(ref) == 2
        _compare_aggr_results(cached, ref, "5m-cached")
