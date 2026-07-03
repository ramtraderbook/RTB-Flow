"""Tests for the fail-closed cache/depth guard (PR1, Task 1.6/1.7, B5).

`scripts/run_backtest_nautilus.py`'s `--use-nautilus-cache` path
(`nautilus_cache_evaluator.py`) has no depth data feed — it builds an
isolated `RegistryBridge` with `depth_active` always False (the 5m indicator
cache carries no `BucketedDepthSnapshot`). A strategy whose plan pulled in a
SCREENING-tier depth actor (`DepthSnapshotActor`/`WallActor`/
`StackingActor`/`ExhaustionActor`) must never be silently screened with an
always-None depth module. `_abort_if_cache_depth_conflict` aborts BEFORE any
cache evaluation starts, with a clear error — no depth cache is ever built.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_run_backtest_cache_guard.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
_NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-v1.0"
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from backend_nautilus.backtest.actor_planner import PlannerMode, plan_for_strategies
from backend_nautilus.signals.strategy_loader import load_strategies

_DEPTH_STRATEGY_NAME = "cache_guard_depth_probe"
_DEPTH_STRATEGY_YAML = """\
name: "Cache_Guard_Depth_Probe"
version: "2.0"
description: "Test-only strategy — proves the cache/depth guard aborts (PR1 B5)."
direction: "LONG"
enabled: true
primary_timeframe: "5m"
cooldown_seconds: 300
max_daily_trades: 10

required_conditions:
  - module: "depth"
    indicator: "dom_mid_price"
    operator: ">"
    value: 0
    description: "Cache guard probe — requires DepthSnapshotActor in the plan"
"""

_NON_DEPTH_STRATEGY_NAME = "cache_guard_non_depth_control"
_NON_DEPTH_STRATEGY_YAML = """\
name: "Cache_Guard_Non_Depth_Control"
version: "2.0"
description: "Test-only control strategy — cache guard must never fire for it."
direction: "LONG"
enabled: true
primary_timeframe: "5m"
cooldown_seconds: 300
max_daily_trades: 10

required_conditions:
  - module: "general"
    indicator: "ohlcv_close"
    operator: ">"
    value: 0
    description: "Harmless always-supported condition"
"""


def _build_plan(tmp_path: Path, yaml_name: str, yaml_text: str):
    strategies_dir = tmp_path / "strategies"
    strategies_dir.mkdir(parents=True, exist_ok=True)
    (strategies_dir / f"{yaml_name}.yaml").write_text(yaml_text, encoding="utf-8")
    loaded = load_strategies(str(strategies_dir), strategy_name=yaml_name)
    plan = plan_for_strategies(loaded.values(), mode="precise", planner_mode=PlannerMode.WARN)
    return plan


class TestCacheDepthConflictGuard:
    """Task 1.6 (RED) / 1.7 (GREEN) — fail-closed at the cache boundary."""

    def test_depth_plan_plus_cache_aborts_before_evaluation(self, tmp_path, capsys):
        from scripts.run_backtest_nautilus import _abort_if_cache_depth_conflict

        plan = _build_plan(tmp_path, _DEPTH_STRATEGY_NAME, _DEPTH_STRATEGY_YAML)
        assert plan.validation_status == "VALIDATED", plan.coverage_summary()
        assert bool(plan.actor_trust_tiers), (
            f"Expected a depth actor trust tier, got: {plan.actor_trust_tiers}"
        )

        with pytest.raises(SystemExit) as exc_info:
            _abort_if_cache_depth_conflict(plan, use_nautilus_cache=True)

        assert exc_info.value.code == 1
        captured = capsys.readouterr()
        assert "--use-nautilus-cache" in captured.out
        assert "DepthSnapshotActor" in captured.out

    def test_depth_plan_without_cache_flag_is_unaffected(self, tmp_path):
        """The guard is scoped to --use-nautilus-cache only — a fresh Replay
        Nautilus run of the SAME depth strategy must never be blocked here."""
        from scripts.run_backtest_nautilus import _abort_if_cache_depth_conflict

        plan = _build_plan(tmp_path, _DEPTH_STRATEGY_NAME, _DEPTH_STRATEGY_YAML)
        assert bool(plan.actor_trust_tiers)

        # Must not raise.
        _abort_if_cache_depth_conflict(plan, use_nautilus_cache=False)

    def test_non_depth_plan_plus_cache_is_unaffected(self, tmp_path):
        from scripts.run_backtest_nautilus import _abort_if_cache_depth_conflict

        plan = _build_plan(tmp_path, _NON_DEPTH_STRATEGY_NAME, _NON_DEPTH_STRATEGY_YAML)
        assert not plan.actor_trust_tiers

        # Must not raise, even with cache requested.
        _abort_if_cache_depth_conflict(plan, use_nautilus_cache=True)

    def test_non_depth_plan_without_cache_is_unaffected(self, tmp_path):
        from scripts.run_backtest_nautilus import _abort_if_cache_depth_conflict

        plan = _build_plan(tmp_path, _NON_DEPTH_STRATEGY_NAME, _NON_DEPTH_STRATEGY_YAML)

        _abort_if_cache_depth_conflict(plan, use_nautilus_cache=False)
