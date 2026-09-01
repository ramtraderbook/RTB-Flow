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
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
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
stop_loss:
  type: "fixed_pct"
  value: 0.5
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
stop_loss:
  type: "fixed_pct"
  value: 0.5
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


# ── Round-2 Judgment-Day regression: changepoint-only plans must never trip
# the depth/cache or depth/compat guards — see actor_planner.py's
# `depth_actor_trust_tiers` vs. `actor_trust_tiers` split. ──────────────────

_CHANGEPOINT_STRATEGY_NAME = "cache_guard_changepoint_only_probe"
_CHANGEPOINT_STRATEGY_YAML = """\
name: "Cache_Guard_Changepoint_Only_Probe"
version: "2.0"
description: "Test-only strategy — proves a changepoint-only plan never trips the depth guards (Round-2 regression fix)."
direction: "LONG"
enabled: true
primary_timeframe: "5m"
cooldown_seconds: 300
max_daily_trades: 10

required_conditions:
  - module: "orderflow"
    indicator: "changepoint_detected"
    timeframe: "5m"
    operator: "=="
    value: true
    description: "Cache guard probe — requires ChangepointActor only, no depth actor"
stop_loss:
  type: "fixed_pct"
  value: 0.5
"""



def test_l2_route_cannot_enter_cache_evaluation(monkeypatch):
    """The authority-bound L2 branch returns before the cache evaluator seam."""
    import argparse
    import scripts.run_backtest_nautilus as runner

    class ReachedL2(BaseException):
        pass

    monkeypatch.setattr(runner, "parse_args", lambda: argparse.Namespace(
        execution_mode="nautilus_l2_fill", verbose=False, progress=False,
    ))
    monkeypatch.setattr(runner, "_run_l2_cli", lambda _args: (_ for _ in ()).throw(ReachedL2()))
    monkeypatch.setattr(
        runner, "_abort_if_cache_depth_conflict",
        lambda *_args, **_kwargs: pytest.fail("L2 must not enter the cache branch"),
    )
    with pytest.raises(ReachedL2):
        runner.main()


class TestChangepointOnlyPlanNeverTripsDepthGuards:
    """Round-2 regression: `ChangepointActor` is SCREENING-tier (non-promotable)
    but requires NO depth data feed. The depth/cache and depth/compat guards
    must read `depth_actor_trust_tiers` (depth-only), not the general
    `actor_trust_tiers` (which also carries ChangepointActor)."""

    def test_changepoint_only_plan_is_screening_but_not_depth(self, tmp_path):
        plan = _build_plan(
            tmp_path, _CHANGEPOINT_STRATEGY_NAME, _CHANGEPOINT_STRATEGY_YAML
        )
        assert plan.validation_status == "VALIDATED", plan.coverage_summary()
        assert plan.actor_trust_tiers == {"ChangepointActor": "SCREENING"}
        assert plan.is_promotable is False
        assert plan.depth_actor_trust_tiers == {}, (
            f"Expected no depth actor trust tier, got: {plan.depth_actor_trust_tiers}"
        )

    def test_changepoint_only_plan_plus_cache_does_not_abort(self, tmp_path):
        """The exact regression: `--use-nautilus-cache` on a changepoint-only
        strategy must NOT abort — Cribado screening is the primary use case
        this branch's semantic_catalog.yaml exposes changepoint_* for."""
        from scripts.run_backtest_nautilus import _abort_if_cache_depth_conflict

        plan = _build_plan(
            tmp_path, _CHANGEPOINT_STRATEGY_NAME, _CHANGEPOINT_STRATEGY_YAML
        )

        # Must not raise SystemExit.
        _abort_if_cache_depth_conflict(plan, use_nautilus_cache=True)

    def test_changepoint_only_plan_plus_compat_does_not_abort(self, tmp_path):
        """`--planner-mode compat` on a changepoint-only strategy must not
        abort — the dependency plan being inactive is irrelevant when the
        plan needs no depth actor at all."""
        from scripts.run_backtest_nautilus import _abort_if_compat_drops_depth

        plan = _build_plan(
            tmp_path, _CHANGEPOINT_STRATEGY_NAME, _CHANGEPOINT_STRATEGY_YAML
        )

        # dependency_plan_active=False simulates COMPAT mode / non-VALIDATED plan.
        _abort_if_compat_drops_depth(plan, dependency_plan_active=False)

    def test_depth_plan_plus_compat_still_aborts(self, tmp_path):
        """Control: a genuine depth-referencing plan must still abort under
        the same conditions — the fix must not weaken the depth guard."""
        from scripts.run_backtest_nautilus import _abort_if_compat_drops_depth

        plan = _build_plan(tmp_path, _DEPTH_STRATEGY_NAME, _DEPTH_STRATEGY_YAML)
        assert plan.depth_actor_trust_tiers

        with pytest.raises(SystemExit) as exc_info:
            _abort_if_compat_drops_depth(plan, dependency_plan_active=False)

        assert exc_info.value.code == 1


# ── Shared-boundary guard (PR4, guard uniformity follow-up) ──────────────────
#
# The B5 guard above lives only in run_backtest_nautilus.py::main(). Callers
# that go straight to the cache evaluator boundary — scripts/run_batch_nautilus.py
# and scripts/benchmark_nautilus_cache.py, both via batch_evaluate_from_nautilus_cache —
# bypass it entirely. A depth strategy there previously crashed downstream with
# a raw BacktestInvalidStrategyError instead of this guard's clean message.
# Move the check into the shared boundary (nautilus_cache_evaluator.py) so it
# is enforced ONCE for every caller.

def _write_strategy(tmp_path: Path, yaml_name: str, yaml_text: str) -> Path:
    strategies_dir = tmp_path / "strategies"
    strategies_dir.mkdir(parents=True, exist_ok=True)
    (strategies_dir / f"{yaml_name}.yaml").write_text(yaml_text, encoding="utf-8")
    return strategies_dir


class TestSharedBoundaryDepthGuard:
    """Guard-uniformity follow-up — the depth+cache conflict must abort at the
    shared nautilus_cache_evaluator.py boundary, not just in the CLI entrypoint."""

    def test_evaluate_from_nautilus_cache_raises_for_depth_strategy(self, tmp_path):
        from backend_nautilus.backtest.nautilus_cache_evaluator import (
            NautilusCacheDepthUnsupportedError,
            evaluate_from_nautilus_cache,
        )

        strategies_dir = _write_strategy(
            tmp_path, _DEPTH_STRATEGY_NAME, _DEPTH_STRATEGY_YAML
        )

        with pytest.raises(NautilusCacheDepthUnsupportedError) as exc_info:
            evaluate_from_nautilus_cache(
                _DEPTH_STRATEGY_NAME,
                "2026-01-01",
                "2026-01-01",
                strategies_dir=str(strategies_dir),
                cache_dir=str(tmp_path / "cache"),
            )

        assert "DepthSnapshotActor" in str(exc_info.value)
        assert "cache" in str(exc_info.value).lower()

    def test_batch_evaluate_from_nautilus_cache_raises_for_depth_strategy(self, tmp_path):
        from backend_nautilus.backtest.nautilus_cache_evaluator import (
            NautilusCacheDepthUnsupportedError,
            batch_evaluate_from_nautilus_cache,
        )

        strategies_dir = _write_strategy(
            tmp_path, _DEPTH_STRATEGY_NAME, _DEPTH_STRATEGY_YAML
        )

        with pytest.raises(NautilusCacheDepthUnsupportedError) as exc_info:
            batch_evaluate_from_nautilus_cache(
                [_DEPTH_STRATEGY_NAME],
                "2026-01-01",
                "2026-01-01",
                strategies_dir=str(strategies_dir),
                cache_dir=str(tmp_path / "cache"),
            )

        assert "DepthSnapshotActor" in str(exc_info.value)

    def test_batch_evaluate_from_nautilus_cache_mixed_batch_raises(self, tmp_path):
        """One depth strategy in a batch of many must abort the WHOLE batch —
        never silently screen the depth one with a None feed."""
        from backend_nautilus.backtest.nautilus_cache_evaluator import (
            NautilusCacheDepthUnsupportedError,
            batch_evaluate_from_nautilus_cache,
        )

        strategies_dir = tmp_path / "strategies"
        strategies_dir.mkdir(parents=True, exist_ok=True)
        (strategies_dir / f"{_DEPTH_STRATEGY_NAME}.yaml").write_text(
            _DEPTH_STRATEGY_YAML, encoding="utf-8"
        )
        (strategies_dir / f"{_NON_DEPTH_STRATEGY_NAME}.yaml").write_text(
            _NON_DEPTH_STRATEGY_YAML, encoding="utf-8"
        )

        with pytest.raises(NautilusCacheDepthUnsupportedError):
            batch_evaluate_from_nautilus_cache(
                [_DEPTH_STRATEGY_NAME, _NON_DEPTH_STRATEGY_NAME],
                "2026-01-01",
                "2026-01-01",
                strategies_dir=str(strategies_dir),
                cache_dir=str(tmp_path / "cache"),
            )

    def test_batch_evaluate_from_nautilus_cache_non_depth_only_is_unaffected(self, tmp_path):
        """A non-depth batch must not even reach cache loading in this guard —
        confirms the guard is scoped to depth-requiring plans only."""
        from backend_nautilus.backtest.nautilus_cache_evaluator import (
            _raise_if_depth_actors_required,
        )

        strategies_dir = _write_strategy(
            tmp_path, _NON_DEPTH_STRATEGY_NAME, _NON_DEPTH_STRATEGY_YAML
        )

        # Must not raise.
        _raise_if_depth_actors_required(
            [_NON_DEPTH_STRATEGY_NAME], strategies_dir=str(strategies_dir)
        )
