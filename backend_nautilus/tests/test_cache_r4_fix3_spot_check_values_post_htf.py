"""JD-R4 FIX 3 — ``_compare_snapshots_or_raise`` (spot_check) was blind to
``values_post_htf``.

Before this fix, the comparison only checked the main ``values`` dict — a
build/overlay regression that corrupts ``values_post_htf`` (the POST-boundary
HTF overlay captured by ``BarSnapshotActor._capture_post_htf_keys``, JD-R3
FIX A) passed the structural gate silently, since the check never looked at
that field at all.
"""
from __future__ import annotations

import pytest

from backend_nautilus.backtest.cache_verify import SpotCheckError, _compare_snapshots_or_raise


class _CachedSnap:
    """Minimal stand-in for RegistrySnapshot: .values, .timestamp_ms, .metadata."""

    def __init__(self, ts_ms: int, values: dict, metadata: dict | None = None):
        self.timestamp_ms = ts_ms
        self.values = values
        self.metadata = metadata or {}


_TS = 1_773_146_100_000


def test_identical_values_post_htf_passes():
    fresh = {
        "ts_event_ms": _TS,
        "values": {"ohlcv_close": 68_400.0},
        "values_post_htf": {"cvd_divergence_bullish_confluence": 3},
    }
    cached = _CachedSnap(
        _TS,
        {"ohlcv_close": 68_400.0},
        metadata={"values_post_htf": {"cvd_divergence_bullish_confluence": 3}},
    )
    _compare_snapshots_or_raise([fresh], [cached], day="2026-03-10")  # no raise


def test_diverging_values_post_htf_raises_even_when_main_values_match():
    """The regression this fix closes: identical main `values`, but
    `values_post_htf` diverges — must raise, not silently pass."""
    fresh = {
        "ts_event_ms": _TS,
        "values": {"ohlcv_close": 68_400.0},
        "values_post_htf": {"cvd_divergence_bullish_confluence": 3},
    }
    cached = _CachedSnap(
        _TS,
        {"ohlcv_close": 68_400.0},
        metadata={"values_post_htf": {"cvd_divergence_bullish_confluence": 0}},
    )
    with pytest.raises(SpotCheckError, match="values_post_htf mismatch"):
        _compare_snapshots_or_raise([fresh], [cached], day="2026-03-10")


def test_missing_key_on_one_side_raises():
    fresh = {
        "ts_event_ms": _TS,
        "values": {"ohlcv_close": 68_400.0},
        "values_post_htf": {"flow_confluence_long": 2},
    }
    cached = _CachedSnap(
        _TS,
        {"ohlcv_close": 68_400.0},
        metadata={"values_post_htf": {}},
    )
    with pytest.raises(SpotCheckError, match="values_post_htf mismatch"):
        _compare_snapshots_or_raise([fresh], [cached], day="2026-03-10")


def test_both_empty_values_post_htf_passes():
    """Non-boundary snapshots (or pre-JD-R3-FIX-A cache artifacts) have no
    values_post_htf at all on either side — must not false-positive."""
    fresh = {"ts_event_ms": _TS, "values": {"ohlcv_close": 68_400.0}}
    cached = _CachedSnap(_TS, {"ohlcv_close": 68_400.0})
    _compare_snapshots_or_raise([fresh], [cached], day="2026-03-10")  # no raise


def test_cached_snap_without_metadata_attribute_does_not_error():
    """Backward compatibility: a stand-in without a .metadata attribute at
    all (older tests, or objects that never carry HTF overlay data) must not
    raise an AttributeError — treated as no values_post_htf."""

    class _BareCachedSnap:
        def __init__(self, ts_ms: int, values: dict):
            self.timestamp_ms = ts_ms
            self.values = values

    fresh = {"ts_event_ms": _TS, "values": {"ohlcv_close": 68_400.0}}
    cached = _BareCachedSnap(_TS, {"ohlcv_close": 68_400.0})
    _compare_snapshots_or_raise([fresh], [cached], day="2026-03-10")  # no raise
