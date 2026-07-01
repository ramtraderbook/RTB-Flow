from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from backend.indicators.general.funding import FundingTracker
from backend.indicators.general.vwap_multiperiod import MultiPeriodVWAPCalculator
from backend.indicators.orderflow.aggressive import AggressiveOrderTracker
from backend.indicators.orderflow.delta import DeltaCalculator
from backend.indicators.orderflow.liquidations import LiquidationTracker
from backend.indicators.orderflow.oi_signals import OISignalDetector
from backend.indicators.orderflow.sweep import SweepDetector
from backend.indicators.orderflow.trapped import TrappedTraderDetector


def test_delta_ratio_is_buyer_fraction() -> None:
    calc = DeltaCalculator()
    calc.add_trade({"price": 1.0, "quantity": 30.0, "is_buyer_maker": False, "timestamp": 1})
    calc.add_trade({"price": 1.0, "quantity": 50.0, "is_buyer_maker": True, "timestamp": 2})
    calc.close_period("5m", 0.0)
    assert calc.get_all_indicators("5m")["delta_ratio_5m"] == pytest.approx(0.375)


def test_oi_flat_is_neutral_not_exit_flow() -> None:
    detector = OISignalDetector()
    signals = detector._detect_position_flow("5m", 0.0, 0.0)
    assert signals == {
        "oi_longs_entering_5m": False,
        "oi_shorts_entering_5m": False,
        "oi_longs_exiting_5m": False,
        "oi_shorts_exiting_5m": False,
    }


def test_funding_countdown_uses_event_timestamp() -> None:
    tracker = FundingTracker()
    first = tracker.update({"funding_rate": 0.0001, "next_funding_time": 10_000, "timestamp": 1_000})
    second = tracker.update({"funding_rate": 0.0001, "next_funding_time": 10_000, "timestamp": 5_000})
    missing_ts = tracker.update({"funding_rate": 0.0001, "next_funding_time": 10_000})
    assert first["next_funding_countdown_s"] == pytest.approx(9.0)
    assert second["next_funding_countdown_s"] == pytest.approx(5.0)
    assert missing_ts["next_funding_countdown_s"] == pytest.approx(5.0)


def test_liquidations_rolling_reads_last_event_time(monkeypatch: pytest.MonkeyPatch) -> None:
    tracker = LiquidationTracker()
    tracker.add_liquidation({"timestamp": 1_000, "price": 100.0, "quantity": 1.0, "side": "SELL"})
    monkeypatch.setattr("backend.indicators.orderflow.liquidations.time.time", lambda: (_ for _ in ()).throw(AssertionError("wall clock")))
    assert tracker.detect_cascade()["count"] == 0
    assert tracker.get_summary("5m")["total_count"] == 1
    assert tracker.get_all_indicators()["liq_total_count_5m"] == 1


def test_orderflow_snapshot_helpers_use_last_event_time(monkeypatch: pytest.MonkeyPatch) -> None:
    aggressive = AggressiveOrderTracker()
    aggressive.add_trade({"timestamp": 1_000, "price": 100.0, "quantity": 0.2, "is_buyer_maker": False})

    trapped = TrappedTraderDetector()
    trapped.add_trade({"timestamp": 1_000, "price": 100.0, "quantity": 1.0, "is_buyer_maker": False})

    sweep = SweepDetector()
    for i, price in enumerate((100.0, 101.0, 102.0), start=1):
        sweep.add_trade({"timestamp": 1_000 + i * 10, "price": price, "quantity": 0.03, "is_buyer_maker": False})

    monkeypatch.setattr("backend.indicators.orderflow.aggressive.time.time", lambda: (_ for _ in ()).throw(AssertionError("wall clock")))
    monkeypatch.setattr("backend.indicators.orderflow.trapped.time.time", lambda: (_ for _ in ()).throw(AssertionError("wall clock")))
    monkeypatch.setattr("backend.indicators.orderflow.sweep.time.time", lambda: (_ for _ in ()).throw(AssertionError("wall clock")))

    aggressive.snapshot_rolling_window("5m")
    trapped.snapshot_window("5m")
    sweep.snapshot_window("5m")
    sweep.get_all_indicators()


def test_vwap_multiperiod_rolls_week_and_month_by_sim_time() -> None:
    calc = MultiPeriodVWAPCalculator()
    calc._reset_weekly(datetime(2026, 3, 2, 0, 0, tzinfo=timezone.utc))
    calc._reset_monthly(datetime(2026, 3, 1, 0, 0, tzinfo=timezone.utc))
    calc._cum_pv_weekly = 1000.0
    calc._cum_v_weekly = 10.0
    calc._cum_pv_monthly = 2000.0
    calc._cum_v_monthly = 20.0
    calc.vwap_weekly = 100.0
    calc.vwap_monthly = 100.0

    rollover_ts_ms = int(datetime(2026, 4, 1, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    calc.update_with_trade(200.0, 2.0, rollover_ts_ms)

    assert calc._weekly_period == (2026, 14)
    assert calc._monthly_period == (2026, 4)
    assert calc.vwap_weekly == pytest.approx(200.0)
    assert calc.vwap_monthly == pytest.approx(200.0)


def test_vwap_multiperiod_cached_daily_seed_is_calendar_anchored() -> None:
    calc = MultiPeriodVWAPCalculator()
    klines = [
        {"timestamp_ms": int(datetime(2025, 12, 31, tzinfo=timezone.utc).timestamp() * 1000), "high": 100.0, "low": 90.0, "close": 95.0, "volume": 1.0},
        {"timestamp_ms": int(datetime(2026, 1, 2, tzinfo=timezone.utc).timestamp() * 1000), "high": 110.0, "low": 100.0, "close": 105.0, "volume": 1.0},
        {"timestamp_ms": int(datetime(2026, 7, 2, tzinfo=timezone.utc).timestamp() * 1000), "high": 210.0, "low": 200.0, "close": 205.0, "volume": 1.0},
    ]
    calc.load_from_cached_klines(klines)
    assert len(calc._klines_annual) == 2
    assert len(calc._klines_semiannual) == 1


def test_vwap_update_daily_same_week_same_month_preserves_trade_accumulators(monkeypatch: pytest.MonkeyPatch) -> None:
    calc = MultiPeriodVWAPCalculator()
    calc._last_ts_s = datetime(2026, 3, 11, 12, 0, tzinfo=timezone.utc).timestamp()
    calc._weekly_period = (2026, 11)
    calc._monthly_period = (2026, 3)
    calc._weekly_start = datetime(2026, 3, 9, 0, 0, tzinfo=timezone.utc)
    calc._monthly_start = datetime(2026, 3, 1, 0, 0, tzinfo=timezone.utc)
    calc._cum_pv_weekly = 1000.0
    calc._cum_v_weekly = 10.0
    calc._cum_pv2_weekly = 100_000.0
    calc._cum_pv_monthly = 2000.0
    calc._cum_v_monthly = 20.0
    calc._cum_pv2_monthly = 200_000.0
    calc.vwap_weekly = 100.0
    calc.vwap_monthly = 100.0

    async def fake_fetch(_rest, interval: str, limit: int):
        assert interval == "1d"
        return [[int(datetime(2026, 3, 11, 0, 0, tzinfo=timezone.utc).timestamp() * 1000), 0, 110, 90, 100, 5]]

    monkeypatch.setattr(calc, "_fetch_with_retry", fake_fetch)
    asyncio.run(calc.update_daily(rest_client=object()))

    assert calc._cum_pv_weekly == 1000.0
    assert calc._cum_v_weekly == 10.0
    assert calc._cum_pv_monthly == 2000.0
    assert calc._cum_v_monthly == 20.0
    assert calc._weekly_period == (2026, 11)
    assert calc._monthly_period == (2026, 3)


def test_vwap_update_with_trade_rollover_still_resets_at_boundary() -> None:
    calc = MultiPeriodVWAPCalculator()
    calc._reset_weekly(datetime(2026, 3, 9, 0, 0, tzinfo=timezone.utc))
    calc._reset_monthly(datetime(2026, 3, 1, 0, 0, tzinfo=timezone.utc))
    calc._cum_pv_weekly = 1000.0
    calc._cum_v_weekly = 10.0
    calc._cum_pv_monthly = 2000.0
    calc._cum_v_monthly = 20.0

    ts_ms = int(datetime(2026, 4, 1, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    calc.update_with_trade(200.0, 2.0, ts_ms)

    assert calc._weekly_period == (2026, 14)
    assert calc._monthly_period == (2026, 4)
    assert calc._cum_v_weekly == pytest.approx(2.0)
    assert calc._cum_v_monthly == pytest.approx(2.0)
