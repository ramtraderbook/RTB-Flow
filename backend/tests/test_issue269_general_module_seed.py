"""Spec: odd/tasks/issue-269-price-levels-seeding.md — S3 (issue #269).

Legacy GeneralModule seeds PriceLevels from CLOSED daily klines only: the
REST path requests enough history (limit=1000) and drops Binance's forming
kline; the SQLite fallback drops its last (possibly partial) cached kline and
accepts the cache's ``timestamp_ms`` key.
"""
from __future__ import annotations

import asyncio
import os

os.environ.setdefault("BINANCE_API_KEY", "test-placeholder-not-a-secret")
os.environ.setdefault("BINANCE_API_SECRET", "test-placeholder-not-a-secret")

from backend.indicators.general.module import GeneralModule  # noqa: E402

DAY_MS = 86_400_000
TODAY_MS = 1_773_100_800_000  # 2026-03-10 00:00 UTC (forming day)


def _raw(day_ms: int, high: float, low: float) -> list:
    return [day_ms, "1", str(high), str(low), "1", "10", day_ms + DAY_MS - 1, "0", 100, "5", "0", "0"]


class _FakeRest:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def get_klines(self, interval: str, limit: int):
        self.calls.append({"interval": interval, "limit": limit})
        rows = [_raw(TODAY_MS - (limit - 1 - i) * DAY_MS, 60_000.0 + i, 50_000.0 + i) for i in range(limit - 1)]
        rows.append(_raw(TODAY_MS, 99_999.0, 1.0))  # forming day: extreme values must never leak
        return rows


class _FakeDb:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    async def load_vwap_klines(self, limit: int = 365):
        return self._rows[-limit:]


def test_rest_seed_requests_1000_days_and_ignores_forming_kline() -> None:
    rest = _FakeRest()
    module = GeneralModule(rest)
    asyncio.run(module._load_klines_history())

    assert rest.calls and rest.calls[0] == {"interval": "1d", "limit": 1000}
    t = module.price_levels
    ind = t.update(70_000.0, TODAY_MS + 60_000)
    yesterday_i = 1000 - 2
    assert ind["price_prev_high_daily"] == 60_000.0 + yesterday_i
    assert ind["price_prev_low_daily"] == 50_000.0 + yesterday_i
    for period in ("weekly", "monthly", "quarterly", "semiannual", "annual"):
        assert ind[f"price_prev_high_{period}"] not in (0.0, 99_999.0), period
        assert ind[f"price_prev_low_{period}"] not in (0.0, 1.0), period
    assert module._cached_klines_1d and len(module._cached_klines_1d) == 365, "other consumers keep 365 days"


def test_sqlite_fallback_drops_last_cached_kline_and_reads_timestamp_ms() -> None:
    rows = [
        {"timestamp_ms": TODAY_MS - (40 - i) * DAY_MS, "open": 1.0, "high": 60_000.0 + i,
         "low": 50_000.0 + i, "close": 1.0, "volume": 1.0}
        for i in range(40)
    ]
    rows[-1]["high"], rows[-1]["low"] = 99_999.0, 1.0  # partial last day cached earlier
    module = GeneralModule(_FakeRest())
    module.set_database(_FakeDb(rows))
    asyncio.run(module._init_vwap_from_cache())

    ind = module.price_levels.update(70_000.0, TODAY_MS - DAY_MS + 60_000)  # day of the dropped kline
    assert ind["price_prev_high_daily"] == 60_000.0 + 38
    assert ind["price_prev_low_daily"] == 50_000.0 + 38
    assert ind["price_high_daily"] == 70_000.0 and ind["price_low_daily"] == 70_000.0
