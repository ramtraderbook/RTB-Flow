"""Fail-closed Cribado (cache) guard for `layering_*` strategies (Phase 4.3).

Covers spec "Cribado run referencing layering_* is cleanly rejected" +
"Cache build remains byte-identical" (design invariant A). Mirrors
`test_run_backtest_cache_guard.py`'s DepthSnapshotActor probe pattern, and
`test_actor_planner_walls.py`'s "explicit check runs before the prefix
carve-out" regression style, for the new `LayeringActor`.

Run via .venv-nautilus ONLY:
    C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_cache_rejects_layering.py -v
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from backend_nautilus.backtest.actor_planner import PlannerMode, plan_for_strategies
from backend_nautilus.signals.strategy_loader import load_strategies

_LAYERING_STRATEGY_NAME = "cache_guard_layering_probe"
_LAYERING_STRATEGY_YAML = """\
name: "Cache_Guard_Layering_Probe"
version: "2.0"
description: "Test-only strategy — proves the cache/depth guard rejects layering_* (Phase 4.3)."
direction: "LONG"
enabled: true
primary_timeframe: "5m"
cooldown_seconds: 300
max_daily_trades: 10

required_conditions:
  - module: "depth"
    indicator: "layering_signal"
    operator: "=="
    value: true
    description: "Cache guard probe — requires LayeringActor in the plan"
stop_loss:
  type: "fixed_pct"
  value: 0.5
"""


def _write_strategy(tmp_path: Path, yaml_name: str, yaml_text: str) -> Path:
    strategies_dir = tmp_path / "strategies"
    strategies_dir.mkdir(parents=True, exist_ok=True)
    (strategies_dir / f"{yaml_name}.yaml").write_text(yaml_text, encoding="utf-8")
    return strategies_dir


def _build_plan(tmp_path: Path, yaml_name: str, yaml_text: str):
    strategies_dir = _write_strategy(tmp_path, yaml_name, yaml_text)
    loaded = load_strategies(str(strategies_dir), strategy_name=yaml_name)
    return plan_for_strategies(loaded.values(), mode="precise", planner_mode=PlannerMode.WARN)


class TestPlannerFlagsLayeringAsDepth:
    def test_layering_plan_is_validated_and_screening(self, tmp_path):
        plan = _build_plan(tmp_path, _LAYERING_STRATEGY_NAME, _LAYERING_STRATEGY_YAML)
        assert plan.validation_status == "VALIDATED", plan.coverage_summary()
        assert plan.depth_actor_trust_tiers == {"LayeringActor": "SCREENING"}
        assert plan.is_promotable is False


class TestSharedBoundaryDepthGuardRejectsLayering:
    """Same shared-boundary guard the DepthSnapshotActor probe already covers
    (test_run_backtest_cache_guard.py) — LayeringActor must trip it too,
    purely via the additive DEPTH_ACTORS extension (no cache-evaluator code
    change needed)."""

    def test_raise_if_depth_actors_required_rejects_layering(self, tmp_path):
        from backend_nautilus.backtest.nautilus_cache_evaluator import (
            NautilusCacheDepthUnsupportedError,
            _raise_if_depth_actors_required,
        )

        strategies_dir = _write_strategy(
            tmp_path, _LAYERING_STRATEGY_NAME, _LAYERING_STRATEGY_YAML
        )

        with pytest.raises(NautilusCacheDepthUnsupportedError) as exc_info:
            _raise_if_depth_actors_required(
                [_LAYERING_STRATEGY_NAME], strategies_dir=str(strategies_dir)
            )
        assert "LayeringActor" in str(exc_info.value)

    def test_evaluate_from_nautilus_cache_raises_for_layering_strategy(self, tmp_path):
        from backend_nautilus.backtest.nautilus_cache_evaluator import (
            NautilusCacheDepthUnsupportedError,
            evaluate_from_nautilus_cache,
        )

        strategies_dir = _write_strategy(
            tmp_path, _LAYERING_STRATEGY_NAME, _LAYERING_STRATEGY_YAML
        )

        with pytest.raises(NautilusCacheDepthUnsupportedError) as exc_info:
            evaluate_from_nautilus_cache(
                _LAYERING_STRATEGY_NAME,
                "2026-07-09",
                "2026-07-09",
                strategies_dir=str(strategies_dir),
                cache_dir=str(tmp_path / "cache"),
            )

        assert "LayeringActor" in str(exc_info.value)
        assert "cache" in str(exc_info.value).lower()

    def test_batch_evaluate_from_nautilus_cache_raises_for_layering_strategy(self, tmp_path):
        from backend_nautilus.backtest.nautilus_cache_evaluator import (
            NautilusCacheDepthUnsupportedError,
            batch_evaluate_from_nautilus_cache,
        )

        strategies_dir = _write_strategy(
            tmp_path, _LAYERING_STRATEGY_NAME, _LAYERING_STRATEGY_YAML
        )

        with pytest.raises(NautilusCacheDepthUnsupportedError):
            batch_evaluate_from_nautilus_cache(
                [_LAYERING_STRATEGY_NAME],
                "2026-07-09",
                "2026-07-09",
                strategies_dir=str(strategies_dir),
                cache_dir=str(tmp_path / "cache"),
            )

    def test_run_backtest_cli_guard_rejects_layering(self, tmp_path, capsys):
        """CLI-level guard (`_abort_if_cache_depth_conflict`) — same predicate,
        same fail-closed shape as the DepthSnapshotActor probe."""
        from scripts.run_backtest_nautilus import _abort_if_cache_depth_conflict

        plan = _build_plan(tmp_path, _LAYERING_STRATEGY_NAME, _LAYERING_STRATEGY_YAML)
        assert plan.depth_actor_trust_tiers

        with pytest.raises(SystemExit) as exc_info:
            _abort_if_cache_depth_conflict(plan, use_nautilus_cache=True)

        assert exc_info.value.code == 1
        captured = capsys.readouterr()
        assert "--use-nautilus-cache" in captured.out
        assert "LayeringActor" in captured.out


class TestCacheBuildCodePathByteIdentical:
    """Invariant A (this WU is where it's proven): the Cribado cache build
    code path stays byte-identical — no reference to the raw-L2 loader
    anywhere in the cache-build source. The ONLY change touching the cache
    boundary is the additive `DEPTH_ACTORS` extension the EXISTING guard
    already consumes."""

    _CACHE_BUILD_FILES = (
        "scripts/build_cache_nautilus.py",
        "backend_nautilus/backtest/cache_build_core.py",
        "backend_nautilus/backtest/nautilus_cache_evaluator.py",
    )
    _FORBIDDEN_TOKENS = (
        "load_raw_l2",
        "iter_raw_l2",
        "RawL2Snapshot",
        "DepthL2Reconstructor",
        "add_raw_l2_data_to_engine",
        "feed_raw_l2_for_day_if_active",
    )

    def test_cache_build_source_never_references_raw_l2_loader(self):
        root = Path(__file__).resolve().parents[2]
        for rel_path in self._CACHE_BUILD_FILES:
            path = root / rel_path
            assert path.exists(), f"expected cache-build file missing: {path}"
            source = path.read_text(encoding="utf-8")
            for token in self._FORBIDDEN_TOKENS:
                assert not re.search(rf"\b{re.escape(token)}\b", source), (
                    f"{rel_path} references raw-L2 loader token {token!r} — "
                    "the Cribado cache build path must stay byte-identical "
                    "(design invariant A: loader never imported into cache build)"
                )
