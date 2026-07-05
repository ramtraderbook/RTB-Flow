"""Pins the forensic-audit fix for the aggtrade_extras POI zone ratio.

Bug: `_zone()` set `ratio = float("inf")` for a fully one-sided zone
(passive == 0, i.e. a $10 bin that traded 100% buyer-aggressive or 100%
seller-aggressive) and deliberately kept it un-rounded/un-sanitized. That
`inf` flows straight into `poi_buy_zones_*` / `poi_sell_zones_*`. It is
currently LATENT (no REST route serves `poi_*` yet) but must not reach a
JSON boundary once POI zones are surfaced to the UI — the same class of bug
fixed for the Imbalance indicator (see test_imbalance_diagonal_fix.py),
where a raw `float("inf")` reaching a FastAPI route serializes to HTTP 500
under `allow_nan=False`.

The ratio is DISPLAY-ONLY for POI zones (zone emission is gated purely by
the volume threshold `2 * median(dominant_volumes)`, not by the ratio).
`POI_PURE_SIDE_RATIO` is an arbitrary finite sentinel, NOT an upper bound
of real ratios (a near-one-sided zone with dust on the passive side can
exceed it) — no calc semantics depend on its exact value, but it must not
be treated as "largest possible ratio" if ever consumed for
sorting/thresholding.
"""
from __future__ import annotations

import json
import math

from backend_nautilus.indicators.orderflow.aggtrade_extras import (
    POI_PURE_SIDE_RATIO,
    AggTradeOrderFlowExtrasCalculator,
)


def _trade(price: float, quantity: float, *, buyer_aggressive: bool) -> dict:
    return {
        "price": price,
        "quantity": quantity,
        "is_buyer_maker": not buyer_aggressive,
    }


def test_pure_one_sided_poi_zone_ratio_is_finite_and_json_safe() -> None:
    """A $10 bin that traded 100% buyer-aggressive (sell_vol == 0) large
    enough to clear the POI zone-emission threshold must be emitted with a
    FINITE ratio, and the whole zones payload must survive
    json.dumps(..., allow_nan=False) — mirroring the Imbalance fix."""
    calc = AggTradeOrderFlowExtrasCalculator()

    # Baseline two-sided levels: sets a small median for dominant_volumes
    # so the one-sided sweep below clearly clears 2x that median.
    for level in range(10):
        calc.add_trade(_trade(84_000.0 + level * 10.0, 0.5, buyer_aggressive=True))
        calc.add_trade(_trade(84_000.0 + level * 10.0, 0.5, buyer_aggressive=False))

    # Fully one-sided sweep at a single $10 bin outside the baseline range:
    # only buyer-aggressive volume, zero seller-aggressive volume at that
    # bin -> passive == 0.
    calc.add_trade(_trade(84_200.0, 5.0, buyer_aggressive=True))

    snap = calc.close_period("5m")
    buy_zones = snap["poi_buy_zones_5m"]
    sell_zones = snap["poi_sell_zones_5m"]

    assert len(buy_zones) == 1, f"Expected the one-sided sweep to emit exactly one buy zone, got {buy_zones}"
    zone = buy_zones[0]
    assert zone["price"] == 84_200.0
    assert zone["sell_vol"] == 0.0

    for z in buy_zones + sell_zones:
        assert math.isfinite(z["ratio"]), f"POI zone ratio must be finite, got {z['ratio']!r} in {z}"

    # Pin the sentinel value itself so a silent change (e.g. to 0.0 or -1)
    # is caught by this test instead of only "is it finite".
    assert zone["ratio"] == POI_PURE_SIDE_RATIO, (
        f"Pure one-sided zone ratio must equal the POI_PURE_SIDE_RATIO "
        f"sentinel ({POI_PURE_SIDE_RATIO}), got {zone['ratio']!r}"
    )

    # Must not raise ValueError("Out of range float values are not JSON compliant")
    serialized = json.dumps(
        {"poi_buy_zones_5m": buy_zones, "poi_sell_zones_5m": sell_zones},
        allow_nan=False,
    )
    assert "Infinity" not in serialized


def test_two_sided_poi_zone_ratio_matches_dominant_over_passive() -> None:
    """A normal two-sided POI zone (passive > 0) must expose
    ratio == dominant_vol / passive_vol exactly, pinning the normal-branch
    math in `_zone()` (as opposed to the pure-side sentinel branch covered
    above)."""
    calc = AggTradeOrderFlowExtrasCalculator()

    # Baseline two-sided levels: sets a small median for dominant_volumes
    # so the imbalanced level below clearly clears 2x that median.
    for level in range(10):
        calc.add_trade(_trade(84_000.0 + level * 10.0, 0.5, buyer_aggressive=True))
        calc.add_trade(_trade(84_000.0 + level * 10.0, 0.5, buyer_aggressive=False))

    # Imbalanced two-sided level: dominant (buy) = 4.0, passive (sell) = 2.0
    # -> ratio == 2.0 exactly. Well above the 2x-median threshold so the
    # zone is guaranteed to emit.
    calc.add_trade(_trade(84_200.0, 4.0, buyer_aggressive=True))
    calc.add_trade(_trade(84_200.0, 2.0, buyer_aggressive=False))

    snap = calc.close_period("5m")
    buy_zones = snap["poi_buy_zones_5m"]

    matching = [z for z in buy_zones if z["price"] == 84_200.0]
    assert len(matching) == 1, f"Expected exactly one buy zone at 84200.0, got {buy_zones}"
    zone = matching[0]
    assert zone["buy_vol"] == 4.0
    assert zone["sell_vol"] == 2.0
    assert abs(zone["ratio"] - 2.0) < 1e-9, f"Expected ratio == 2.0, got {zone['ratio']!r}"
