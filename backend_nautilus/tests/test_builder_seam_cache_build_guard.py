"""Tests for the `cache_build` kwarg on `build_raw_actors_and_strategy()` (Tier 2b, D3).

Strict TDD: written BEFORE the kwarg exists, so they are expected to FAIL
(TypeError on unexpected kwarg) until T2b.1 lands.

Scope (design D3): an explicit, default-off `cache_build: bool = False` keyword
makes the shared builder seam itself authoritative for the full-canonical-plan
guard, ONLY when a cache-build caller opts in. Backtest (legitimate reduced
plan) and live (full plan, no cache artifact) must be completely unaffected.

Cases covered:
  guard-fires-canonical   — cache_build=True + full canonical plan does NOT raise
  guard-fires-reduced     — cache_build=True + reduced plan RAISES CacheBuildPlanError
  guard-fires-reordered   — cache_build=True + reordered full plan RAISES (order-sensitive)
  guard-fires-none-plan   — cache_build=True + actor_plan=None RAISES (getattr default [])
  guard-off-default       — cache_build=False (default) + reduced plan does NOT raise
                             (locks backtest's legitimate reduced-plan path)
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER, ActorPlan, full_actor_plan
from backend_nautilus.backtest.cache_build_core import CacheBuildPlanError
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy


def _pruned_plan() -> ActorPlan:
    """Plan with a single actor — simulates a dependency-pruned backtest plan."""
    return ActorPlan(actors=["VWAPActor"])


def _reordered_plan() -> ActorPlan:
    """Plan with all 19 actors but swapped order (list-comparison, never set)."""
    actors = list(FULL_ACTOR_ORDER)
    actors[0], actors[1] = actors[1], actors[0]
    return ActorPlan(actors=actors)


def _call_builder(*, actor_plan, cache_build: bool):
    """Minimal call into build_raw_actors_and_strategy with strategy loading
    short-circuited via monkeypatch, so the test only exercises the guard
    check that happens before any actor construction / strategy loading.
    """
    with patch(
        "backend_nautilus.signals.strategy_loader.load_strategies",
        return_value=[],
    ):
        return build_raw_actors_and_strategy(
            registry=MagicMock(),
            data_dir=Path("."),
            instrument_id=MagicMock(),
            replay_start_ms=0,
            strategies_dir="unused",
            backtest_config=MagicMock(strategy_name=None, execution_mode="compat_fixed_slippage"),
            live_mode=False,
            verbose=False,
            actor_plan=actor_plan,
            cache_build=cache_build,
        )


# ---------------------------------------------------------------------------
# guard-fires-canonical — cache_build=True + full plan: does NOT raise
# ---------------------------------------------------------------------------

def test_cache_build_true_with_canonical_plan_does_not_raise():
    plan = full_actor_plan()
    actors, strategy = _call_builder(actor_plan=plan, cache_build=True)
    assert len(actors) == len(FULL_ACTOR_ORDER)
    assert strategy is not None


# ---------------------------------------------------------------------------
# guard-fires-reduced — cache_build=True + reduced plan: RAISES
# ---------------------------------------------------------------------------

def test_cache_build_true_with_reduced_plan_raises():
    with pytest.raises(CacheBuildPlanError):
        _call_builder(actor_plan=_pruned_plan(), cache_build=True)


# ---------------------------------------------------------------------------
# guard-fires-reordered — cache_build=True + reordered full plan: RAISES
# ---------------------------------------------------------------------------

def test_cache_build_true_with_reordered_plan_raises():
    with pytest.raises(CacheBuildPlanError):
        _call_builder(actor_plan=_reordered_plan(), cache_build=True)


# ---------------------------------------------------------------------------
# guard-fires-none-plan — cache_build=True + actor_plan=None: RAISES
# ---------------------------------------------------------------------------

def test_cache_build_true_with_none_plan_raises():
    """A cache builder that forgot to pass actor_plan also fails loud:
    assert_full_canonical_plan(None) -> getattr(None, "actors", []) == [] which
    != FULL_ACTOR_ORDER, so it raises (design D3, no special-casing needed).
    """
    with pytest.raises(CacheBuildPlanError):
        _call_builder(actor_plan=None, cache_build=True)


# ---------------------------------------------------------------------------
# guard-off-default — cache_build=False (default) + reduced plan: does NOT raise
# ---------------------------------------------------------------------------

def test_cache_build_false_default_with_reduced_plan_does_not_raise():
    """Locks the backtest path: a legitimately reduced dependency plan must
    NOT be rejected when cache_build is not set (default False).
    """
    actors, strategy = _call_builder(actor_plan=_pruned_plan(), cache_build=False)
    assert len(actors) == 1
    assert strategy is not None


def test_cache_build_defaults_to_false_when_omitted():
    """cache_build is opt-in: omitting the kwarg entirely must behave exactly
    like cache_build=False (no signature break for existing callers).
    """
    with patch(
        "backend_nautilus.signals.strategy_loader.load_strategies",
        return_value=[],
    ):
        actors, strategy = build_raw_actors_and_strategy(
            registry=MagicMock(),
            data_dir=Path("."),
            instrument_id=MagicMock(),
            replay_start_ms=0,
            strategies_dir="unused",
            backtest_config=MagicMock(strategy_name=None, execution_mode="compat_fixed_slippage"),
            live_mode=False,
            verbose=False,
            actor_plan=_pruned_plan(),
        )
    assert len(actors) == 1
    assert strategy is not None
