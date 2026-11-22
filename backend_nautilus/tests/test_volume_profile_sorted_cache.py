"""Volume Profile sorted-level and node caches must never change a published value.

The caches only avoid re-sorting an unchanged bucket set. These tests pin the
invalidation cases that matter, including a rebuild that keeps the same number
of buckets with different prices (a stale cache would pass a length check).
"""
from __future__ import annotations

import random

from backend_nautilus.indicators.general.volume_profile import (
    NakedVPOCTracker,
    _classify_shape,
    _find_nearest_nodes,
    _KlineVPCalculator,
    _VPCalculator,
)


def _kline(price: float, volume: float) -> dict:
    return {"high": price + 5, "low": price - 5, "close": price, "volume": volume}


def _fresh_compute(calc) -> dict:
    """Same calculation with the cache cleared, i.e. the plain sorted() path."""
    calc._levels_cache = None
    if isinstance(calc, _KlineVPCalculator):
        return calc._compute()
    return calc.compute(include_profile=True)


def test_kline_rebuild_with_same_bucket_count_uses_new_prices():
    calc = _KlineVPCalculator("1M", "kline_1h", max_klines=720)
    calc.update_from_klines_1h([_kline(1000, 5), _kline(1100, 9), _kline(1200, 3)])
    first = calc.get_current()
    calc.nearest_nodes(1100.0)
    # Same three buckets in count, different prices and volumes.
    calc.update_from_klines_1h([_kline(2000, 2), _kline(2100, 1), _kline(2200, 8)])
    got = calc.get_current()
    assert got != first
    assert got == _fresh_compute(calc)
    for price in (1990.0, 2100.0, 2210.0):
        assert calc.nearest_nodes(price) == _find_nearest_nodes(calc._profile, price)


def test_kline_nearest_nodes_matches_uncached_scan():
    rng = random.Random(3)
    calc = _KlineVPCalculator("6M", "kline_1d", max_klines=180)
    for _ in range(20):
        calc.update_from_klines_1d([_kline(rng.randrange(900, 1300), rng.random() * 9 + 0.1)
                                    for _ in range(rng.randrange(1, 40))])
        for price in (0.0, 950.0, 1100.0, 1100.5, 1290.0):
            assert calc.nearest_nodes(price) == _find_nearest_nodes(calc._profile, price)


def test_trade_profile_cache_follows_new_buckets_seeds_and_bar_close():
    rng = random.Random(11)
    calc = _VPCalculator("4h")
    for step in range(400):
        if step % 97 == 0:
            calc.seed_from_klines([_kline(rng.randrange(900, 1100), rng.random() + 0.1)
                                   for _ in range(rng.randrange(1, 12))])
        if step % 151 == 150:
            calc.on_bar_close()
        calc.add_trade(rng.randrange(900, 1100) + rng.random(), rng.random(), rng.random() < 0.5)
        got = calc.compute(include_profile=True)
        levels = calc._sorted_levels()
        assert levels == sorted(calc._profile.items())
        assert got == _fresh_compute(calc)
        if got:
            for price in (950.0, 1000.0, 1050.5):
                assert (_find_nearest_nodes(calc._profile, price, levels)
                        == _find_nearest_nodes(calc._profile, price))
            assert (_classify_shape(calc._profile, got["vpoc"], levels)
                    == _classify_shape(calc._profile, got["vpoc"]))


def test_seed_with_same_bucket_count_uses_new_prices():
    calc = _VPCalculator("1D")
    calc.seed_from_klines([_kline(1000, 5), _kline(1100, 9), _kline(1200, 3)])
    first = calc.compute()
    calc.seed_from_klines([_kline(2000, 2), _kline(2100, 1), _kline(2200, 8)])
    got = calc.compute()
    assert got != first
    assert got == _fresh_compute(calc)


def _reference_check_touched(tracker, current_price):
    removed, remaining = [], {}
    for category, vpocs in tracker._vpocs.items():
        still_valid = []
        for vpoc in vpocs:
            tol = tracker._get_tolerance(vpoc["timeframe"], vpoc["price"])
            (removed if abs(current_price - vpoc["price"]) <= tol else still_valid).append(vpoc)
        remaining[category] = still_valid
    return removed, remaining


def test_check_touched_matches_tolerance_method_at_boundaries():
    for tf in ("4h", "1D", "1W", "1M", "6M", "1Y", "unknown"):
        price = 90123.45
        tol = NakedVPOCTracker()._get_tolerance(tf, price)
        for current in (price - tol, price + tol, price + tol * 1.0000001, price - tol * 1.0000001):
            a, b = NakedVPOCTracker(), NakedVPOCTracker()
            for t in (a, b):
                t.add(price, tf, "2026-03-09", 10.0)
                t.add(price + 500, "1D", "2026-03-09", 3.0)
            expected = _reference_check_touched(a, current)
            assert b.check_touched(current) == expected
            assert b._vpocs == expected[1]


def test_check_touched_removes_a_vpoc_at_exactly_the_tolerance():
    # 90000 * 0.0005 == 45.0 and 90045 - 90000 == 45.0 exactly: the touch is inclusive.
    tracker = NakedVPOCTracker()
    tracker.add(90000.0, "1D", "2026-03-09", 10.0)
    removed, remaining = tracker.check_touched(90045.0)
    assert [v["price"] for v in removed] == [90000.0]
    assert remaining["daily"] == []
