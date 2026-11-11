"""Spec: odd/tasks/issue-269-price-levels-seeding.md — S1, S2 (issue #269).

Previous-period price levels must be the FULL previous calendar period or
unavailable — never a partial range accumulated since the process started.
"""
from __future__ import annotations

import math
import os

os.environ.setdefault("BINANCE_API_KEY", "test-placeholder-not-a-secret")
os.environ.setdefault("BINANCE_API_SECRET", "test-placeholder-not-a-secret")
from datetime import datetime, timedelta, timezone

import pytest

from backend.indicators.general.price_levels import PERIODS, PriceLevelTracker  # noqa: E402

DAY_MS = 86_400_000
UNAVAILABLE = 0.0


def _ms(y: int, m: int, d: int) -> int:
    return int(datetime(y, m, d, tzinfo=timezone.utc).timestamp() * 1000)


def _kline(day_ms: int) -> dict:
    """Deterministic, day-unique high/low so every max/min is identifiable."""
    n = day_ms // DAY_MS
    high = 50_000.0 + (n * 37) % 9_973
    low = high - 100.0 - (n % 11)
    return {"open": high - 50, "high": float(high), "low": float(low), "close": high - 20,
            "volume": 1.0, "timestamp": int(day_ms)}


def _klines(first_ms: int, last_ms: int, skip: set[int] = frozenset()) -> list[dict]:
    return [_kline(d) for d in range(first_ms, last_ms + 1, DAY_MS) if d not in skip]


def _hl(ks: list[dict], start_ms: int, end_ms: int) -> tuple[float, float]:
    sel = [k for k in ks if start_ms <= k["timestamp"] < end_ms]
    return max(k["high"] for k in sel), min(k["low"] for k in sel)


def _prev(ind: dict, period: str):
    return ind[f"price_prev_high_{period}"], ind[f"price_prev_low_{period}"]


R = _ms(2026, 3, 10)  # reference day (Tuesday); last closed day is 2026-03-09


def _expected_bounds() -> dict[str, tuple[int, int, int]]:
    """period -> (prev_start, cur_start, R) in ms, calendar boundaries."""
    return {
        "daily": (_ms(2026, 3, 9), R, R),
        "weekly": (_ms(2026, 3, 2), _ms(2026, 3, 9), R),
        "monthly": (_ms(2026, 2, 1), _ms(2026, 3, 1), R),
        "quarterly": (_ms(2025, 10, 1), _ms(2026, 1, 1), R),
        "semiannual": (_ms(2025, 7, 1), _ms(2026, 1, 1), R),
        "annual": (_ms(2025, 1, 1), _ms(2026, 1, 1), R),
    }


def test_seed_uses_calendar_previous_and_current_periods() -> None:
    ks = _klines(_ms(2024, 10, 1), R - DAY_MS)
    t = PriceLevelTracker()
    t.seed_from_daily_klines(ks)
    price = 55_555.5
    ind = t.update(price, R + 60_000)  # first trade of the reference day
    for period, (p0, c0, r) in _expected_bounds().items():
        assert _prev(ind, period) == _hl(ks, p0, c0), period
        if c0 < r:
            hi, lo = _hl(ks, c0, r)
            assert ind[f"price_high_{period}"] == max(hi, price), period
            assert ind[f"price_low_{period}"] == min(lo, price), period
    # daily current period starts at R: only the live trade
    assert ind["price_high_daily"] == price and ind["price_low_daily"] == price


def test_incomplete_previous_period_is_unavailable_not_partial() -> None:
    missing = _ms(2026, 2, 14)
    ks = _klines(_ms(2024, 10, 1), R - DAY_MS, skip={missing})
    t = PriceLevelTracker()
    t.seed_from_daily_klines(ks)
    ind = t.update(55_000.0, R + 60_000)
    assert _prev(ind, "monthly") == (UNAVAILABLE, UNAVAILABLE)
    b = _expected_bounds()
    assert _prev(ind, "quarterly") == _hl(ks, b["quarterly"][0], b["quarterly"][1])
    assert _prev(ind, "daily") == _hl(ks, b["daily"][0], b["daily"][1])


def test_unseeded_start_mid_day_never_publishes_partial_previous_day() -> None:
    """Issue #269 reproduction: started at 21:40, first midnight must NOT make the
    21:40–24:00 range the 'previous day'; the second midnight publishes a full day."""
    t = PriceLevelTracker()
    start = _ms(2026, 11, 10) + (21 * 60 + 40) * 60_000
    for i, p in enumerate((73_600.0, 73_955.1, 73_522.4)):
        t.update(p, start + i * 60_000)
    day2 = _ms(2026, 11, 11)
    ind = t.update(74_000.0, day2 + 1_000)
    assert _prev(ind, "daily") == (UNAVAILABLE, UNAVAILABLE)
    for p in (74_500.0, 73_100.0):
        ind = t.update(p, day2 + 3_600_000)
    ind = t.update(74_100.0, _ms(2026, 11, 12) + 1_000)
    assert _prev(ind, "daily") == (74_500.0, 73_100.0)


def test_gap_longer_than_a_period_makes_previous_unavailable() -> None:
    ks = _klines(_ms(2024, 10, 1), R - DAY_MS)
    t = PriceLevelTracker()
    t.seed_from_daily_klines(ks)
    ind = t.update(55_000.0, R + 15 * DAY_MS)  # first trade two weeks later
    assert _prev(ind, "weekly") == (UNAVAILABLE, UNAVAILABLE)
    assert _prev(ind, "daily") == (UNAVAILABLE, UNAVAILABLE)


def test_continuous_rollover_after_seed_keeps_full_previous() -> None:
    ks = _klines(_ms(2024, 10, 1), R - DAY_MS)
    t = PriceLevelTracker()
    t.seed_from_daily_klines(ks)
    t.update(60_000.0, R + 1_000)
    t.update(40_000.0, R + 2_000)
    ind = t.update(50_000.0, R + DAY_MS + 1_000)
    assert _prev(ind, "daily") == (60_000.0, 40_000.0)


def test_seed_requires_positive_timestamps() -> None:
    from backend.indicators.errors import MissingSimTimeError

    with pytest.raises(MissingSimTimeError):
        PriceLevelTracker().seed_from_daily_klines([{"high": 1.0, "low": 0.5, "timestamp": 0}])


def test_complete_but_unobserved_period_rolls_to_unavailable() -> None:
    """Seed whose last closed day is yesterday-1 (cache one day stale): the empty
    'current' day rolls over without trades — previous must be unavailable, not 0/inf."""
    t = PriceLevelTracker()
    t.seed_from_daily_klines(_klines(_ms(2024, 10, 1), R - 2 * DAY_MS))  # reference day = R-1
    ind = t.update(55_000.0, R + 60_000)
    assert _prev(ind, "daily") == (UNAVAILABLE, UNAVAILABLE)
