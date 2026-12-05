"""Feasibility boundary only; not a replacement for the nightly gate.

The named strategy is deliberately read unmodified from the repository. Its
own disabled flag prevents the requested strategy-evaluation evidence.
"""
from pathlib import Path

from backend_nautilus.backtest.actor_planner import PlannerMode, plan_for_strategies
from backend_nautilus.signals.strategy_loader import load_strategies


def test_unmodified_trapped_strategy_is_disabled():
    root = Path(__file__).resolve().parents[2]
    strategies = load_strategies(
        str(root / "backend" / "signals" / "strategies"),
        strategy_name="trapped_squeeze_long", strict=True,
    )
    strategy = strategies["trapped_squeeze_long"]
    assert strategy.enabled is False
    plan = plan_for_strategies(strategies.values(), mode="precise", include_context=True,
                               planner_mode=PlannerMode.WARN)
    assert "DepthSnapshotActor" in plan.actors
