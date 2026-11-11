"""Spec: odd/tasks/issue-270-volume-profile-history.md — S1, S2 (legacy engine).

Issue #270 reproduction: after a restart mid-day the legacy 1D volume profile
was seeded with the last 24 hourly klines (yesterday included), so the daily
VPOC/VAL fell below the day's traded low. Now each trade-based TF is seeded
only with CLOSED klines of its current calendar bar; 6M/1Y refresh at the
daily close with closed daily klines.
"""
from __future__ import annotations

import asyncio
import os

os.environ.setdefault("BINANCE_API_KEY", "test-placeholder-not-a-secret")
os.environ.setdefault("BINANCE_API_SECRET", "test-placeholder-not-a-secret")

from backend.indicators.general.module import GeneralModule  # noqa: E402

MIN = 60_000
H = 3_600_000
DAY = 86_400_000
RESTART = 1_794_346_800_000 - 1_794_346_800_000 % DAY + (15 * 60 + 46) * MIN  # 15:46 UTC
TODAY = RESTART - RESTART % DAY


def _row(ts: int, price: float, vol: float = 1.0) -> list:
    return [ts, str(price), str(price + 1), str(price - 1), str(price), str(vol), ts + MIN - 1, "0", 10, "0.5", "0", "0"]


class _Rest:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    async def get_klines(self, interval: str, limit: int):
        self.calls.append((interval, limit))
        step = {"5m": 5 * MIN, "1h": H, "1d": DAY}[interval]
        forming = RESTART - RESTART % step
        rows = []
        for i in range(limit):
            ts = forming - (limit - 1 - i) * step
            # Yesterday trades far below today's range with huge volume (the #270 trap)
            price, vol = (73_000.0, 50.0) if ts < TODAY else (74_500.0, 1.0)
            rows.append(_row(ts, price, vol))
        rows[-1] = _row(forming, 99_000.0, 999.0)  # forming kline: must never be used
        return rows


def test_restart_seed_keeps_daily_profile_inside_todays_bars() -> None:
    rest = _Rest()
    module = GeneralModule(rest)
    asyncio.run(module._seed_vp_trade_based())
    vp = module.volume_profile
    one_d = vp._trade_calcs["1D"].compute()
    assert one_d and one_d["vpoc"] >= 74_490.0 and one_d["val"] >= 74_490.0, one_d
    assert vp._bar_starts["1D"] == TODAY
    four_h = vp._trade_calcs["4h"].compute()
    assert vp._bar_starts["4h"] == RESTART - RESTART % (4 * H)
    assert four_h and 99_000.0 > four_h["vah"]
    one_w = vp._trade_calcs["1W"].compute()
    assert one_w and one_w["vah"] < 99_000.0  # week includes yesterday (Monday-based), never the forming bar
    assert ("5m", 289) in rest.calls and ("1h", 169) in rest.calls


def test_daily_close_refreshes_6m_1y_with_closed_daily_klines() -> None:
    rest = _Rest()
    module = GeneralModule(rest)
    asyncio.run(module._refresh_vp_klines_1d())
    assert ("1d", 366) in rest.calls
    six_m = module.volume_profile._kline_calcs["6M"].get_current()
    assert six_m and six_m["vah"] < 99_000.0
