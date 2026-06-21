"""SDD-2 #3/#4 — the spot_check coherence gate is no longer blind.

`_compare_snapshots_or_raise` historically only compared cached snapshots against
fresh-replay snapshots. Both come from the same BarSnapshotActor path, so a bug
that corrupts both identically (the frozen-ohlcv_close bug, fixed 2026-06-21)
passed the gate bit-for-bit while being wrong. These CI-safe tests (no parquet,
unlike the always-skipped test_cache_parity) exercise the new WITHIN-snapshot
coherence assertion: ohlcv_5m_close must lie inside [ohlcv_5m_low, ohlcv_5m_high].
"""

import pytest

from backend_nautilus.backtest.cache_verify import (
    SpotCheckError,
    _compare_snapshots_or_raise,
)


class _CachedSnap:
    """Minimal stand-in for RegistrySnapshot (has .values and .timestamp_ms)."""

    def __init__(self, ts_ms: int, values: dict):
        self.timestamp_ms = ts_ms
        self.values = values


def _pair(values: dict, ts_ms: int = 1_773_146_100_000):
    """Build an identical (fresh, cached) snapshot pair.

    Identical values means the legacy value-by-value comparison passes — so any
    failure must come from the new coherence assertion, proving it sees what the
    blind snapshot-vs-snapshot comparison cannot.
    """
    fresh = {"ts_event_ms": ts_ms, "values": dict(values)}
    cached = _CachedSnap(ts_ms, dict(values))
    return fresh, cached


def test_coherent_5m_close_passes():
    vals = {"ohlcv_5m_low": 68_380.0, "ohlcv_5m_high": 68_456.4, "ohlcv_5m_close": 68_420.0}
    fresh, cached = _pair(vals)
    _compare_snapshots_or_raise([fresh], [cached], day="2026-03-10")  # no raise


def test_frozen_5m_close_out_of_range_raises_even_when_snapshots_match():
    # Frozen close far below the bar range — present IDENTICALLY in both snapshots
    # (the blindness scenario). The legacy comparison would pass; coherence catches it.
    vals = {"ohlcv_5m_low": 70_000.0, "ohlcv_5m_high": 70_100.0, "ohlcv_5m_close": 68_394.1}
    fresh, cached = _pair(vals)
    with pytest.raises(SpotCheckError, match="outside bar range"):
        _compare_snapshots_or_raise([fresh], [cached], day="2026-03-10")


def test_close_at_bar_edges_within_epsilon_passes():
    vals = {"ohlcv_5m_low": 68_380.0, "ohlcv_5m_high": 68_456.4, "ohlcv_5m_close": 68_456.4}
    fresh, cached = _pair(vals)
    _compare_snapshots_or_raise([fresh], [cached], day="2026-03-10")  # high edge ok
    vals["ohlcv_5m_close"] = 68_380.0
    fresh, cached = _pair(vals)
    _compare_snapshots_or_raise([fresh], [cached], day="2026-03-10")  # low edge ok


def test_missing_or_none_ohlcv_keys_skip_coherence():
    # Warmup snapshots with None/absent OHLCV must not trip the gate.
    vals = {"vwap_5m": 68_400.0}  # no ohlcv_5m_* keys
    fresh, cached = _pair(vals)
    _compare_snapshots_or_raise([fresh], [cached], day="2026-03-10")  # no raise

    vals2 = {"ohlcv_5m_low": None, "ohlcv_5m_high": None, "ohlcv_5m_close": None}
    fresh2, cached2 = _pair(vals2)
    _compare_snapshots_or_raise([fresh2], [cached2], day="2026-03-10")  # no raise


def test_lagged_bare_ohlcv_close_is_not_checked():
    # The bare `ohlcv_close` is stored one bar lagged and routinely sits outside the
    # current bar range (~26% of snapshots). It must NOT trip the gate — only the
    # live ohlcv_5m_close is range-checked.
    vals = {
        "ohlcv_5m_low": 68_380.0,
        "ohlcv_5m_high": 68_456.4,
        "ohlcv_5m_close": 68_420.0,   # in range
        "ohlcv_close": 67_900.0,      # lagged, far outside range — allowed
    }
    fresh, cached = _pair(vals)
    _compare_snapshots_or_raise([fresh], [cached], day="2026-03-10")  # no raise
