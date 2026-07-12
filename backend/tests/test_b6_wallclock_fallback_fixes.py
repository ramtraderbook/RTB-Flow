"""B6 — legacy value-path wall-clock fallbacks are now fail-loud.

Root cause: several legacy-engine (backend/, in-retiro) sub-calculators fell
back to `datetime.now()`/`time.time()` when the caller omitted sim-time,
instead of raising like their Nautilus counterparts already do (see
`backend_nautilus/indicators/errors.py`'s `MissingSimTimeError` convention).
A silent wall-clock fallback in a VALUE-affecting computation breaks
backtest determinism/fidelity (CLAUDE.md "Fidelity Backtester <-> Live").

Tests:
1. PriceLevelTracker.initialize_from_klines() raises on malformed seed
   (timestamp missing/0) instead of seeding period_start from wall-clock.
2. PriceLevelTracker.update() raises on ts_ms missing/0 instead of computing
   period boundaries from wall-clock.
3. VolumeProfileCalculator._calc_age_days() raises when a real naked VPOC
   exists but self._current_ts_ms is still 0 (cold-start-before-first-trade)
   instead of reporting a wall-clock-relative age_days.
4. NakedVPOCTracker.get_nearest() raises under the same condition (now_ts_s
   missing with a real VPOC present).
5. GeneralModule._on_net_update() pins its freshness touch_source() call to
   the last-processed trade's sim-time (`_last_trade_ts_s`) instead of
   `time.time()` when net_data lacks its own timestamp.
"""
from __future__ import annotations

import asyncio

import pytest

from backend.indicators.general.price_levels import (
    PriceLevelTracker,
    MissingSimTimeError as PriceLevelsMissingSimTimeError,
)
from backend.indicators.general.volume_profile import (
    VolumeProfileCalculator,
    NakedVPOCTracker,
    MissingSimTimeError as VolumeProfileMissingSimTimeError,
)


# ---------------------------------------------------------------------------
# 1-2: PriceLevelTracker (legacy)
# ---------------------------------------------------------------------------

class TestPriceLevelTrackerFailLoud:
    def test_initialize_from_klines_raises_on_missing_timestamp(self):
        tracker = PriceLevelTracker()
        klines = [{"high": 100.0, "low": 90.0, "timestamp": 0}]
        with pytest.raises(PriceLevelsMissingSimTimeError):
            tracker.initialize_from_klines("daily", klines)

    def test_initialize_from_klines_ok_with_real_timestamp(self):
        tracker = PriceLevelTracker()
        klines = [{"high": 100.0, "low": 90.0, "timestamp": 1_735_689_600_000}]
        # Must NOT raise.
        tracker.initialize_from_klines("daily", klines)
        assert tracker._period_start["daily"] is not None

    def test_update_raises_on_missing_ts_ms(self):
        tracker = PriceLevelTracker()
        with pytest.raises(PriceLevelsMissingSimTimeError):
            tracker.update(100.0, 0)

    def test_update_ok_with_real_ts_ms(self):
        tracker = PriceLevelTracker()
        # Must NOT raise.
        ind = tracker.update(100.0, 1_735_689_600_000)
        assert ind["price_low_daily"] == pytest.approx(100.0)


# ---------------------------------------------------------------------------
# 3-4: VolumeProfileCalculator / NakedVPOCTracker (legacy)
# ---------------------------------------------------------------------------

class TestVolumeProfileFailLoud:
    def test_calc_age_days_raises_at_cold_start_with_real_vpoc(self):
        calc = VolumeProfileCalculator()
        assert calc._current_ts_ms == 0  # genuine cold-start, no trade processed yet
        with pytest.raises(VolumeProfileMissingSimTimeError):
            calc._calc_age_days("2026-03-01T00:00:00+00:00")

    def test_calc_age_days_ok_after_current_ts_ms_set(self):
        calc = VolumeProfileCalculator()
        calc._current_ts_ms = 1_777_939_200_000  # 2026-05-04 UTC
        # Must NOT raise.
        age = calc._calc_age_days("2026-03-01T00:00:00+00:00")
        assert age > 0

    def test_get_nearest_raises_when_vpoc_present_and_now_ts_s_missing(self):
        tracker = NakedVPOCTracker()
        tracker.add(
            price=90_000.0,
            timeframe="1D",
            date_formed="2026-03-01T00:00:00+00:00",
            volume=100.0,
        )
        with pytest.raises(VolumeProfileMissingSimTimeError):
            tracker.get_nearest(90_000.0, now_ts_s=None)

    def test_get_nearest_returns_none_when_no_vpocs_and_now_ts_s_missing(self):
        # No VPOCs at all -> nothing value-affecting to compute -> None,
        # NOT a raise (there is nothing whose age_days would be wrong).
        tracker = NakedVPOCTracker()
        assert tracker.get_nearest(90_000.0, now_ts_s=None) is None

    def test_get_nearest_ok_with_now_ts_s(self):
        tracker = NakedVPOCTracker()
        tracker.add(
            price=90_000.0,
            timeframe="1D",
            date_formed="2026-03-01T00:00:00+00:00",
            volume=100.0,
        )
        result = tracker.get_nearest(90_000.0, now_ts_s=1_777_939_200.0)
        assert result is not None
        assert result["age_days"] > 0


# ---------------------------------------------------------------------------
# 5: GeneralModule._on_net_update freshness touch pinned to sim-time
# ---------------------------------------------------------------------------

class _FakeSignalEngine:
    def __init__(self) -> None:
        self.touched: list[tuple[str, float]] = []

    def touch_source(self, source: str, now_ms: float) -> None:
        self.touched.append((source, now_ms))


class TestGeneralModuleNetUpdateFreshnessPin:
    def test_touch_pinned_to_last_trade_sim_time_not_wallclock(self, monkeypatch):
        from backend.binance.rest_client import BinanceRESTClient
        from backend.indicators.general.module import GeneralModule

        rest_client = BinanceRESTClient("dummy-key", "http://example.invalid")
        module = GeneralModule(rest_client)

        fake_engine = _FakeSignalEngine()
        module.set_signal_engine(fake_engine)

        # Simulate that a trade has already been processed in this session
        # at a specific sim-time, materially different from wall-clock.
        sim_time_s = 1_700_000_000.0  # 2023-11-14 — far from "now"
        module._last_trade_ts_s = sim_time_s

        # net_data WITHOUT its own "timestamp" key -> must fall back to
        # module._last_trade_ts_s, NOT time.time().
        asyncio.run(module._on_net_update({"net_long_pct": 55.0}))

        assert fake_engine.touched, "touch_source should have been called"
        source, touched_ms = fake_engine.touched[-1]
        assert source == "top_traders"
        assert touched_ms == pytest.approx(sim_time_s * 1000), (
            f"touch_source() was called with {touched_ms}, expected the "
            f"pinned sim-time {sim_time_s * 1000} (B6 regression: fell back "
            "to wall-clock time.time() instead)"
        )

    def test_touch_uses_net_data_timestamp_when_present(self):
        from backend.binance.rest_client import BinanceRESTClient
        from backend.indicators.general.module import GeneralModule

        rest_client = BinanceRESTClient("dummy-key", "http://example.invalid")
        module = GeneralModule(rest_client)

        fake_engine = _FakeSignalEngine()
        module.set_signal_engine(fake_engine)
        module._last_trade_ts_s = 1_700_000_000.0

        asyncio.run(module._on_net_update({"net_long_pct": 55.0, "timestamp": 1_800_000_000_000}))

        source, touched_ms = fake_engine.touched[-1]
        assert touched_ms == 1_800_000_000_000

    def test_touch_skipped_on_cold_start_before_first_trade(self):
        """FIX 4 (indicators re-audit): the REST net-positions poller can
        land BEFORE the first trade is processed (_last_trade_ts_s == 0,
        genuine cold-start). Calling touch_source() with epoch-0 in that
        case would register "top_traders" as MAXIMALLY stale — worse than
        the pre-B6 behavior (wall-clock touch, at least roughly "now").
        The touch must be skipped entirely until sim-time is valid; the
        indicator values themselves are still published via self._set()
        regardless."""
        from backend.binance.rest_client import BinanceRESTClient
        from backend.indicators.general.module import GeneralModule

        rest_client = BinanceRESTClient("dummy-key", "http://example.invalid")
        module = GeneralModule(rest_client)

        fake_engine = _FakeSignalEngine()
        module.set_signal_engine(fake_engine)
        assert module._last_trade_ts_s == 0  # genuine cold-start

        asyncio.run(module._on_net_update({"net_long_pct": 55.0}))

        assert fake_engine.touched == [], (
            "touch_source('top_traders', ...) must be SKIPPED at cold-start "
            f"(no sim-time yet) — got {fake_engine.touched!r} instead of []; "
            "an epoch-0 touch registers as maximally stale, worse than skipping"
        )
        # Indicator values are still set even though the freshness touch is skipped.
        assert module.get_value("net_long_pct") == pytest.approx(55.0)
