"""Smoke tests for OI live REST polling via OITrackerActor.inject_oi_live().

These tests verify the injection path without any live HTTP calls or Nautilus kernel.
The _OIPollerThread is not tested end-to-end (it needs a real network connection)
but its contract is exercised through the actor's injection method.
"""
from __future__ import annotations

from pathlib import Path
import pytest

from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor


def _make_actor(data_dir: str = str(Path(__file__).resolve().parents[2] / "data")) -> OITrackerActor:
    """Create an OITrackerActor without requiring Nautilus kernel (no on_start)."""
    registry = RegistryAdapter()
    actor = OITrackerActor(registry=registry, data_dir=data_dir, date_from_ms=0)
    return actor


class TestInjectOiLive:
    """Unit tests for OITrackerActor.inject_oi_live()."""

    def test_inject_publishes_oi_current(self):
        """After inject_oi_live(), registry["oi_current"] is updated."""
        actor = _make_actor()
        t0_ms = 1_748_000_000_000.0  # arbitrary timestamp in 5m-aligned bucket

        actor.inject_oi_live(12345.678, t0_ms)

        oi = actor._registry.get("oi_current")
        assert oi is not None
        assert abs(oi - 12345.678) < 0.001

    def test_inject_increments_period(self):
        """inject_oi_live advances _current_period_ms on new 5m boundary."""
        actor = _make_actor()

        t0_ms = 1_748_000_000_000.0  # e.g., period N
        t1_ms = t0_ms + 300_001      # period N+1 (different 5m bucket)

        actor.inject_oi_live(10000.0, t0_ms)
        period_after_first = actor._current_period_ms

        actor.inject_oi_live(10001.0, t1_ms)
        period_after_second = actor._current_period_ms

        assert period_after_second > period_after_first

    def test_duplicate_period_is_ignored(self):
        """Injecting the same period twice does not overwrite indicators incorrectly."""
        actor = _make_actor()

        t0_ms = 1_748_000_000_000.0  # period N
        t_same = t0_ms + 100          # still period N (same 5m bucket)

        actor.inject_oi_live(10000.0, t0_ms)
        actor.inject_oi_live(99999.0, t_same)  # should be ignored

        # oi_current should still reflect the first injection
        oi = actor._registry.get("oi_current")
        assert abs(oi - 10000.0) < 0.001

    def test_inject_grows_history_short(self):
        """Multiple inject calls across different 5m periods grow _history_short."""
        actor = _make_actor()

        base_ms = 1_748_000_300_000.0  # period 1
        _5M_MS = 300_000

        for i in range(5):
            ts = base_ms + i * _5M_MS
            actor.inject_oi_live(10000.0 + i, ts)

        assert len(actor._oi_tracker._history_short) >= 5

    def test_inject_publishes_oi_trend(self):
        """After enough injections, oi_trend_4h (or _1h) is set in registry."""
        actor = _make_actor()

        base_ms = 1_748_000_300_000.0
        _5M_MS = 300_000

        # Need at least 4 long-history samples to compute trend (30min cadence = every 6 bars)
        # Inject 50 bars (= 250 min = 4+ 30-min samples)
        for i in range(50):
            ts = base_ms + i * _5M_MS
            actor.inject_oi_live(10000.0 + i * 0.1, ts)

        trend = actor._registry.get("oi_trend_4h")
        # _calc_trend returns "rising"/"falling"/"flat" (never "up"/"down") — not None
        assert trend is not None
        assert trend in ("rising", "falling", "flat")

    def test_inject_does_not_require_oi_lookup(self):
        """inject_oi_live works even when OILookup has no parquet data (empty data_dir)."""
        import tempfile
        import os

        with tempfile.TemporaryDirectory() as tmp:
            actor = _make_actor(data_dir=tmp)
            t0_ms = 1_748_000_000_000.0
            # Should not raise even if no parquet files exist
            actor.inject_oi_live(12000.0, t0_ms)
            oi = actor._registry.get("oi_current")
            assert oi is not None
            assert abs(oi - 12000.0) < 0.001
