"""Planner wiring tests for LayeringActor (Phase 4, raw-L2 depth feed pilot).

Covers spec "DEPTH_ACTORS additive extension preserves Cribado guard" (design
D1/§7). Mirrors `test_actor_planner_walls.py`'s WallActor/StackingActor
pattern for the new `LayeringActor` + the `RAW_L2_ACTORS` /
`_BUCKETED_DEPTH_ACTORS` feed-routing split.
"""
from __future__ import annotations

from backend_nautilus.backtest.actor_planner import (
    DEPTH_ACTORS,
    FULL_ACTOR_ORDER,
    RAW_L2_ACTORS,
    _BUCKETED_DEPTH_ACTORS,
    plan_for_strategies,
)
from backend_nautilus.signals.models import SignalCondition, Strategy

_LAYERING_KEYS = (
    "layering_static_bid", "layering_static_ask",
    "layering_static_bid_levels", "layering_static_ask_levels",
    "layering_static_bid_qty", "layering_static_ask_qty",
    "layering_dynamic_active", "layering_dynamic_side",
    "layering_dynamic_direction", "layering_dynamic_moves",
    "layering_signal",
)


def _strategy(*conditions: SignalCondition) -> Strategy:
    return Strategy(
        name="test",
        version="1.0",
        description="",
        direction="LONG",
        required_conditions=list(conditions),
    )


def _cond(module: str, indicator: str, timeframe: str | None = None) -> SignalCondition:
    return SignalCondition(
        module=module,
        indicator=indicator,
        timeframe=timeframe,
        operator=">",
        value=0,
        description="test",
    )


def test_non_depth_strategy_plan_unchanged_no_layering_actor():
    plan = plan_for_strategies([_strategy(_cond("orderflow", "delta", "5m"))])
    assert "LayeringActor" not in plan.actors
    assert plan.actors == [a for a in FULL_ACTOR_ORDER if a in plan.actors]


def test_layering_signal_pulls_in_layering_actor_not_unsupported():
    """Regression guard: `layering_signal` is LITERALLY a whole-key entry in
    `_DEPTH_PREFIXES` (the `layering_` prefix) — the explicit
    `_LAYERING_ACTOR_KEYS` check must run first, mirroring the exhaustion/
    wall/stacking precedent."""
    plan = plan_for_strategies([_strategy(_cond("depth", "layering_signal"))], mode="precise")
    assert "LayeringActor" in plan.actors
    assert plan.unsupported == []


def test_all_11_layering_keys_pull_in_layering_actor():
    for key in _LAYERING_KEYS:
        plan = plan_for_strategies([_strategy(_cond("depth", key))], mode="precise")
        assert "LayeringActor" in plan.actors, f"{key} did not pull in LayeringActor"
        assert plan.unsupported == [], f"{key} unexpectedly unsupported"


def test_canonical_actor_plan_byte_identical_for_non_depth_build_with_layering():
    plan = plan_for_strategies([_strategy(_cond("orderflow", "delta", "5m"))])
    canonical_prefix = [a for a in plan.actors if a in FULL_ACTOR_ORDER]
    assert canonical_prefix == [a for a in FULL_ACTOR_ORDER if a in canonical_prefix]
    assert "LayeringActor" not in plan.actors


def test_layering_actor_appended_after_canonical_actors():
    plan = plan_for_strategies([_strategy(_cond("depth", "layering_signal"))], mode="precise")
    assert plan.actors[-1] == "LayeringActor"


def test_layering_actor_trust_tier_is_screening():
    plan = plan_for_strategies([_strategy(_cond("depth", "layering_signal"))], mode="precise")
    assert plan.actor_trust_tiers.get("LayeringActor") == "SCREENING"


def test_layering_actor_counts_as_depth_actor_trust_tier():
    """The Cribado fail-closed guard (`_raise_if_depth_actors_required`) reads
    `depth_actor_trust_tiers` — LayeringActor must be part of it (additive
    DEPTH_ACTORS extension, design invariant A)."""
    plan = plan_for_strategies([_strategy(_cond("depth", "layering_signal"))], mode="precise")
    assert plan.depth_actor_trust_tiers.get("LayeringActor") == "SCREENING"


# ══════════════════════════════════════════════════════════════════════════════
# RAW_L2_ACTORS / _BUCKETED_DEPTH_ACTORS feed-routing split (Phase 3 dependency)
# ══════════════════════════════════════════════════════════════════════════════

def test_raw_l2_actors_include_registered_exact_price_detectors():
    assert RAW_L2_ACTORS == frozenset({
        "LayeringActor", "PullingActor", "SpoofingActor", "FlippingActor", "LTHTActor",
        "PassiveAbsorptionActor", "PayMovementActor", "RefreshingActor",
    })


def test_bucketed_depth_actors_excludes_layering():
    assert RAW_L2_ACTORS.issubset(DEPTH_ACTORS)
    assert _BUCKETED_DEPTH_ACTORS == DEPTH_ACTORS - RAW_L2_ACTORS
    assert "LayeringActor" not in _BUCKETED_DEPTH_ACTORS
    assert {"DepthSnapshotActor", "WallActor", "StackingActor", "ExhaustionActor"} <= _BUCKETED_DEPTH_ACTORS


def test_layering_only_plan_routes_to_raw_l2_not_bucketed():
    plan = plan_for_strategies([_strategy(_cond("depth", "layering_signal"))], mode="precise")
    actor_set = set(plan.actors)
    assert actor_set & RAW_L2_ACTORS == {"LayeringActor"}
    assert actor_set & _BUCKETED_DEPTH_ACTORS == set()


def test_dom_only_plan_routes_to_bucketed_not_raw_l2():
    plan = plan_for_strategies([_strategy(_cond("depth", "dom_mid_price"))], mode="precise")
    actor_set = set(plan.actors)
    assert actor_set & _BUCKETED_DEPTH_ACTORS == {"DepthSnapshotActor"}
    assert actor_set & RAW_L2_ACTORS == set()
