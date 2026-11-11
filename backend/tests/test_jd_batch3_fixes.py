from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from backend.indicators.general.open_interest import OITracker
from backend.indicators.general.price_levels import PriceLevelTracker
from backend.indicators.general.trade_activity import TradeActivityAnalyzer
from backend.indicators.general.volume_analyzer import VolumeAnalyzer
from backend.indicators.general.volume_profile import VolumeProfileCalculator


def test_volume_profile_rollover_keeps_first_trade_and_closed_bar_start() -> None:
    vp = VolumeProfileCalculator()
    first_bar_start = int(datetime(2026, 3, 10, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    second_bar_trade_ts = first_bar_start + 14_400_000 + 1_000

    vp.update_trade({"timestamp": first_bar_start + 1_000, "price": 100.0, "quantity": 1.0, "is_buyer_maker": False})
    result = vp.update_trade({"timestamp": second_bar_trade_ts, "price": 120.0, "quantity": 2.0, "is_buyer_maker": False})

    assert result["closed_bars"][0]["bar_start_ms"] == first_bar_start
    assert result["closed_bars"][0]["date_formed"] == "2026-03-10 00:00"
    indicators = vp.get_indicators()
    assert indicators["vpoc_4h"] == 120.0


def test_oi_short_history_holds_true_one_hour_window() -> None:
    tracker = OITracker(rest_client=None)
    assert tracker._history_short.maxlen == 60


def test_oi_seed_requests_full_one_hour_short_horizon() -> None:
    class _StubClient:
        def __init__(self) -> None:
            self.calls = []

        async def get_oi_history(self, period: str, limit: int):
            self.calls.append((period, limit))
            return []

    client = _StubClient()
    tracker = OITracker(rest_client=client)
    asyncio.run(tracker.seed_from_history())
    assert ("5m", 12) in client.calls


def test_oi_tracker_uses_timestamp_windows_and_aligned_price_samples() -> None:
    tracker = OITracker(rest_client=None)
    tracker._current_price = 110.0
    base_ms = int(datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
    for i in range(13):
        ts_ms = base_ms - (12 - i) * 300_000
        price = 100.0 + i
        tracker._history_short.append({"oi_current": 1000.0 + i * 10.0, "timestamp": float(ts_ms), "price": price})
    for i in range(10):
        ts_ms = base_ms - (9 - i) * 1_800_000
        tracker._history_long.append({"oi_current": 5000.0 + i * 50.0, "timestamp": float(ts_ms)})

    div = tracker._calc_divergence(oi_change_1h_pct=1.0, ts_ms=float(base_ms))
    flush = tracker._calc_flush(current_oi=1100.0, ts_ms=float(base_ms))

    assert div["type"] == "OI_UP_PRICE_UP"
    assert flush["window_minutes"] <= 5


def test_price_levels_breakout_is_not_latched_forever() -> None:
    tracker = PriceLevelTracker()
    d1 = int(datetime(2026, 3, 9, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    d2 = int(datetime(2026, 3, 10, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    # Issue #269: previous levels require the period observed from its start.
    tracker.seed_from_daily_klines([{"high": 110.0, "low": 90.0, "timestamp": d1 - 86_400_000}])
    tracker.update(100.0, d1)
    tracker.update(120.0, d1 + 60_000)
    tracker.update(100.0, d2)
    prev_high = tracker._prev_high["daily"]
    tracker.update(prev_high + 10.0, d2 + 60_000)
    tracker.on_bar_close("5m", prev_high + 5.0, prev_high + 10.0, 100.0, d2 + 300_000)

    first = tracker.get_breakout_indicators(d2 + 300_000)
    second = tracker.get_breakout_indicators(d2 + 301_000)
    assert first["price_high_daily_breakout"] is True
    assert second["price_high_daily_breakout"] is False


def test_volume_and_trade_baselines_exclude_current_closed_bar() -> None:
    va = VolumeAnalyzer()
    ta = TradeActivityAnalyzer()
    for _ in range(31):
        va.update_bar("1D", 100.0)
        ta.update_bar("1D", 10, volume_percentile=50)

    vol = va.update_bar("1D", 1000.0)
    trades = ta.update_bar("1D", 100, volume_percentile=50)

    assert vol["volume_1D_avg"] == pytest.approx(100.0)
    assert trades["trades_1D_avg"] == pytest.approx(10.0)
