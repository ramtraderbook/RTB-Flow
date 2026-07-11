"""R1-005 — the spot_check numeric comparison must not be blind to NaN.

Before the fix, both tolerance comparisons in `_compare_snapshots_or_raise`
used `abs(float(fv) - float(cv)) > tolerance`. Any comparison against NaN is
False in IEEE-754/Python (`nan > x` is always False), so a NaN baked to disk
in the cache could NEVER fail this gate against a fresh finite value — a
silent pass for corrupted data. The fix (`_floats_mismatch`) makes NaN/inf
handling explicit: both-NaN matches, exactly-one-NaN mismatches (and mirrors
the same semantics for +-inf).
"""
from __future__ import annotations

import math

import pytest

from backend_nautilus.backtest.cache_verify import (
    SpotCheckError,
    _compare_snapshots_or_raise,
    _floats_mismatch,
)


class _CachedSnap:
    """Minimal stand-in for RegistrySnapshot (has .values and .timestamp_ms)."""

    def __init__(self, ts_ms: int, values: dict):
        self.timestamp_ms = ts_ms
        self.values = values


def _pair(fresh_values: dict, cached_values: dict, ts_ms: int = 1_773_146_100_000):
    fresh = {"ts_event_ms": ts_ms, "values": dict(fresh_values)}
    cached = _CachedSnap(ts_ms, dict(cached_values))
    return fresh, cached


# ── unit-level _floats_mismatch ────────────────────────────────────────────


def test_floats_mismatch_both_nan_is_a_match():
    assert not _floats_mismatch(float("nan"), float("nan"), 0.0)


def test_floats_mismatch_one_nan_one_finite_is_a_mismatch():
    assert _floats_mismatch(float("nan"), 1.0, 0.0)
    assert _floats_mismatch(1.0, float("nan"), 0.0)


def test_floats_mismatch_same_sign_inf_is_a_match():
    assert not _floats_mismatch(float("inf"), float("inf"), 0.0)
    assert not _floats_mismatch(float("-inf"), float("-inf"), 0.0)


def test_floats_mismatch_opposite_sign_inf_is_a_mismatch():
    assert _floats_mismatch(float("inf"), float("-inf"), 0.0)


def test_floats_mismatch_inf_vs_finite_is_a_mismatch():
    assert _floats_mismatch(float("inf"), 1.0, 0.0)


def test_floats_mismatch_normal_tolerance_compare_unaffected():
    assert not _floats_mismatch(1.0, 1.0000001, tolerance=0.001)
    assert _floats_mismatch(1.0, 2.0, tolerance=0.001)


# ── integration through _compare_snapshots_or_raise ────────────────────────


def test_cached_nan_vs_fresh_finite_raises():
    """A NaN baked into the cache, compared against a fresh finite replay value,
    must RAISE — the pre-fix behavior silently passed this as a match."""
    fresh, cached = _pair(
        fresh_values={"vwap_5m": 68_400.0},
        cached_values={"vwap_5m": float("nan")},
    )
    with pytest.raises(SpotCheckError, match="Value mismatch"):
        _compare_snapshots_or_raise([fresh], [cached], day="2026-03-10")


def test_nan_vs_nan_passes():
    """Both sides genuinely NaN (e.g. an indicator legitimately undefined during
    warmup) must NOT be flagged as a divergence."""
    fresh, cached = _pair(
        fresh_values={"vwap_5m": float("nan")},
        cached_values={"vwap_5m": float("nan")},
    )
    _compare_snapshots_or_raise([fresh], [cached], day="2026-03-10")  # no raise


def test_values_post_htf_nan_mismatch_also_raises():
    """The values_post_htf comparison block must be NaN-aware too."""
    fresh = {
        "ts_event_ms": 1_773_146_100_000,
        "values": {},
        "values_post_htf": {"trapped_longs_active_4h": 1.0},
    }
    cached = _CachedSnap(
        1_773_146_100_000,
        {},
    )
    cached.metadata = {"values_post_htf": {"trapped_longs_active_4h": float("nan")}}
    with pytest.raises(SpotCheckError, match="values_post_htf mismatch"):
        _compare_snapshots_or_raise([fresh], [cached], day="2026-03-10")
