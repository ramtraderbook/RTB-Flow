"""Issue #268 (S1): legacy delta/cvd histories must use ONE timestamp unit (ms).

Production wiring: the scheduler passes `bar_data["period_start"]` (milliseconds,
from TimeframeAggregator) to `on_period_close_sync`; the klines seeds used to
divide `k[0]` by 1000 (seconds), so `GET /api/indicators/orderflow` published a
mixed series after every restart until the seeded bars rolled out.
"""
from __future__ import annotations

import asyncio
import os

import pytest

# backend.config.Settings requires these two fields at import time; this worktree
# has no .env. Nonsecret placeholders (never real credentials) keep the test
# hermetic. setdefault: a real environment is never overridden.
os.environ.setdefault("BINANCE_API_KEY", "test-placeholder-not-a-secret")
os.environ.setdefault("BINANCE_API_SECRET", "test-placeholder-not-a-secret")

from backend.indicators.orderflow.module import OrderFlowModule  # noqa: E402

MS_FLOOR = 1_000_000_000_000
NOW_MS = 1_767_225_600_000  # 2026-01-01T00:00:00Z
TF_S = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}


class _DummyRegistry:
    def get(self, module: str, indicator: str):
        return None


class _KlinesRest:
    """Binance-shaped raw klines: k[0]=open_time ms, k[1..4]=OHLC, k[5]=vol, k[9]=taker buy."""

    async def get_klines(self, interval: str, limit: int):
        tf = {"5m": "5m", "15m": "15m", "1h": "1h", "4h": "4h", "1d": "1D"}[interval]
        step = TF_S[tf] * 1000
        rows = []
        for i in range(6):  # 5 closed + 1 forming (seed drops the last one)
            open_time = NOW_MS - (6 - i) * step
            rows.append([open_time, "90000", "90010", "89990", "90005", "12.0", open_time + step - 1,
                         "0", 100, "7.0", "0", "0"])
        return rows

    async def get_open_interest_hist(self, *a, **k):
        return []


def _bar(period_start_ms: int) -> dict:
    return {"open": 90_000.0, "high": 90_010.0, "low": 89_990.0, "close": 90_005.0, "volume": 1.0,
            "buy_volume": 0.6, "sell_volume": 0.4, "vwap": 90_000.0, "period_start": period_start_ms}


def _assert_ms_and_increasing(hist: list[dict], label: str, expected_last_ms: int, tf: str) -> None:
    assert hist, label
    ts = [float(b["timestamp"]) for b in hist]
    seconds_like = [t for t in ts if t < MS_FLOOR]
    assert not seconds_like, f"{label}: seeded bars in SECONDS mixed with ms live bars: {seconds_like[:2]} ... {ts[-2:]}"
    assert ts == sorted(ts) and len(set(ts)) == len(ts), f"{label}: not strictly increasing {ts}"
    assert ts[-1] == float(expected_last_ms)
    assert ts[-2] == float(expected_last_ms - TF_S[tf] * 1000)


@pytest.mark.parametrize("tf", ["1h", "4h"])
def test_delta_history_single_unit_after_seed_and_live_close(tf):
    module = OrderFlowModule(_DummyRegistry())
    asyncio.run(module._seed_delta_from_klines(_KlinesRest()))
    live_start = NOW_MS - TF_S[tf] * 1000  # the bar that was forming at seed time closes live
    module.on_period_close_sync(tf, _bar(live_start), float(live_start))  # scheduler passes ms
    _assert_ms_and_increasing(module.delta.get_history(tf), f"delta_history_{tf}", live_start, tf)


@pytest.mark.parametrize("tf", ["1h", "4h"])
def test_cvd_history_single_unit_after_seed_and_live_close(tf):
    module = OrderFlowModule(_DummyRegistry())
    asyncio.run(module._seed_cvd_from_klines(_KlinesRest()))
    live_start = NOW_MS - TF_S[tf] * 1000
    module.on_period_close_sync(tf, _bar(live_start), float(live_start))
    _assert_ms_and_increasing(list(module.cvd._history[tf]), f"cvd_history_{tf}", live_start, tf)
