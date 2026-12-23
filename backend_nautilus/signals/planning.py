"""Planning-only view for indicator-vs-indicator condition operands.

The hashed actor planner (``backend_nautilus/backtest/actor_planner.py``)
inspects each condition's left ``indicator`` (+ ``timeframe``) only. A
condition using ``value_indicator`` also needs its right operand's actor in
the dependency plan, so this unhashed adapter clones the strategy ONLY for
planning and appends a synthetic reference for every right operand in
required/optional conditions. The strategies passed for execution/evaluation
are never mutated, and strategies without ``value_indicator`` reach the
planner unchanged.
"""
from __future__ import annotations

import copy
from typing import Any, Iterable


def condition_operand_refs(condition: Any) -> tuple[Any, ...]:
    """Return left and right operand refs resolved exactly like evaluation.

    Shared by the planning view and ``on_change`` watched-key/depth-key
    derivation. The actor planner's IndicatorRef key strips dot-notation
    subfields and applies the ``_{timeframe}`` suffix to the base name — the
    same resolution ``TriggerEvaluator`` uses for both operands. Right operand
    fields are optional and absent for legacy constant-value conditions.
    """
    from backend_nautilus.backtest.actor_planner import IndicatorRef

    refs = [
        IndicatorRef(
            condition.module,
            condition.indicator,
            getattr(condition, "timeframe", None),
        )
    ]
    value_indicator = getattr(condition, "value_indicator", None)
    if value_indicator is not None:
        refs.append(
            IndicatorRef(
                condition.module,
                value_indicator,
                getattr(condition, "value_timeframe", None),
            )
        )
    return tuple(refs)


def _right_operand_refs(condition: Any) -> list[Any]:
    return list(condition_operand_refs(condition)[1:])


def prepare_strategies_for_planning(strategies: Iterable[Any]) -> tuple[Any, ...]:
    """Return strategies for the planner with right-operand references added.

    Strategies with no ``value_indicator`` condition are returned as the exact
    same objects, so their plan is unchanged. Only strategies that need extra
    references are shallow-cloned with copied condition lists.
    """
    prepared: list[Any] = []
    for strategy in strategies:
        required = list(getattr(strategy, "required_conditions", ()) or ())
        required_refs = [
            ref for condition in required for ref in _right_operand_refs(condition)
        ]
        optional = getattr(strategy, "optional_conditions", None)
        optional_conditions = (
            list(getattr(optional, "conditions", ()) or ()) if optional is not None else []
        )
        optional_refs = [
            ref for condition in optional_conditions for ref in _right_operand_refs(condition)
        ]
        if not required_refs and not optional_refs:
            prepared.append(strategy)
            continue

        planning_strategy = copy.copy(strategy)
        if required_refs:
            planning_strategy.required_conditions = required + required_refs
        if optional_refs:
            planning_optional = copy.copy(optional)
            planning_optional.conditions = optional_conditions + optional_refs
            planning_strategy.optional_conditions = planning_optional
        prepared.append(planning_strategy)
    return tuple(prepared)


def plan_with_indicator_operands(strategies: Iterable[Any], **kwargs: Any) -> Any:
    """Plan actors for strategies including ``value_indicator`` operands."""
    from backend_nautilus.backtest import actor_planner

    plan = actor_planner.plan_for_strategies(
        prepare_strategies_for_planning(strategies), **kwargs
    )
    return _ensure_ohlcv_actor(plan)


def _ensure_ohlcv_actor(plan: Any) -> Any:
    """Guarantee OHLCVActor without touching refs, coverage or existing plans."""
    if "OHLCVActor" in plan.actors:
        return plan
    from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER

    canonical = set(FULL_ACTOR_ORDER)
    ordered = [actor for actor in plan.actors if actor in canonical]
    ordered.append("OHLCVActor")
    ordered.sort(key=FULL_ACTOR_ORDER.index)
    appended = [actor for actor in plan.actors if actor not in canonical]
    plan.actors = ordered + appended
    return plan
