"""Fail-loud sim-time guard tests (Tier 2a, FIDELITY-CRITICAL).

Per design.md D2 / specs/fidelity/spec.md: calculators that previously fell
back silently to wall-clock when sim-time was absent must now raise
MissingSimTimeError instead. The actor seam injects sim-time in BOTH live
and backtest, so this branch is dead code in both modes today — converting
it to fail-loud changes the failure mode only, not any currently-produced
output (RED tests in this file assert the raise; GREEN parity suites assert
no behavior change when sim-time IS present).
"""
from __future__ import annotations

import pytest

from backend_nautilus.indicators.errors import MissingSimTimeError
from backend_nautilus.indicators.general.price_levels import PriceLevelTracker
from backend_nautilus.indicators.general.vwap import VWAPMultiPeriod
from backend_nautilus.indicators.general.vwap_multiperiod import MultiPeriodVWAPCalculator
from backend_nautilus.indicators.general.volume_profile import (
    NakedVPOCTracker as VPNakedVPOCTracker,
    VolumeProfileCalculator,
)
from backend_nautilus.indicators.orderflow.aggressive import AggressiveOrderTracker
from backend_nautilus.indicators.orderflow.footprint import NakedVPOCTracker
from backend_nautilus.indicators.orderflow.sweep import SweepDetector
from backend_nautilus.indicators.orderflow.trapped import TrappedTraderDetector
from backend_nautilus.signals.market_mode import MarketModeClassifier


# ---------------------------------------------------------------------------
# T2a.1 — vwap.py
# ---------------------------------------------------------------------------

def test_vwap_update_trade_raises_without_sim_time():
    calc = VWAPMultiPeriod()
    trade = {"price": 100.0, "quantity": 1.0, "timestamp": 0}
    with pytest.raises(MissingSimTimeError):
        calc.update_trade(trade)


def test_vwap_get_indicators_raises_without_prior_sim_time():
    calc = VWAPMultiPeriod()
    with pytest.raises(MissingSimTimeError):
        calc.get_indicators()


# ---------------------------------------------------------------------------
# T2a.2 — vwap_multiperiod.py (only update_with_trade + get_indicators in scope)
# ---------------------------------------------------------------------------

def test_vwap_multiperiod_update_with_trade_raises_without_sim_time():
    calc = MultiPeriodVWAPCalculator()
    with pytest.raises(MissingSimTimeError):
        calc.update_with_trade(100.0, 1.0, trade_timestamp_ms=0)


def test_vwap_multiperiod_get_indicators_raises_without_prior_sim_time():
    calc = MultiPeriodVWAPCalculator()
    with pytest.raises(MissingSimTimeError):
        calc.get_indicators()


# ---------------------------------------------------------------------------
# T2a.3 — sweep.py
# ---------------------------------------------------------------------------

def test_sweep_snapshot_window_raises_without_sim_time():
    calc = SweepDetector()
    with pytest.raises(MissingSimTimeError):
        calc.snapshot_window("5m", now_ts_s=None)


def test_sweep_get_all_indicators_raises_without_sim_time():
    calc = SweepDetector()
    with pytest.raises(MissingSimTimeError):
        calc.get_all_indicators(now_ts_ms=None)


# ---------------------------------------------------------------------------
# T2a.4 — aggressive.py (4 sites)
# ---------------------------------------------------------------------------

def test_aggressive_snapshot_rolling_window_raises_without_sim_time():
    calc = AggressiveOrderTracker()
    with pytest.raises(MissingSimTimeError):
        calc.snapshot_rolling_window("5m", now_ts_s=None)


def test_aggressive_detect_burst_raises_without_sim_time():
    calc = AggressiveOrderTracker()
    with pytest.raises(MissingSimTimeError):
        calc.detect_burst(now_ts_s=None)


def test_aggressive_get_rolling_raw_raises_without_sim_time():
    calc = AggressiveOrderTracker()
    with pytest.raises(MissingSimTimeError):
        calc._get_rolling_raw(300, now_ts_s=None)


def test_aggressive_get_percentile_stats_raises_without_sim_time():
    calc = AggressiveOrderTracker()
    with pytest.raises(MissingSimTimeError):
        calc.get_percentile_stats(now_ts_s=None)


# ---------------------------------------------------------------------------
# T2a.5 — trapped.py
# ---------------------------------------------------------------------------

def test_trapped_snapshot_window_raises_without_sim_time():
    calc = TrappedTraderDetector()
    with pytest.raises(MissingSimTimeError):
        calc.snapshot_window("5m", now_ts_s=None)


# ---------------------------------------------------------------------------
# T2a.6 — volume_profile.py (2 sites)
# ---------------------------------------------------------------------------

def test_volume_profile_get_nearest_raises_without_sim_time():
    tracker = VPNakedVPOCTracker()
    tracker.add(100.0, "4h", "2026-01-01T00:00:00Z", 10.0)
    with pytest.raises(MissingSimTimeError):
        tracker.get_nearest(100.0, now_ts_s=None)


def test_volume_profile_calc_age_days_raises_without_current_ts():
    calc = VolumeProfileCalculator()
    with pytest.raises(MissingSimTimeError):
        calc._calc_age_days("2026-01-01T00:00:00Z")


# ---------------------------------------------------------------------------
# T2a.7 — footprint.py
# ---------------------------------------------------------------------------

def test_footprint_check_price_raises_without_sim_time():
    tracker = NakedVPOCTracker()
    tracker.add_vpoc("5m", 100.0, 10.0, bar_close_time=None)
    with pytest.raises(MissingSimTimeError):
        tracker.check_price(100.0, timeframe="5m", now_ts_ms=None)


# ---------------------------------------------------------------------------
# T2a.8 — price_levels.py (two DIFFERENT invariants)
# ---------------------------------------------------------------------------

def test_price_levels_initialize_from_klines_raises_without_kline_timestamp():
    """Seed-path invariant: klines_1d.py always emits a positive timestamp.

    A kline with timestamp=0 (or missing) reaching here is malformed seed
    data, not an actor-injection gap — same MissingSimTimeError signal, but
    the root cause is a data-quality bug rather than a wiring bug.
    """
    calc = PriceLevelTracker()
    klines = [{"high": 101.0, "low": 99.0, "timestamp": 0}]
    with pytest.raises(MissingSimTimeError):
        calc.initialize_from_klines("weekly", klines)


def test_price_levels_update_raises_without_sim_time():
    """Actor-injected invariant: PriceLevelsActor always passes ts_ms > 0."""
    calc = PriceLevelTracker()
    with pytest.raises(MissingSimTimeError):
        calc.update(100.0, 0.0)


# ---------------------------------------------------------------------------
# T2a.9 — market_mode.py
# ---------------------------------------------------------------------------

def _bars_triggering_trending_bullish() -> list[dict]:
    """6 bars with strictly increasing high/low/close — forces TRENDING_BULLISH
    when paired with closes_above_vwap >= 2, so classify() reaches the
    new_mode != current_mode branch (the only branch with sim-time usage).
    """
    bars = []
    base = 100.0
    for i in range(6):
        bars.append({
            "high": base + i * 2 + 1,
            "low": base + i * 2 - 1,
            "close": base + i * 2,
        })
    return bars


def test_market_mode_classify_raises_without_now_ms():
    """Signal path (yaml_signal_strategy.py -> context_evaluator.py) always
    injects now_ms from bar.ts_event. now_ms=None reaching classify() is a
    wiring bug. now_ms=0.0 (falsy but explicit, e.g. nautilus_cache_evaluator
    bootstrap) MUST NOT raise — only None raises.
    """
    registry_state = {
        ("general", "bar_stats_4h_history"): _bars_triggering_trending_bullish(),
        ("general", "vwap_session"): 50.0,
    }
    classifier = MarketModeClassifier(registry=_FakeRegistry(registry_state))
    with pytest.raises(MissingSimTimeError):
        classifier.classify(now_ms=None)


def test_market_mode_classify_does_not_raise_on_zero_now_ms():
    registry_state = {
        ("general", "bar_stats_4h_history"): _bars_triggering_trending_bullish(),
        ("general", "vwap_session"): 50.0,
    }
    classifier = MarketModeClassifier(registry=_FakeRegistry(registry_state))
    # Must not raise — 0.0 is a legitimate explicit sim-time (epoch/bootstrap).
    classifier.classify(now_ms=0.0)


class _FakeRegistry:
    """Minimal registry stub mirroring RegistryBridge.get(category, key)."""

    def __init__(self, state: dict | None = None) -> None:
        self._state = state or {}

    def get(self, category: str, key: str, default=None):
        return self._state.get((category, key), default)
