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

from pathlib import Path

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


# ---------------------------------------------------------------------------
# FIX-15 (meta-audit) — E2E seam proof, the COMPLEMENT of the RED unit tests
# above.
#
# Every test above calls a calculator method DIRECTLY with sim-time absent
# (now_ts_s=None, timestamp=0, ...) and asserts MissingSimTimeError raises.
# Per this file's own module docstring, that guard is "dead code in both
# modes today" on the real path — the actor seam (on_bar/on_trade_tick ->
# calculator) always injects sim-time. None of the tests above prove that
# claim; they only prove the guard fires when the seam is bypassed by hand.
#
# This test drives a REAL actor through a bounded fixture replay — the SAME
# BarSnapshotActor / _build_parity_engine / replay_one_day machinery
# test_indicator_liveness.py and cache_verify.py's
# spot_check_day_against_fresh already use — and asserts the run completes
# WITHOUT raising MissingSimTimeError. That is the complement this file was
# missing: "raises when absent" (above) + "present on the real path" (below).
# ---------------------------------------------------------------------------

from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir as _resolve_data_dir

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_STRATEGIES_DIR = _PROJECT_ROOT / "backend" / "signals" / "strategies"
_FIXTURE_DAY = "2026-03-10"
_REQUIRED_DATA_FILES = (f"btcusdt/aggTrades/{_FIXTURE_DAY}.parquet",)
try:
    _SEAM_DATA_DIR = _resolve_data_dir(_REQUIRED_DATA_FILES)
    _SEAM_DATA_AVAILABLE = True
except FileNotFoundError:
    _SEAM_DATA_DIR = _PROJECT_ROOT / "data"  # placeholder — never accessed when unavailable
    _SEAM_DATA_AVAILABLE = False
_SEAM_SKIP_REASON = (
    "aggTrades fixture data absent — no local data/ and no committed fixture found"
)
# Matches TestBacktestDeterminism.test_smoke_determinism_x3 / test_indicator_liveness.py's
# MAX_TICKS bound — keeps this proof fast/bounded even if a larger local data/ file exists.
_SEAM_MAX_TICKS = 50000


@pytest.mark.skipif(not _SEAM_DATA_AVAILABLE, reason=_SEAM_SKIP_REASON)
def test_actor_seam_injects_sim_time_end_to_end_without_raising():
    """Drive the canonical actor plan through a bounded fixture replay and
    assert it completes WITHOUT MissingSimTimeError.

    Reuses cache_verify.py's ``_build_parity_engine`` (the SAME
    engine/venue/actor-plan wiring ``spot_check_day_against_fresh`` and
    ``test_indicator_liveness.py`` use) plus ``BarSnapshotActor`` and
    ``cache_build_core.replay_one_day`` — no new engine setup invented here.
    ``strategy_name=""`` matches no strategy (empty strategies dict per
    ``load_strategies``'s exact-filename contract), so this measures the
    CANONICAL ACTOR PLAN end-to-end, independent of any one YAML.

    ``replay_one_day`` catches ALL exceptions internally and reports them via
    ``outcome.ok``/``outcome.error`` rather than letting them propagate — so
    proving the seam works means asserting ``outcome.ok`` is True (not merely
    that no exception escaped this test function), and explicitly checking
    the failure is NOT a swallowed ``MissingSimTimeError`` when it isn't.
    """
    import pandas as pd

    from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
    from backend_nautilus.backtest.cache_build_core import finalize_engine, replay_one_day
    from backend_nautilus.backtest.cache_verify import _build_parity_engine, _unique_trader_id
    from backend_nautilus.data.catalog_helpers import bars_from_df, trade_ticks_from_df

    engine, registry, instrument, strat, instrument_id, extra_actors = _build_parity_engine(
        strategy_file=str(_STRATEGIES_DIR),
        strategy_name="",
        date_from=_FIXTURE_DAY,
        date_to=_FIXTURE_DAY,
        data_dir=_SEAM_DATA_DIR,
        trader_id=_unique_trader_id("RTB-SIMTIME-SEAM"),
        initial_capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        taker_fee=0.00055,
        replay_start_ms=int(pd.Timestamp(f"{_FIXTURE_DAY}T00:00:00Z").timestamp() * 1000),
        extra_actor_factory=lambda reg, iid: [BarSnapshotActor(reg, iid)],
    )
    snapper = extra_actors[0]
    try:
        agg_path = Path(_SEAM_DATA_DIR) / "btcusdt" / "aggTrades" / f"{_FIXTURE_DAY}.parquet"
        df = pd.read_parquet(str(agg_path))
        df = df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)
        df = df.head(_SEAM_MAX_TICKS).copy()

        outcome = replay_one_day(
            engine=engine,
            snapper=snapper,
            instrument=instrument,
            df=df,
            trade_ticks_from_df=trade_ticks_from_df,
            bars_from_df=bars_from_df,
        )
    finally:
        try:
            finalize_engine(engine)
        finally:
            engine.dispose()

    if not outcome.ok:
        is_sim_time_error = isinstance(outcome.error, MissingSimTimeError)
        raise AssertionError(
            "Real actor-seam replay raised during a bounded fixture run -- "
            f"MissingSimTimeError={is_sim_time_error}: {outcome.error!r}. "
            "If MissingSimTimeError=True, the actor seam has regressed and "
            "is no longer injecting sim-time before calculators need it — "
            "exactly the class of bug this file's RED unit tests assume is "
            "unreachable on the real path."
        )
    assert len(snapper.snapshots) >= 1, (
        "fixture replay produced 0 bar-close snapshots -- this seam proof "
        "would be vacuous (no calculator code ever ran on the real path)."
    )
