"""Tests para Volume Profile."""
from __future__ import annotations

from datetime import datetime, timezone

from backend.indicators.general.volume_profile import VolumeProfileCalculator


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
