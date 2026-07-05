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
the volume threshold `2 * median(dominant_volumes)`, not by the ratio), so
a finite sentinel that clearly signals "fully one-sided" is sufficient —
no calc semantics depend on its exact value.
"""
from __future__ import annotations

import json
import math

from backend_nautilus.indicators.orderflow.aggtrade_extras import (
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

    # Must not raise ValueError("Out of range float values are not JSON compliant")
    serialized = json.dumps(
        {"poi_buy_zones_5m": buy_zones, "poi_sell_zones_5m": sell_zones},
        allow_nan=False,
    )
    assert "Infinity" not in serialized
