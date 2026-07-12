"""Tests para Volume Profile."""
from __future__ import annotations

from datetime import datetime, timezone

from backend.indicators.general.volume_profile import (
    VolumeProfileCalculator,
    NakedVPOCTracker,
    MAX_NAKED_VPOCS,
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


def test_value_area_state_above_inside_below() -> None:
    """value_area_state_{tf} must classify price vs VAH/VAL as ABOVE_VA/INSIDE_VA/BELOW_VA."""
    vp = VolumeProfileCalculator()

    ts_ms = int(datetime(2026, 5, 11, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)

    # Build a simple 4h profile: single bucket, so vah == val == vpoc.
    vp.update_trade(
        {"timestamp": ts_ms, "price": 90_000.0, "quantity": 1.0, "is_buyer_maker": False}
    )
    indicators = vp.get_indicators()
    vah = indicators["vah_4h"]
    val = indicators["val_4h"]

    # Price above VAH → ABOVE_VA
    vp._current_price = vah + 1000.0
    above = vp.get_indicators()
    assert above["value_area_state_4h"] == "ABOVE_VA"

    # Price below VAL → BELOW_VA
    vp._current_price = val - 1000.0
    below = vp.get_indicators()
    assert below["value_area_state_4h"] == "BELOW_VA"

    # Price inside [val, vah] → INSIDE_VA
    vp._current_price = (vah + val) / 2
    inside = vp.get_indicators()
    assert inside["value_area_state_4h"] == "INSIDE_VA"


def test_value_area_state_absent_on_warmup() -> None:
    """value_area_state_{tf} MUST be absent (not 0.0/default) when VP has no data yet."""
    vp = VolumeProfileCalculator()
    indicators = vp.get_indicators()

    for tf in ("4h", "1D", "1W", "1M", "6M", "1Y"):
        assert f"value_area_state_{tf}" not in indicators, (
            f"value_area_state_{tf} must be absent during warmup, not defaulted"
        )


def test_vpoc_three_way_tie_picks_lowest() -> None:
    """VPOC tie-break must pick the lowest price with THREE equal-volume levels.

    The 2-level tie test above only confirms `max()` picks the first element on
    a single tie boundary. This pins the same guarantee for a wider tie set,
    inserted in a non-ascending order so an insertion-order bug (not price
    order) would surface a different winner.
    """
    calc = _VPCalculator(timeframe="4h")
    # Insert middle price first, then highest, then lowest — arrival order is
    # neither ascending nor descending by price.
    calc.add_trade(price=85_010.0, qty=1.0, is_maker=False)
    calc.add_trade(price=85_020.0, qty=1.0, is_maker=False)
    calc.add_trade(price=85_000.0, qty=1.0, is_maker=False)

    result = calc.compute()
    assert result["vpoc"] == 85_000.0, (
        f"3-way exact-volume tie must pick the lowest price, got {result['vpoc']}"
    )


def test_vpoc_tie_at_profile_boundary_vah_val_ok() -> None:
    """A tie-shifted VPOC at the LOWEST bucket must not break VAH/VAL expansion.

    When the lowest-price winner of a tie sits at index 0 of `sorted_levels`,
    `dn_idx` starts at -1 before the expansion loop even runs. This pins that
    the `dn_idx >= 0` guard holds and the value-area logic still returns a
    valid, non-crashing result with the VPOC's own price as VAL (no downward
    room to expand).
    """
    calc = _VPCalculator(timeframe="4h")
    # 85000.0 and 85010.0 tie for max volume (5.0 each); 85020.0 has less (1.0).
    # Lowest price (85000.0) wins the tie and sits at the profile's lower boundary.
    for _ in range(5):
        calc.add_trade(price=85_010.0, qty=1.0, is_maker=False)
    for _ in range(5):
        calc.add_trade(price=85_000.0, qty=1.0, is_maker=False)
    calc.add_trade(price=85_020.0, qty=1.0, is_maker=False)

    result = calc.compute()
    assert result["vpoc"] == 85_000.0, (
        f"Tie-break winner must be the lowest price at the profile boundary, got {result['vpoc']}"
    )
    assert result["val"] == 85_000.0, (
        "VAL must equal the boundary VPOC price — no room to expand below it "
        f"(dn_idx guard must hold), got {result['val']}"
    )
    assert result["vah"] >= result["vpoc"], (
        f"VAH must be >= VPOC, got vah={result['vah']} vpoc={result['vpoc']}"
    )


def test_4h_naked_vpocs_never_evict_1d_naked_vpoc() -> None:
    """Ported from Nautilus (B2 fix): 4h naked VPOC churn must never evict a
    1D naked VPOC — the two timeframes now have independent FIFOs instead of
    sharing a single "daily" bucket."""
    tracker = NakedVPOCTracker()

    # Form the 1D naked VPOC FIRST.
    tracker.add(
        price=90_000.0,
        timeframe="1D",
        date_formed="2026-03-01T00:00:00+00:00",
        volume=100.0,
    )

    # Now interleave many MORE 4h naked VPOCs than the "4h" cap — far more
    # than would ever fit in a single shared FIFO(30) alongside the 1D
    # entry above.
    n_4h = MAX_NAKED_VPOCS["4h"] * 3
    for i in range(n_4h):
        tracker.add(
            price=85_000.0 + i,
            timeframe="4h",
            date_formed=f"2026-03-02T{i % 24:02d}:00:00+00:00",
            volume=10.0,
        )

    by_cat = tracker.get_all_by_category()

    # The 1D naked VPOC must still be present — untouched by 4h eviction
    # pressure — because it now lives in its OWN "daily" FIFO, independent
    # from the "4h" FIFO.
    daily_prices = [v["price"] for v in by_cat["daily"]]
    assert 90_000.0 in daily_prices, (
        "1D naked VPOC was evicted by 4h VPOC churn — storage is not "
        "independent (B2 regression)"
    )
    assert len(by_cat["daily"]) == 1

    # The "4h" FIFO itself respects its own cap independently.
    assert len(by_cat["4h"]) == MAX_NAKED_VPOCS["4h"]

    # Public "naked_vpocs_daily" output must still fold 4h+1D together
    # (external contract unchanged) — verified via VolumeProfileCalculator.
    calc = VolumeProfileCalculator()
    calc._naked = tracker
    calc._current_price = 90_000.0
    calc._current_ts_ms = 1_773_100_800_000  # 2026-03-10 (>= all date_formed above)
    result = calc.get_indicators()
    merged_prices = {v["price"] for v in result["naked_vpocs_daily"]}
    assert 90_000.0 in merged_prices, (
        "naked_vpocs_daily public output must still include the 1D VPOC "
        "even though storage is split internally"
    )
    assert len(result["naked_vpocs_daily"]) == 1 + MAX_NAKED_VPOCS["4h"]
