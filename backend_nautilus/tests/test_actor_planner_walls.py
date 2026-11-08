"""Planner wiring tests for WallActor (T1.2) + StackingActor (T2.3).

Covers spec "Additive/Gated Actor Planning, SCREENING-Only Trust Tier" (walls
+ stacking scenarios); design §7 (planner collision fix), ADR-1, ADR-4.
"""
from __future__ import annotations

from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER, plan_for_strategies
from backend_nautilus.signals.models import SignalCondition, Strategy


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


def test_non_depth_strategy_plan_unchanged_no_wall_actor():
    plan = plan_for_strategies([_strategy(_cond("orderflow", "delta", "5m"))])
    assert "WallActor" not in plan.actors
    assert plan.actors == [a for a in FULL_ACTOR_ORDER if a in plan.actors]


def test_nearest_bid_wall_pulls_in_wall_actor_not_unsupported():
    """Regression guard: `nearest_bid_wall` collides with `_DEPTH_PREFIXES`'s
    `nearest_` prefix — the explicit `_WALL_ACTOR_KEYS` check must run first."""
    plan = plan_for_strategies([_strategy(_cond("depth", "nearest_bid_wall"))], mode="precise")
    assert "WallActor" in plan.actors
    assert plan.unsupported == []


def test_all_13_wall_keys_pull_in_wall_actor():
    wall_keys = (
        "bid_walls", "ask_walls", "bid_wall_count", "ask_wall_count",
        "bid_wall_near_price", "ask_wall_near_price", "nearest_bid_wall",
        "nearest_ask_wall", "wall_dominant", "thick_wall_bid", "thick_wall_ask",
        "wall_total_bid_qty", "wall_total_ask_qty",
    )
    for key in wall_keys:
        plan = plan_for_strategies([_strategy(_cond("depth", key))], mode="precise")
        assert "WallActor" in plan.actors, f"{key} did not pull in WallActor"
        assert plan.unsupported == [], f"{key} unexpectedly unsupported"


def test_canonical_22_actor_plan_byte_identical_for_non_depth_build():
    plan = plan_for_strategies([_strategy(_cond("orderflow", "delta", "5m"))])
    canonical_prefix = [a for a in plan.actors if a in FULL_ACTOR_ORDER]
    assert canonical_prefix == [a for a in FULL_ACTOR_ORDER if a in canonical_prefix]
    assert "WallActor" not in plan.actors
    assert "DepthSnapshotActor" not in plan.actors


def test_wall_actor_appended_after_canonical_actors():
    plan = plan_for_strategies([_strategy(_cond("depth", "nearest_bid_wall"))], mode="precise")
    assert plan.actors[: len(FULL_ACTOR_ORDER)] == [
        a for a in FULL_ACTOR_ORDER if a in plan.actors
    ] or "WallActor" == plan.actors[-1]
    assert plan.actors[-1] == "WallActor"


def test_wall_actor_trust_tier_is_screening():
    plan = plan_for_strategies([_strategy(_cond("depth", "nearest_bid_wall"))], mode="precise")
    assert plan.actor_trust_tiers.get("WallActor") == "SCREENING"


# ══════════════════════════════════════════════════════════════════════════════
# StackingActor (T2.3)
# ══════════════════════════════════════════════════════════════════════════════

def test_non_depth_strategy_plan_unchanged_no_stacking_actor():
    plan = plan_for_strategies([_strategy(_cond("orderflow", "delta", "5m"))])
    assert "StackingActor" not in plan.actors
    assert plan.actors == [a for a in FULL_ACTOR_ORDER if a in plan.actors]


def test_sat_on_bid_pulls_in_stacking_actor_not_unsupported():
    """Regression guard: `sat_on_bid` collides with `_DEPTH_PREFIXES`'s
    `sat_` prefix — the explicit `_STACKING_ACTOR_KEYS` check must run first."""
    plan = plan_for_strategies([_strategy(_cond("depth", "sat_on_bid"))], mode="precise")
    assert "StackingActor" in plan.actors
    assert plan.unsupported == []


def test_refreshing_active_has_its_own_screening_actor():
    """Refreshing has one raw-L2 owner, not the unavailable stacking fallback."""
    plan = plan_for_strategies([_strategy(_cond("depth", "refreshing_active"))], mode="precise")
    assert "RefreshingActor" in plan.actors
    assert "StackingActor" not in plan.actors
    assert plan.depth_actor_trust_tiers == {"RefreshingActor": "SCREENING"}
    assert not plan.is_promotable
    assert plan.unsupported == []


def test_stacking_and_refreshing_keys_use_their_respective_actors():
    stacking_keys = (
        "stacking_bid_volume_5m", "stacking_ask_volume_5m",
        "stacking_bid_count_5m", "stacking_ask_count_5m", "stacking_dominant",
        "stacking_significant_last", "stacking_near_price", "stacking_zones",
        "stacking_direction_signal", "sat_on_bid", "sat_on_offer",
        "refreshing_levels", "refreshing_active", "refreshing_side",
    )
    for key in stacking_keys:
        plan = plan_for_strategies([_strategy(_cond("depth", key))], mode="precise")
        owner = "RefreshingActor" if key.startswith("refreshing_") else "StackingActor"
        other = "StackingActor" if owner == "RefreshingActor" else "RefreshingActor"
        assert owner in plan.actors, f"{key} did not pull in {owner}"
        assert other not in plan.actors, f"{key} has an unexpected second owner"
        assert plan.depth_actor_trust_tiers == {owner: "SCREENING"}
        assert plan.unsupported == [], f"{key} unexpectedly unsupported"


def test_canonical_actor_plan_byte_identical_for_non_depth_build_both_actors():
    """Extends T1.2's canonical-plan-intact case to cover both gated depth
    actors together (design §7)."""
    plan = plan_for_strategies([_strategy(_cond("orderflow", "delta", "5m"))])
    canonical_prefix = [a for a in plan.actors if a in FULL_ACTOR_ORDER]
    assert canonical_prefix == [a for a in FULL_ACTOR_ORDER if a in canonical_prefix]
    assert "WallActor" not in plan.actors
    assert "DepthSnapshotActor" not in plan.actors
    assert "StackingActor" not in plan.actors


def test_stacking_actor_appended_after_canonical_actors():
    plan = plan_for_strategies([_strategy(_cond("depth", "sat_on_bid"))], mode="precise")
    assert plan.actors[-1] == "StackingActor"


def test_stacking_actor_trust_tier_is_screening():
    plan = plan_for_strategies([_strategy(_cond("depth", "sat_on_bid"))], mode="precise")
    assert plan.actor_trust_tiers.get("StackingActor") == "SCREENING"
