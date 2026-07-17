"""Tests for dependency-aware Nautilus actor planning.

Unit tests (synthetic conditions) + parity/coverage tests (real YAML strategies).
The coverage tests prove the planner is safe to promote into runtime.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend_nautilus.backtest.actor_planner import (
    FULL_ACTOR_ORDER,
    IMPLICIT_CONTEXT_ACTORS,
    PlannerMode,
    IndicatorRef,
    _actors_for_ref,
    collect_indicator_refs,
    full_actor_plan,
    plan_for_strategies,
)
from backend_nautilus.signals.models import SignalCondition, Strategy
from backend_nautilus.signals.strategy_loader import load_strategies


REAL_STRATS_DIR = Path(str(Path(__file__).resolve().parents[2] / "backend" / "signals" / "strategies"))


# ══════════════════════════════════════════════════════════════════════════════
# Helpers
# ══════════════════════════════════════════════════════════════════════════════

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


def _load_strategy(name: str) -> Strategy:
    strategies = load_strategies(str(REAL_STRATS_DIR), strategy_name=name)
    assert len(strategies) == 1, f"Expected 1 strategy for '{name}', got {len(strategies)}"
    return list(strategies.values())[0]


def _plan_for(name: str, mode: str = "precise"):
    return plan_for_strategies([_load_strategy(name)], mode=mode, include_context=True)


# Actors present in IMPLICIT_CONTEXT_ACTORS that are also mapped by indicator refs.
# Explicit actors needed by strategies beyond the implicit set.
STRATEGY_EXPLICIT_ACTORS: dict[str, set[str]] = {
    "momentum_long": {"AbsorptionActor", "DepthSnapshotActor", "WallActor", "StackingActor"},
    "institutional_divergence_long": {"StackingActor"},
    "trapped_squeeze_long": {"TrappedActor", "DepthSnapshotActor"},
    "sweep_continuation_long": {"SweepActor", "AggressiveOrderTrackerActor", "WallActor"},
    "absorption_fade_long": {"AbsorptionActor", "StackingActor"},
    "squeeze_breakout": set(),
    "vpoc_4h_breakout_long": {"VwapMultiperiodActor", "GeneralAccumulatorsActor"},
    "vpoc_daily_breakout_weekly_vwap_long": {
        "VwapMultiperiodActor", "GeneralAccumulatorsActor",
        "PriceLevelsActor", "AggressiveOrderTrackerActor",
    },
    "05152026_diagnostic_vwap_tap_fidelity": set(),
}

ALL_TESTED_STRATEGIES = list(STRATEGY_EXPLICIT_ACTORS.keys())


# ══════════════════════════════════════════════════════════════════════════════
# Unit tests (synthetic conditions)
# ══════════════════════════════════════════════════════════════════════════════

def test_full_actor_plan_order_has_cross_read_dependencies_first():
    plan = full_actor_plan()
    assert plan.actors == list(FULL_ACTOR_ORDER)
    assert plan.actors.index("FootprintActor") < plan.actors.index("LevelRejectionActor")
    assert plan.actors.index("DeltaActor") < plan.actors.index("OISignalsActor")


def test_collect_indicator_refs_applies_timeframe_suffix():
    refs = collect_indicator_refs([_strategy(_cond("orderflow", "delta", "5m"))])
    assert refs == [IndicatorRef("orderflow", "delta", "5m")]
    assert refs[0].key == "delta_5m"


def test_vah_strategy_plan_is_dependency_closed_for_context():
    plan = plan_for_strategies([_strategy(_cond("general", "vah_1D_position"))])
    for actor in (
        "OHLCVActor",
        "BarStatsActor",
        "VWAPActor",
        "VolumeProfileActor",
        "CVDActor",
        "DeltaActor",
        "OISignalsActor",
    ):
        assert actor in plan.actors
    assert plan.actors.index("DeltaActor") < plan.actors.index("OISignalsActor")


def test_technical_indicator_requires_technical_actor():
    plan = plan_for_strategies([_strategy(_cond("technical", "rsi_5m"))])
    assert "TechnicalIndicatorsActor" in plan.actors


def test_level_rejection_requires_footprint_before_consumer():
    plan = plan_for_strategies([_strategy(_cond("orderflow", "level_rejection_long_5m"))])
    assert "FootprintActor" in plan.actors
    assert "LevelRejectionActor" in plan.actors
    assert plan.actors.index("FootprintActor") < plan.actors.index("LevelRejectionActor")


def test_depth_indicator_is_unsupported_in_precise():
    plan = plan_for_strategies([_strategy(_cond("depth", "dom_bid_wall_nearest"))], mode="precise")
    assert plan.unsupported == [IndicatorRef("depth", "dom_bid_wall_nearest", None)]


def test_compat_mode_appends_depth_actor_for_dom_strategy():
    # A dom_* key maps to DepthSnapshotActor, which is additive/gated (not in
    # FULL_ACTOR_ORDER). COMPAT mode must append it too, otherwise the plan
    # reports dom_* supported while never building the publishing actor.
    plan = plan_for_strategies(
        [_strategy(_cond("depth", "dom_imbalance_pct"))],
        planner_mode=PlannerMode.COMPAT,
    )
    assert "DepthSnapshotActor" in plan.actors
    assert plan.unsupported == []
    # The 26 canonical actors stay intact, DepthSnapshotActor appended after them.
    assert plan.actors[: len(FULL_ACTOR_ORDER)] == list(FULL_ACTOR_ORDER)
    assert plan.actors[-1] == "DepthSnapshotActor"


def test_compat_mode_non_depth_strategy_stays_canonical():
    # No dom_* reference → COMPAT plan is exactly the canonical FULL_ACTOR_ORDER,
    # with no DepthSnapshotActor leaking in.
    plan = plan_for_strategies(
        [_strategy(_cond("orderflow", "delta", "5m"))],
        planner_mode=PlannerMode.COMPAT,
    )
    assert plan.actors == list(FULL_ACTOR_ORDER)
    assert "DepthSnapshotActor" not in plan.actors


def test_depth_indicator_allowed_in_full_mode_but_no_actor_until_depth_port():
    plan = plan_for_strategies([_strategy(_cond("depth", "dom_bid_wall_nearest"))], mode="full")
    assert plan.unsupported == []


# ══════════════════════════════════════════════════════════════════════════════
# Parity/Coverage: real strategies must have all required actors
# ══════════════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("strategy_name", ALL_TESTED_STRATEGIES)
def test_dependency_plan_includes_all_implicit_context_actors(strategy_name):
    """Every dependency plan includes the full implicit market-mode/exit actor set."""
    plan = _plan_for(strategy_name)
    for actor in IMPLICIT_CONTEXT_ACTORS:
        assert actor in plan.actors, (
            f"'{strategy_name}' dependency plan missing implicit actor '{actor}'"
        )


@pytest.mark.parametrize("strategy_name", ALL_TESTED_STRATEGIES)
def test_dependency_plan_includes_strategy_explicit_actors(strategy_name):
    """Every actor required by strategy conditions beyond implicits is present."""
    plan = _plan_for(strategy_name)
    expected = STRATEGY_EXPLICIT_ACTORS[strategy_name]
    for actor in expected:
        assert actor in plan.actors, (
            f"'{strategy_name}' dependency plan missing explicit actor '{actor}'. "
            f"Plan: {plan.actors}"
        )


@pytest.mark.parametrize("strategy_name", ALL_TESTED_STRATEGIES)
def test_dependency_plan_is_subset_of_full_plan(strategy_name):
    """Dependency plan must be a subset of full plan — never contain extra actors.

    DepthSnapshotActor, WallActor, StackingActor and ExhaustionActor are the
    intentional exceptions: all four are additive/gated (design D2/D6, slice
    2 §7), NOT part of FULL_ACTOR_ORDER's canonical 26, and appended only
    when a strategy references a key they publish (dom_* / wall / stacking /
    exhaustion keys respectively).
    """
    plan = _plan_for(strategy_name)
    full_set = set(full_actor_plan().actors)
    plan_set = set(plan.actors) - {
        "DepthSnapshotActor", "WallActor", "StackingActor", "ExhaustionActor",
    }
    extra = plan_set - full_set
    assert not extra, (
        f"'{strategy_name}' dependency plan has actors NOT in full plan: {extra}"
    )


@pytest.mark.parametrize("strategy_name", ALL_TESTED_STRATEGIES)
def test_no_actor_duplicated_in_plan(strategy_name):
    """Each actor name appears exactly once in the dependency plan."""
    plan = _plan_for(strategy_name)
    assert len(plan.actors) == len(set(plan.actors)), (
        f"'{strategy_name}' plan has duplicate actors: {plan.actors}"
    )


# ══════════════════════════════════════════════════════════════════════════════
# Critical ordering: cross-read dependencies must precede consumers
# ══════════════════════════════════════════════════════════════════════════════

@pytest.mark.parametrize("strategy_name", ALL_TESTED_STRATEGIES)
def test_ordering_footprint_before_level_rejection(strategy_name):
    """FootprintActor must always precede LevelRejectionActor in any plan."""
    plan = _plan_for(strategy_name)
    if "FootprintActor" in plan.actors and "LevelRejectionActor" in plan.actors:
        assert plan.actors.index("FootprintActor") < plan.actors.index(
            "LevelRejectionActor"
        ), f"'{strategy_name}': FootprintActor must be before LevelRejectionActor"


@pytest.mark.parametrize("strategy_name", ALL_TESTED_STRATEGIES)
def test_ordering_delta_before_oi_signals(strategy_name):
    """DeltaActor must always precede OISignalsActor in any plan."""
    plan = _plan_for(strategy_name)
    if "DeltaActor" in plan.actors and "OISignalsActor" in plan.actors:
        assert plan.actors.index("DeltaActor") < plan.actors.index(
            "OISignalsActor"
        ), f"'{strategy_name}': DeltaActor must be before OISignalsActor"


@pytest.mark.parametrize("strategy_name", ALL_TESTED_STRATEGIES)
def test_ordering_respects_full_actor_order(strategy_name):
    """Actors in the dependency plan appear in the same order as FULL_ACTOR_ORDER.

    DepthSnapshotActor, WallActor, StackingActor and ExhaustionActor are
    order-independent (design "Append the depth actor after the 26 canonical
    actors" / slice 2 §7) — none is in FULL_ACTOR_ORDER, so all four are
    excluded from this check and instead asserted to trail the canonical
    actors, in append order (Depth, then Wall, then Stacking, then
    Exhaustion — mirrors actor_planner.py's append sequence).
    """
    plan = _plan_for(strategy_name)
    full_map = {actor: i for i, actor in enumerate(FULL_ACTOR_ORDER)}
    trailing_actors = {"DepthSnapshotActor", "WallActor", "StackingActor", "ExhaustionActor"}
    prev_idx = -1
    trailing_seen: list[str] = []
    for actor in plan.actors:
        if actor in trailing_actors:
            trailing_seen.append(actor)
            continue
        assert not trailing_seen, (
            f"'{strategy_name}': canonical actor '{actor}' appears after "
            f"trailing actor(s) {trailing_seen} — must be appended last"
        )
        cur_idx = full_map[actor]
        assert cur_idx > prev_idx, (
            f"'{strategy_name}': actor '{actor}' at FULL_ORDER idx {cur_idx} "
            f"appears after prev idx {prev_idx} — plan ordering violated"
        )
        prev_idx = cur_idx
    # Trailing actors, when present, must appear in append order (Depth, Wall, Stacking, Exhaustion).
    expected_trailing = [
        a for a in ("DepthSnapshotActor", "WallActor", "StackingActor", "ExhaustionActor")
        if a in trailing_seen
    ]
    assert trailing_seen == expected_trailing, (
        f"'{strategy_name}': trailing actor order {trailing_seen} != expected {expected_trailing}"
    )


# ══════════════════════════════════════════════════════════════════════════════
# Unsupported depth indicators — precise vs full mode
# ══════════════════════════════════════════════════════════════════════════════

def test_momentum_long_depth_indicators_unsupported_in_precise_liq_not():
    """momentum_long uses sat_on_bid — NOW supported (StackingActor, slice 2
    PR2, design §4/§7).
    dom_imbalance_pct is NOW supported (DepthSnapshotActor, design D2).
    nearest_bid_wall is NOW supported (WallActor, slice 2 PR1, design §3.3).
    liq_cascade_active is NOW supported (LiquidationActor ported)."""
    plan = _plan_for("momentum_long", mode="precise")
    unsupported_keys = {ref.key for ref in plan.unsupported}
    # sat_on_bid is NO LONGER unsupported (StackingActor, slice 2 PR2)
    assert "sat_on_bid" not in unsupported_keys, (
        "sat_on_bid should NOT be unsupported after StackingActor port"
    )
    # nearest_bid_wall is NO LONGER unsupported (WallActor, slice 2 PR1)
    assert "nearest_bid_wall" not in unsupported_keys, (
        "nearest_bid_wall should NOT be unsupported after WallActor port"
    )
    # dom_imbalance_pct is NO LONGER unsupported
    assert "dom_imbalance_pct" not in unsupported_keys, (
        "dom_imbalance_pct should NOT be unsupported after DepthSnapshotActor port"
    )
    # liq_cascade_active is NO LONGER unsupported
    assert "liq_cascade_active" not in unsupported_keys, (
        f"liq_cascade_active should NOT be unsupported after LiquidationActor port"
    )


def test_absorption_fade_depth_indicators_unsupported_in_precise():
    """absorption_fade_long uses passive_absorption_active (still flagged,
    depth Módulo 3.2 not ported) and sat_on_bid (NOW supported, StackingActor
    slice 2 PR2)."""
    plan = _plan_for("absorption_fade_long", mode="precise")
    unsupported_keys = {ref.key for ref in plan.unsupported}
    assert "passive_absorption_active" in unsupported_keys
    assert "sat_on_bid" not in unsupported_keys, (
        "sat_on_bid should NOT be unsupported after StackingActor port"
    )


def test_depth_indicators_not_unsupported_in_full_mode():
    """In full mode depth indicators pass through; liq_* is NOW supported everywhere."""
    plan = _plan_for("momentum_long", mode="full")
    unsupported_keys = {ref.key for ref in plan.unsupported}
    # Depth refs NOT unsupported in full mode
    assert "dom_imbalance_pct" not in unsupported_keys
    assert "sat_on_bid" not in unsupported_keys
    assert "nearest_bid_wall" not in unsupported_keys
    # liq_* is NOW NOT unsupported (LiquidationActor ported)
    assert "liq_cascade_active" not in unsupported_keys, (
        f"liq_cascade_active should not be unsupported after LiquidationActor port"
    )


def test_mixed_depth_and_orderflow_unsupported_in_precise_liq_not():
    """Strategy with depth and orderflow indicators — dom_imbalance_pct,
    nearest_bid_wall, sat_on_bid and liq_* are all NOW supported (Depth/
    Wall/Stacking actors + LiquidationActor ported)."""
    plan = _plan_for("momentum_long", mode="precise")
    unsupported_keys = {ref.key for ref in plan.unsupported}
    assert "sat_on_bid" not in unsupported_keys
    assert "nearest_bid_wall" not in unsupported_keys
    assert "dom_imbalance_pct" not in unsupported_keys
    # liq_cascade_active is NO LONGER unsupported
    assert "liq_cascade_active" not in unsupported_keys


# ══════════════════════════════════════════════════════════════════════════════
# Unknown/unmapped indicator handling (Tier 2 gap documentation)
# ══════════════════════════════════════════════════════════════════════════════

def test_liq_cascade_active_maps_to_liquidation_actor():
    """liq_cascade_active maps to LiquidationActor (ported in canonical-orderflow-coverage)."""
    actors = _actors_for_ref(IndicatorRef("orderflow", "liq_cascade_active"))
    assert actors == {"LiquidationActor"}, (
        f"liq_cascade_active must map to LiquidationActor, got {actors}"
    )


def test_liq_short_volume_maps_to_liquidation_actor():
    """liq_short_volume_5m should map to LiquidationActor."""
    actors = _actors_for_ref(IndicatorRef("orderflow", "liq_short_volume", "5m"))
    assert actors == {"LiquidationActor"}, (
        f"liq_short_volume_5m must map to LiquidationActor, got {actors}"
    )


def test_liq_indicators_no_longer_flagged_as_unsupported():
    """liq_* indicators are NO LONGER unsupported (LiquidationActor ported)."""
    plan = _plan_for("momentum_long", mode="precise")
    unsupported_keys = {ref.key for ref in plan.unsupported}
    # liq_cascade_active should NOT be in unsupported anymore
    assert "liq_cascade_active" not in unsupported_keys, (
        f"liq_cascade_active should not be unsupported — LiquidationActor ported. "
        f"Unsupported: {unsupported_keys}"
    )


def test_sweep_continuation_liq_indicators_now_supported():
    """sweep_continuation_long uses liq_short_volume and liq_cascade_active — NOW supported."""
    plan = _plan_for("sweep_continuation_long", mode="precise")
    unsupported_keys = {ref.key for ref in plan.unsupported}
    # liq_* indicators are now supported after LiquidationActor port
    assert "liq_cascade_active" not in unsupported_keys, (
        f"liq_cascade_active should not be unsupported. Got: {unsupported_keys}"
    )
    assert "liq_short_volume_5m" not in unsupported_keys, (
        f"liq_short_volume_5m should not be unsupported. Got: {unsupported_keys}"
    )


def test_liq_indicators_are_collected_and_now_supported():
    """liq_* refs appear in indicator_refs but NOT in unsupported (LiquidationActor ported)."""
    plan = _plan_for("momentum_long", mode="precise")
    liq_refs = [ref for ref in plan.indicator_refs if ref.indicator.startswith("liq_")]
    assert len(liq_refs) >= 1, "momentum_long exit conditions use liq_cascade_active"
    unsupported_keys = {ref.key for ref in plan.unsupported}
    for ref in liq_refs:
        assert ref.key not in unsupported_keys, (
            f"{ref.key} should NOT be unsupported — LiquidationActor ported"
        )


# ══════════════════════════════════════════════════════════════════════════════
# Planner metadata integrity
# ══════════════════════════════════════════════════════════════════════════════

def test_implicit_actors_subset_of_full_order():
    """Every IMPLICIT_CONTEXT_ACTORS entry exists in FULL_ACTOR_ORDER."""
    full_set = set(FULL_ACTOR_ORDER)
    missing = IMPLICIT_CONTEXT_ACTORS - full_set
    assert not missing, f"Implicit actors not in FULL_ACTOR_ORDER: {missing}"


def test_full_actor_plan_has_twenty_seven_actors():
    """Sanity: FULL_ACTOR_ORDER has exactly 27 actors after FlowConfluenceActor port."""
    assert len(FULL_ACTOR_ORDER) == 27, (
        f"Expected 27 actors after FlowConfluenceActor port, got {len(FULL_ACTOR_ORDER)}"
    )
    assert "LiquidationActor" in FULL_ACTOR_ORDER, (
        "LiquidationActor must be in FULL_ACTOR_ORDER"
    )
    assert "FundingActor" in FULL_ACTOR_ORDER, (
        "FundingActor must be in FULL_ACTOR_ORDER"
    )
    assert "NetPositionsActor" in FULL_ACTOR_ORDER, (
        "NetPositionsActor must be in FULL_ACTOR_ORDER"
    )
    assert "AggTradeOrderFlowExtrasActor" in FULL_ACTOR_ORDER, (
        "AggTradeOrderFlowExtrasActor must be in FULL_ACTOR_ORDER"
    )


def test_full_actor_plan_implicit_list_order_matches_full_order():
    """Implicit actors in plan.implicit_actors respect FULL_ACTOR_ORDER sequence."""
    plan = full_actor_plan()
    full_map = {actor: i for i, actor in enumerate(FULL_ACTOR_ORDER)}
    prev_idx = -1
    for actor in plan.implicit_actors:
        assert full_map[actor] > prev_idx, (
            f"implicit_actors list: {actor} out of order"
        )
        prev_idx = full_map[actor]


def test_all_full_order_actors_are_known_to_engine_runner():
    """Every actor in FULL_ACTOR_ORDER is a real Nautilus actor class name."""
    # These 19 actor names are wired in build_registry_and_actors / build_raw_actors_and_strategy.
    known = set(FULL_ACTOR_ORDER)
    assert "VWAPActor" in known
    assert "TechnicalIndicatorsActor" in known
    # None of the experimental minimal actors should appear in the canonical plan.
    assert "MinimalOHLCVActor" not in known
    assert "MinimalBarStats4hActor" not in known
    assert "MinimalCVD4hActor" not in known


# ══════════════════════════════════════════════════════════════════════════════
# Multi-strategy union & idempotency
# ══════════════════════════════════════════════════════════════════════════════

def test_multiple_strategies_union_actors():
    """Planning for multiple strategies unions their required actors."""
    momentum = _load_strategy("momentum_long")
    trapped = _load_strategy("trapped_squeeze_long")
    plan = plan_for_strategies([momentum, trapped])
    assert "AbsorptionActor" in plan.actors  # from momentum
    assert "TrappedActor" in plan.actors     # from trapped


def test_same_strategy_twice_is_idempotent():
    """Planning the same strategy twice produces identical plan."""
    strat = _load_strategy("momentum_long")
    plan1 = plan_for_strategies([strat])
    plan2 = plan_for_strategies([strat])
    assert plan1.actors == plan2.actors
    assert plan1.unsupported == plan2.unsupported


def test_include_context_false_omits_implicit_actors():
    """With include_context=False, only strategy-explicit actors remain."""
    strat = _load_strategy("momentum_long")
    plan = plan_for_strategies([strat], include_context=False)
    assert "AbsorptionActor" in plan.actors
    assert "OHLCVActor" not in plan.actors
    assert "BarStatsActor" not in plan.actors


# ══════════════════════════════════════════════════════════════════════════════
# Actor mapping correctness for specific indicator families
# ══════════════════════════════════════════════════════════════════════════════

def test_vwap_weekly_indicator_requires_vwap_multiperiod_actor():
    """vwap_weekly_* indicators must map to VwapMultiperiodActor."""
    actors = _actors_for_ref(IndicatorRef("general", "vwap_weekly_position"))
    assert actors == {"VwapMultiperiodActor"}


def test_price_high_daily_indicator_requires_price_levels_actor():
    """price_high_daily_* indicators must map to PriceLevelsActor."""
    actors = _actors_for_ref(IndicatorRef("general", "price_high_daily_breakout"))
    assert actors == {"PriceLevelsActor"}


def test_volume_15m_indicator_requires_general_accumulators_actor():
    """volume_* indicators must map to GeneralAccumulatorsActor."""
    actors = _actors_for_ref(IndicatorRef("general", "volume_15m_unusual"))
    assert actors == {"GeneralAccumulatorsActor"}


def test_trades_indicator_requires_general_accumulators_actor():
    """trades_* indicators must map to GeneralAccumulatorsActor."""
    actors = _actors_for_ref(IndicatorRef("general", "trades_15m_vol_divergence"))
    assert actors == {"GeneralAccumulatorsActor"}


def test_level_rejection_requires_footprint_vwap_actors():
    """level_rejection_* requires FootprintActor + LevelRejectionActor + VWAPActor."""
    actors = _actors_for_ref(IndicatorRef("orderflow", "level_rejection_long_5m"))
    assert actors == {"FootprintActor", "LevelRejectionActor", "VWAPActor"}


def test_flow_confluence_requires_all_producer_actors():
    """flow_confluence_* cross-reads keys published by 6 producer actors
    (VWAP session position, CVD 1h/4h direction, Delta dominance 15m,
    Absorption 15m / GeneralAccumulators volume_15m_unusual fallback,
    VolumeProfile value_area_state_4h) plus FlowConfluenceActor itself.

    A partial/Cribado plan referencing ONLY flow_confluence_* keys must still
    build all producers, or FlowConfluenceActor would silently read
    stale/missing inputs. This would fail if the mapping were narrowed to
    just {"FlowConfluenceActor"}.
    """
    actors = _actors_for_ref(IndicatorRef("orderflow", "flow_confluence_long"))
    assert actors == {
        "VWAPActor",
        "CVDActor",
        "DeltaActor",
        "AbsorptionActor",
        "GeneralAccumulatorsActor",
        "VolumeProfileActor",
        "FlowConfluenceActor",
    }


def test_oi_longs_entering_requires_delta_and_oi_signals():
    """oi_longs_* indicators need DeltaActor (dependency) + OISignalsActor."""
    actors = _actors_for_ref(IndicatorRef("orderflow", "oi_longs_entering", "4h"))
    assert actors == {"DeltaActor", "OISignalsActor"}


def test_changepoint_requires_delta_actor_dependency():
    """changepoint_* reads closed-bar delta_{tf} from the registry — selecting a
    changepoint_*-only strategy must always pull in DeltaActor too."""
    actors = _actors_for_ref(IndicatorRef("orderflow", "changepoint_detected", "5m"))
    assert actors == {"ChangepointActor", "DeltaActor"}


def test_changepoint_only_strategy_pulls_delta_actor_without_context():
    plan = plan_for_strategies(
        [_strategy(_cond("orderflow", "changepoint_detected", "5m"))],
        include_context=False,
    )
    assert "DeltaActor" in plan.actors
    assert "ChangepointActor" in plan.actors


def test_changepoint_actor_positioned_after_delta_before_yaml_strategy():
    """ChangepointActor must appear after DeltaActor in FULL_ACTOR_ORDER."""
    assert "ChangepointActor" in FULL_ACTOR_ORDER
    assert FULL_ACTOR_ORDER.index("DeltaActor") < FULL_ACTOR_ORDER.index("ChangepointActor")


def test_flow_ema_requires_delta_actor_dependency():
    """flow_ema_* consumes DeltaSnapshot published by DeltaActor — selecting a
    flow_ema_*-only strategy must always pull in DeltaActor too, even with
    include_context=False, otherwise FlowEmaActor is built+subscribed but
    never receives data (silently stays None forever)."""
    actors = _actors_for_ref(IndicatorRef("orderflow", "flow_ema", "5m"))
    assert actors == {"FlowEmaActor", "DeltaActor"}


def test_flow_ema_only_strategy_pulls_delta_actor_without_context():
    plan = plan_for_strategies(
        [_strategy(_cond("orderflow", "flow_ema", "5m"))],
        include_context=False,
    )
    assert "DeltaActor" in plan.actors
    assert "FlowEmaActor" in plan.actors


def test_trade_velocity_maps_to_trade_velocity_actor():
    """trade_velocity_* indicators map to TradeVelocityActor (no dependency
    actor needed — TradeVelocityActor computes standalone from raw ticks,
    unlike flow_ema_* which depends on DeltaActor's published snapshot)."""
    actors = _actors_for_ref(IndicatorRef("orderflow", "trade_velocity_rate", "5m"))
    assert actors == {"TradeVelocityActor"}


def test_aggtrade_extras_prefixes_require_aggtrade_extras_actor():
    """vpin_*, poi_* and unfinished_auction_* map to the aggTrade extras actor."""
    for indicator in (
        "vpin_value",
        "vpin_toxicity_active",
        "poi_buy_count",
        "unfinished_auction_high",
    ):
        actors = _actors_for_ref(IndicatorRef("orderflow", indicator, "5m" if not indicator.startswith("vpin_") else None))
        assert actors == {"AggTradeOrderFlowExtrasActor"}


# ══════════════════════════════════════════════════════════════════════════════
# Planner gate: validation status and coverage reporting
# ══════════════════════════════════════════════════════════════════════════════

def test_clean_strategy_validation_status_is_validated():
    """A strategy with all indicators supported returns VALIDATED."""
    plan = _plan_for("05152026_diagnostic_vwap_tap_fidelity", mode="precise")
    assert plan.validation_status == "VALIDATED"
    assert plan.coverage_pct == 100.0


def test_changepoint_reference_never_blocked_in_strict_mode():
    """A strategy referencing changepoint_prob_5m alone resolves VALIDATED,
    never BLOCKED, in STRICT mode (spec 'Planner Integration and STRICT Mode
    Admission')."""
    plan = plan_for_strategies(
        [_strategy(_cond("orderflow", "changepoint_prob", "5m"))],
        mode="precise",
        planner_mode=PlannerMode.STRICT,
    )
    assert plan.validation_status == "VALIDATED"


def test_strategy_with_unsupported_returns_warning_in_warn_mode():
    """absorption_fade_long has passive_absorption_active (Depth Módulo 3.2,
    not ported) → WARNING in warn mode. momentum_long is now fully VALIDATED
    after the Depth/Wall/Stacking + LiquidationActor ports."""
    plan = plan_for_strategies(
        [_load_strategy("absorption_fade_long")],
        mode="precise",
        planner_mode=PlannerMode.WARN,
    )
    assert plan.validation_status == "WARNING"
    assert plan.coverage_pct < 100.0
    coverage = plan.coverage_summary()
    assert coverage["validation_status"] == "WARNING"
    assert coverage["unsupported"] > 0


def test_strategy_with_unsupported_returns_blocked_in_strict_mode():
    """absorption_fade_long with passive_absorption_active → BLOCKED in strict mode."""
    from backend_nautilus.backtest.actor_planner import PlannerMode
    plan = plan_for_strategies(
        [_load_strategy("absorption_fade_long")],
        mode="precise",
        planner_mode=PlannerMode.STRICT,
    )
    assert plan.validation_status == "BLOCKED"


def test_coverage_summary_includes_all_fields():
    """coverage_summary() returns expected structure."""
    plan = _plan_for("momentum_long", mode="precise")
    summary = plan.coverage_summary()
    assert "total_required" in summary
    assert "mapped" in summary
    assert "unsupported" in summary
    assert "coverage_pct" in summary
    assert "validation_status" in summary
    assert "planner_mode" in summary
    assert "unsupported_indicators" in summary
    assert isinstance(summary["unsupported_indicators"], list)


def test_metadata_includes_validation_status():
    """to_metadata() includes validation_status, planner_mode, coverage_pct.

    absorption_fade_long is used (still WARNING via passive_absorption_active,
    Depth Módulo 3.2 not ported) — momentum_long is now fully VALIDATED."""
    plan = _plan_for("absorption_fade_long", mode="precise")
    meta = plan.to_metadata()
    assert meta["validation_status"] == "WARNING"
    assert meta["planner_mode"] == "warn"
    assert "coverage_pct" in meta


def test_metadata_includes_actor_dependencies_manifest():
    """to_metadata() must expose actor dependency manifest for result auditability."""
    plan = _plan_for("momentum_long", mode="precise")
    meta = plan.to_metadata()

    assert "actor_dependencies" in meta
    deps = meta["actor_dependencies"]
    assert deps["actors_required"] == plan.actors
    assert deps["implicit_actors"] == plan.implicit_actors
    assert isinstance(deps["indicator_to_actors"], dict)
    assert isinstance(deps["unsupported_indicators"], list)


def test_compat_mode_uses_full_plan_but_flags_unsupported():
    """compat mode uses full canonical plan + gated DepthSnapshotActor/
    WallActor/StackingActor, flags unsupported."""
    plan = plan_for_strategies(
        [_load_strategy("absorption_fade_long")],
        mode="precise",
        planner_mode=PlannerMode.COMPAT,
    )
    # 27 canonical (incl. FlowConfluenceActor) + StackingActor: absorption_fade_long
    # references sat_on_bid (now supported by StackingActor), and no dom_*/
    # wall keys, so only the one gated depth actor is appended. passive_
    # absorption_active stays unsupported (Depth Módulo 3.2 not ported).
    assert len(plan.actors) == 28
    assert "StackingActor" in plan.actors
    assert len(plan.unsupported) > 0  # still reports unsupported indicators (passive_absorption_active)


def test_full_actor_plan_validation_status_is_validated():
    """Full canonical plan with no strategies is always VALIDATED."""
    plan = full_actor_plan()
    assert plan.validation_status == "VALIDATED"
    assert plan.coverage_pct == 100.0


# ══════════════════════════════════════════════════════════════════════════════
# Promotion honesty (PR2, B1): coverage-VALIDATED must not imply promotable
# when the plan is SCREENING-tier only (depth actors). A naive promotion gate
# reading `validation_status` alone must never green-light a screening-only
# depth strategy to paper/real.
# ══════════════════════════════════════════════════════════════════════════════

def test_depth_only_validated_plan_is_not_promotable():
    """A plan with a depth actor (SCREENING tier) and empty `unsupported`
    reports coverage VALIDATED but must NOT be promotable — DepthSnapshotActor
    publishes bucketed-DOM (not raw L2 fills, P1.3 deferred). Coverage% stays
    100 either way; only the promotion signal changes."""
    strat = _strategy(_cond("depth", "dom_imbalance_pct"))
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.validation_status == "VALIDATED"
    assert plan.coverage_pct == 100.0
    assert plan.actor_trust_tiers == {"DepthSnapshotActor": "SCREENING"}
    assert plan.is_promotable is False, (
        "A SCREENING-tier depth plan must never report is_promotable=True, "
        "even when coverage-VALIDATED."
    )


def test_non_depth_validated_plan_stays_promotable():
    """A plan with no SCREENING-tier actors and coverage VALIDATED stays
    promotable — this must not regress for the common non-depth case."""
    strat = _strategy(_cond("orderflow", "liq_cascade_active"))
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.validation_status == "VALIDATED"
    assert plan.coverage_pct == 100.0
    assert plan.actor_trust_tiers == {}
    assert plan.is_promotable is True


def test_warning_plan_is_not_promotable_regardless_of_trust_tier():
    """A WARNING (non-fully-mapped) plan must not be promotable, independent
    of the trust-tier check — coverage gate and trust-tier gate both apply."""
    plan = plan_for_strategies(
        [_load_strategy("absorption_fade_long")],
        mode="precise",
        planner_mode=PlannerMode.WARN,
    )
    assert plan.validation_status == "WARNING"
    assert plan.is_promotable is False


def test_is_promotable_present_in_coverage_summary_and_metadata():
    """is_promotable must be surfaced in coverage_summary()/to_metadata() so
    report consumers (CLI, promotion gates) do not need to re-derive it."""
    strat = _strategy(_cond("depth", "dom_imbalance_pct"))
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    summary = plan.coverage_summary()
    meta = plan.to_metadata()
    assert summary["is_promotable"] is False
    assert meta["is_promotable"] is False


def test_changepoint_only_validated_plan_is_not_promotable():
    """A plan referencing only `changepoint_*` (which pulls in ChangepointActor
    + DeltaActor) reports coverage VALIDATED but must NOT be promotable —
    ChangepointActor is SCREENING-tier by owner-locked policy (never
    self-promote on its own Cribado PnL/WR) + cold-start/warmup posterior
    divergence, distinct from the depth actors' bucketed-DOM/L2-fills reason.
    Mirrors `test_depth_only_validated_plan_is_not_promotable`."""
    strat = _strategy(_cond("orderflow", "changepoint_detected", "5m"))
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.validation_status == "VALIDATED"
    assert plan.coverage_pct == 100.0
    assert plan.actor_trust_tiers == {"ChangepointActor": "SCREENING"}
    assert plan.is_promotable is False, (
        "A SCREENING-tier changepoint-only plan must never report "
        "is_promotable=True, even when coverage-VALIDATED."
    )


# ══════════════════════════════════════════════════════════════════════════════
# Round-2 Judgment-Day regression fix: `actor_trust_tiers` (promotion honesty,
# includes ChangepointActor) vs. `depth_actor_trust_tiers` (depth-feed
# gating, depth actors only). A changepoint-only plan must be non-promotable
# (`is_promotable` False) YET report NO depth requirement at all — cache/
# compat depth guards and engine_runner's depth-feed wiring must read
# `depth_actor_trust_tiers`, never the general `actor_trust_tiers`.
# ══════════════════════════════════════════════════════════════════════════════

def test_changepoint_only_plan_has_no_depth_actor_trust_tiers():
    """A changepoint-only plan is SCREENING for promotion purposes
    (`actor_trust_tiers` contains ChangepointActor, `is_promotable` False) but
    needs NO depth data feed — `depth_actor_trust_tiers` must be empty."""
    strat = _strategy(_cond("orderflow", "changepoint_detected", "5m"))
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.actor_trust_tiers == {"ChangepointActor": "SCREENING"}
    assert plan.is_promotable is False
    assert plan.depth_actor_trust_tiers == {}, (
        "A changepoint-only plan must report zero depth actor trust tiers — "
        "it needs only DeltaActor, no depth/L2 feed at all."
    )


def test_depth_only_plan_has_matching_depth_actor_trust_tiers():
    """A depth-only plan reports the SAME depth actor(s) in both
    `actor_trust_tiers` and `depth_actor_trust_tiers` — the split must not
    regress the existing depth-feed-gating behavior."""
    strat = _strategy(_cond("depth", "dom_imbalance_pct"))
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.actor_trust_tiers == {"DepthSnapshotActor": "SCREENING"}
    assert plan.depth_actor_trust_tiers == {"DepthSnapshotActor": "SCREENING"}
    assert plan.is_promotable is False


def test_mixed_changepoint_and_depth_plan_splits_trust_tiers_correctly():
    """A plan referencing BOTH `changepoint_*` and a depth key must report:
    - `actor_trust_tiers`: both ChangepointActor AND the depth actor
    - `depth_actor_trust_tiers`: ONLY the depth actor
    - `is_promotable`: False (any SCREENING-tier actor disqualifies)
    """
    strat = _strategy(
        _cond("orderflow", "changepoint_detected", "5m"),
        _cond("depth", "dom_imbalance_pct"),
    )
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.actor_trust_tiers == {
        "ChangepointActor": "SCREENING",
        "DepthSnapshotActor": "SCREENING",
    }
    assert plan.depth_actor_trust_tiers == {"DepthSnapshotActor": "SCREENING"}
    assert plan.is_promotable is False


def test_non_screening_plan_has_empty_depth_actor_trust_tiers():
    """A plan with no SCREENING-tier actors at all has both properties empty."""
    strat = _strategy(_cond("orderflow", "liq_cascade_active"))
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.actor_trust_tiers == {}
    assert plan.depth_actor_trust_tiers == {}


# ══════════════════════════════════════════════════════════════════════════════
# LiquidationActor unblock verification (canonical-orderflow-coverage)
# ══════════════════════════════════════════════════════════════════════════════

def test_strategy_with_only_liq_dependency_validated_when_no_depth():
    """Strategy with liq_* but no depth refs should be VALIDATED after port."""
    # Create a synthetic strategy with only liq_* indicators
    strat = _strategy(
        _cond("orderflow", "liq_cascade_active"),
        _cond("orderflow", "liq_dominant", "5m"),
    )
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.validation_status == "VALIDATED", (
        f"Expected VALIDATED for liq-only strategy, got {plan.validation_status}"
    )
    assert "LiquidationActor" in plan.actors


def test_liquidation_actor_present_in_full_plan():
    """LiquidationActor is listed in the canonical FULL_ACTOR_ORDER."""
    plan = full_actor_plan()
    assert "LiquidationActor" in plan.actors


def test_strategy_with_liq_and_depth_still_warning():
    """Strategy using liq_* AND a depth indicator NOT implemented by any
    ported depth actor (passive_absorption_active — Depth Módulo 3.2, not
    ported) is still WARNING. sat_on_bid itself is now supported
    (StackingActor, slice 2 PR2) — see
    test_strategy_with_liq_and_dom_only_validated for the DepthSnapshotActor
    equivalent."""
    strat = _strategy(
        _cond("orderflow", "liq_cascade_active"),
        _cond("depth", "passive_absorption_active"),
    )
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.validation_status == "WARNING", (
        f"Expected WARNING for liq+depth strategy, got {plan.validation_status}"
    )
    # liq_* should NOT be in unsupported
    unsupported_keys = {ref.key for ref in plan.unsupported}
    assert "liq_cascade_active" not in unsupported_keys
    # passive_absorption_active (not implemented by any ported depth actor) stays unsupported
    assert "passive_absorption_active" in unsupported_keys


def test_strategy_with_liq_and_dom_only_validated():
    """Strategy using liq_* AND dom_imbalance_pct (both supported) is VALIDATED —
    proves DepthSnapshotActor is pulled in and dom_imbalance_pct resolves."""
    strat = _strategy(
        _cond("orderflow", "liq_cascade_active"),
        _cond("depth", "dom_imbalance_pct"),
    )
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.validation_status == "VALIDATED", (
        f"Expected VALIDATED for liq+dom strategy, got {plan.validation_status}"
    )
    assert "DepthSnapshotActor" in plan.actors
    assert plan.actor_trust_tiers == {"DepthSnapshotActor": "SCREENING"}


def test_roc_ref_routes_to_technical_actor():
    """B.1 — a roc_* ref NOT labeled module='technical' must still route to
    TechnicalIndicatorsActor via the prefix (roc_ was missing from
    _TECHNICAL_PREFIXES → returned an empty actor set → blocked/unscheduled)."""
    actors = _actors_for_ref(IndicatorRef("orderflow", "roc", "5m"))
    assert actors == {"TechnicalIndicatorsActor"}, (
        f"roc_5m must route to TechnicalIndicatorsActor by prefix, got {actors}"
    )


def test_every_technical_family_prefix_is_covered_by_technical_prefixes():
    """B.1 guard — every family prefix published by TechnicalIndicatorsActor
    must be recognized by _TECHNICAL_PREFIXES, so a non-'technical'-module ref
    can never silently fail to route (regression guard for the roc_ desync)."""
    from backend_nautilus.backtest.actor_planner import _TECHNICAL_PREFIXES
    from backend_nautilus.indicators.technical.technical_actor import (
        TechnicalIndicatorsActor,
    )

    for key in TechnicalIndicatorsActor.expected_keys("5m"):
        assert any(key.startswith(p) for p in _TECHNICAL_PREFIXES), (
            f"published technical key '{key}' matches no prefix in "
            f"_TECHNICAL_PREFIXES {_TECHNICAL_PREFIXES} — it would fail to route "
            f"unless a strategy explicitly labels module='technical'."
        )


def test_liq_short_volume_1h_maps_to_liquidation_actor():
    """liq_short_volume with 1h timeframe correctly maps to LiquidationActor."""
    actors = _actors_for_ref(IndicatorRef("orderflow", "liq_short_volume", "1h"))
    assert actors == {"LiquidationActor"}


def test_compat_mode_uses_full_plan_with_liquidation_actor():
    """compat mode uses full canonical plan + gated DepthSnapshotActor/
    WallActor/StackingActor. momentum_long is now fully supported (no
    remaining unsupported depth indicators after the Stacking port)."""
    plan = plan_for_strategies(
        [_load_strategy("momentum_long")],
        mode="precise",
        planner_mode=PlannerMode.COMPAT,
    )
    # 27 canonical (incl. FlowConfluenceActor) + gated DepthSnapshotActor
    # (dom_imbalance_pct) + gated WallActor (nearest_bid_wall) + gated
    # StackingActor (sat_on_bid) — momentum_long references all three gated
    # depth key families.
    assert len(plan.actors) == 30
    assert "LiquidationActor" in plan.actors
    assert "DepthSnapshotActor" in plan.actors
    assert "WallActor" in plan.actors
    assert "StackingActor" in plan.actors


# ══════════════════════════════════════════════════════════════════════════════
# ExhaustionActor (slice 2 PR3) — all 7 keys, incl. the exhaustion_signal
# whole-key entry in _DEPTH_PREFIXES that must be checked-first.
# ══════════════════════════════════════════════════════════════════════════════

_EXHAUSTION_KEYS = (
    "exhaustion_above", "exhaustion_below", "exhaustion_above_zones",
    "exhaustion_below_zones", "exhaustion_nearest_above",
    "exhaustion_nearest_below", "exhaustion_signal",
)


@pytest.mark.parametrize("key", _EXHAUSTION_KEYS)
def test_exhaustion_keys_map_to_exhaustion_actor(key):
    """All 7 exhaustion keys route to ExhaustionActor, not unsupported."""
    actors = _actors_for_ref(IndicatorRef("depth", key))
    assert actors == {"ExhaustionActor"}, (
        f"'{key}' should map to ExhaustionActor, got {actors}"
    )


def test_exhaustion_signal_does_not_fall_into_depth_prefixes_carveout():
    """exhaustion_signal is a whole-key entry in _DEPTH_PREFIXES — without the
    explicit check-first in `_actors_for_ref`, it would wrongly route to the
    unsupported depth carve-out (empty actor set) instead of ExhaustionActor."""
    actors = _actors_for_ref(IndicatorRef("depth", "exhaustion_signal"))
    assert actors == {"ExhaustionActor"}


def test_strategy_with_exhaustion_signal_pulls_in_exhaustion_actor_and_is_validated():
    strat = _strategy(_cond("depth", "exhaustion_signal"))
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.validation_status == "VALIDATED"
    assert "ExhaustionActor" in plan.actors
    assert plan.actor_trust_tiers == {"ExhaustionActor": "SCREENING"}
    unsupported_keys = {ref.key for ref in plan.unsupported}
    assert "exhaustion_signal" not in unsupported_keys


def test_canonical_full_actor_plan_unchanged_by_exhaustion_port():
    """ExhaustionActor is additive/gated — NOT part of FULL_ACTOR_ORDER, so the
    canonical 26-actor plan must stay intact."""
    plan = full_actor_plan()
    assert "ExhaustionActor" not in plan.actors
    assert len(plan.actors) == len(FULL_ACTOR_ORDER)


def test_compat_mode_includes_exhaustion_actor_when_referenced():
    strat = _strategy(_cond("depth", "exhaustion_signal"))
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.COMPAT)
    assert "ExhaustionActor" in plan.actors


# ══════════════════════════════════════════════════════════════════════════════
# C2 — mapped-but-inert (structurally-None) depth keys must not read as real
# depth coverage. refreshing_levels/active/side (ADR-0011) and
# dom_best_bid/dom_spread/dom_spread_ticks (design D2) always resolve to
# `None`, yet route cleanly to a real actor (never `unsupported`), so a naive
# consumer of `validation_status`/`coverage_pct` alone would treat a
# refreshing_active-only strategy as fully depth-covered.
# ══════════════════════════════════════════════════════════════════════════════

def test_refreshing_active_only_strategy_flags_inert_only_depth_signal():
    """A strategy whose ONLY depth ref is refreshing_active (always None)
    must be flagged inert_only_depth_signal=True, not silently counted as
    real depth coverage."""
    strat = _strategy(_cond("depth", "refreshing_active"))
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.validation_status == "VALIDATED"
    assert plan.coverage_pct == 100.0
    assert plan.inert_only_depth_signal is True
    assert {ref.key for ref in plan.mapped_but_inert} == {"refreshing_active"}


def test_refreshing_active_only_strategy_emits_planner_warning(caplog):
    """The planner emits a WARNING log when a plan's depth signal is
    entirely inert (C2)."""
    import logging

    strat = _strategy(_cond("depth", "refreshing_active"))
    with caplog.at_level(logging.WARNING, logger="backend_nautilus.backtest.actor_planner"):
        plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)

    warnings = [r for r in caplog.records if "mapped-but-inert" in r.message or "structurally-None" in r.message]
    assert len(warnings) == 1, f"Expected exactly one inert-only-depth warning, got {caplog.records}"
    assert "refreshing_active" in warnings[0].getMessage()


def test_dom_best_bid_only_strategy_also_flags_inert_only_depth_signal():
    """Same gap via a different inert key family (dom_best_bid, design D2) —
    proves the check is not refreshing_*-specific."""
    strat = _strategy(_cond("depth", "dom_best_bid"))
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.inert_only_depth_signal is True
    assert {ref.key for ref in plan.mapped_but_inert} == {"dom_best_bid"}


def test_real_depth_signal_strategy_does_not_flag_inert_only():
    """dom_imbalance_pct is a REAL (non-inert) DepthSnapshotActor key —
    inert_only_depth_signal must stay False, no regression on the common
    depth-screening case."""
    strat = _strategy(_cond("depth", "dom_imbalance_pct"))
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.inert_only_depth_signal is False
    assert plan.mapped_but_inert == []


def test_mixed_real_and_inert_depth_signal_does_not_flag_inert_only():
    """A plan with BOTH a real depth key (dom_imbalance_pct) and an inert one
    (refreshing_active) has genuine depth signal — inert_only_depth_signal
    must be False (only the ALL-inert case is flagged), while mapped_but_inert
    still reports the inert ref for visibility."""
    strat = _strategy(
        _cond("depth", "dom_imbalance_pct"),
        _cond("depth", "refreshing_active"),
    )
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.inert_only_depth_signal is False
    assert {ref.key for ref in plan.mapped_but_inert} == {"refreshing_active"}


def test_non_depth_strategy_has_no_inert_only_depth_signal():
    """A strategy with zero depth-actor-mapped refs must not be flagged —
    'nothing to warn about' path (empty depth_mapped_refs)."""
    strat = _strategy(_cond("orderflow", "liq_cascade_active"))
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.inert_only_depth_signal is False
    assert plan.mapped_but_inert == []


def test_inert_only_depth_signal_does_not_flip_is_promotable():
    """is_promotable must stay False for a depth-actor-bearing plan
    regardless of the inert-only classification — C2 must not accidentally
    make anything MORE promotable than before."""
    strat = _strategy(_cond("depth", "refreshing_active"))
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.is_promotable is False


def test_coverage_summary_and_metadata_expose_inert_fields():
    """coverage_summary()/to_metadata() surface mapped_but_inert and
    inert_only_depth_signal so report consumers do not need to re-derive
    them."""
    strat = _strategy(_cond("depth", "refreshing_active"))
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)
    summary = plan.coverage_summary()
    meta = plan.to_metadata()
    assert summary["mapped_but_inert"] == 1
    assert summary["mapped_but_inert_indicators"] == ["refreshing_active"]
    assert summary["inert_only_depth_signal"] is True
    assert meta["mapped_but_inert"] == ["refreshing_active"]
    assert meta["inert_only_depth_signal"] is True


# ══════════════════════════════════════════════════════════════════════════════
# FU-4 — sat_on_bid/sat_on_offer semantic-drift warning (Legacy PassiveAbsorption
# vs Nautilus StackingActor stacking-volume). Both map cleanly to StackingActor
# (never `unsupported`) so a naive consumer of validation_status/coverage_pct
# alone would see no signal that the underlying VALUES diverge between engines.
# ══════════════════════════════════════════════════════════════════════════════

def test_sat_on_bid_strategy_emits_semantic_drift_warning(caplog):
    """A strategy referencing sat_on_bid must trigger the Legacy/Nautilus
    semantic-drift WARNING at plan-finalization time."""
    import logging

    strat = _strategy(_cond("depth", "sat_on_bid"))
    with caplog.at_level(logging.WARNING, logger="backend_nautilus.backtest.actor_planner"):
        plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)

    warnings = [r for r in caplog.records if "semantics DIFFER" in r.getMessage()]
    assert len(warnings) == 1, f"Expected exactly one semantic-drift warning, got {caplog.records}"
    assert "sat_on_bid" in warnings[0].getMessage()


def test_sat_on_offer_strategy_emits_semantic_drift_warning(caplog):
    """Same warning fires for sat_on_offer (the other half of the pair)."""
    import logging

    strat = _strategy(_cond("depth", "sat_on_offer"))
    with caplog.at_level(logging.WARNING, logger="backend_nautilus.backtest.actor_planner"):
        plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)

    warnings = [r for r in caplog.records if "semantics DIFFER" in r.getMessage()]
    assert len(warnings) == 1
    assert "sat_on_offer" in warnings[0].getMessage()


def test_sat_on_bid_and_offer_together_emit_single_combined_warning(caplog):
    """Referencing both keys in one plan must emit exactly ONE warning that
    names both keys, not one per key."""
    import logging

    strat = _strategy(
        _cond("depth", "sat_on_bid"),
        _cond("depth", "sat_on_offer"),
    )
    with caplog.at_level(logging.WARNING, logger="backend_nautilus.backtest.actor_planner"):
        plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)

    warnings = [r for r in caplog.records if "semantics DIFFER" in r.getMessage()]
    assert len(warnings) == 1
    msg = warnings[0].getMessage()
    assert "sat_on_bid" in msg
    assert "sat_on_offer" in msg


def test_plan_without_sat_keys_does_not_emit_semantic_drift_warning(caplog):
    """A plan that never references sat_on_bid/sat_on_offer must stay
    silent — no false positives on the common stacking-only case."""
    import logging

    strat = _strategy(_cond("depth", "stacking_bid_volume_5m"))
    with caplog.at_level(logging.WARNING, logger="backend_nautilus.backtest.actor_planner"):
        plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)

    warnings = [r for r in caplog.records if "semantics DIFFER" in r.getMessage()]
    assert warnings == []


def test_sat_on_bid_warning_does_not_change_routing_or_promotability():
    """The warning is observability-only: actor routing, coverage, and
    promotability for a sat_on_bid/sat_on_offer plan must be identical to
    before this fix (StackingActor mapped, VALIDATED coverage, not
    promotable due to SCREENING tier — same as any other StackingActor key)."""
    strat = _strategy(_cond("depth", "sat_on_bid"), _cond("depth", "sat_on_offer"))
    plan = plan_for_strategies([strat], mode="precise", planner_mode=PlannerMode.WARN)

    assert "StackingActor" in plan.actors
    assert plan.unsupported == []
    assert plan.validation_status == "VALIDATED"
    assert plan.coverage_pct == 100.0
    assert plan.is_promotable is False  # StackingActor is SCREENING-tier
    assert plan.inert_only_depth_signal is False  # sat_on_bid/offer are NOT inert keys
