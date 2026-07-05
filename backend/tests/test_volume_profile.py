"""Tests para Volume Profile."""
from __future__ import annotations

from datetime import datetime, timezone

from backend.indicators.general.volume_profile import (
    VolumeProfileCalculator,
    _VPCalculator,
    _KlineVPCalculator,
)


def test_weekly_profile_keeps_seed_on_monday_trade() -> None:
    """El VP 1W debe usar semana UTC real, no buckets Unix jueves-jueves."""
    vp = VolumeProfileCalculator()
    vp.seed_trade_based(
        "1W",
        [
            {
                "high": 81_200.0,
                "low": 80_900.0,
                "close": 81_100.0,
                "volume": 10.0,
            }
        ],
    )

    monday_trade_ts = int(
        datetime(2026, 5, 11, 12, 0, tzinfo=timezone.utc).timestamp() * 1000
    )

    vp.update_trade(
        {
            "timestamp": monday_trade_ts,
            "price": 81_150.0,
            "quantity": 1.0,
            "is_buyer_maker": False,
        }
    )

    indicators = vp.get_indicators()

    assert indicators["vpoc_1W"] > 0
    assert indicators["vah_1W"] > 0
    assert indicators["val_1W"] > 0


def test_vpoc_tiebreak_deterministic_by_lowest_price() -> None:
    """VPOC tie-break must resolve to the LOWEST price on exact-volume ties.

    Forensic audit (2598): `max(self._profile.items(), ...)` resolved ties by dict
    insertion/arrival order instead of price, even though `sorted_levels` (sorted
    ascending by price) was already computed and unused. Feed both engines a
    profile with two EQUAL-volume levels, inserted with the HIGHER price first —
    an insertion-order tie-break would pick 85010.0; the fixed, price-deterministic
    tie-break must pick the lower price 85000.0.
    """
    # --- _VPCalculator (trade-based path, occurrence #1) ---
    calc = _VPCalculator(timeframe="4h")
    # Insert HIGHER price first so insertion-order tie-break would pick it.
    calc.add_trade(price=85_010.0, qty=1.0, is_maker=False)
    calc.add_trade(price=85_000.0, qty=1.0, is_maker=False)

    result = calc.compute()
    assert result["vpoc"] == 85_000.0, (
        f"VPOC tie-break must pick the lowest price on exact-volume tie, got {result['vpoc']}"
    )

    # --- _KlineVPCalculator (kline-based path, occurrence #2) ---
    kcalc = _KlineVPCalculator(timeframe="1M", kline_source="kline_1h", max_klines=720)
    # Two klines with typical prices bucketing to 85010.0 and 85000.0, equal volume.
    # Insert the kline whose typical price buckets HIGHER first.
    kcalc._klines.append({"high": 85_015.0, "low": 85_005.0, "close": 85_010.0, "volume": 1.0})
    kcalc._klines.append({"high": 85_005.0, "low": 84_995.0, "close": 85_000.0, "volume": 1.0})

    kresult = kcalc._build_profile()
    assert kresult["vpoc"] == 85_000.0, (
        f"VPOC tie-break must pick the lowest price on exact-volume tie, got {kresult['vpoc']}"
    )
