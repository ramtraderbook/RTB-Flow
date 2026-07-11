"""JD-B-001 regression test — cache<->replay parity for an UNPORTED-depth
exit_condition strategy.

This is the exact class of strategy the JD-B-001 finding identified as
falling through the cracks of the earlier depth-skip fix:

- ``_raise_if_depth_actors_required`` (nautilus_cache_evaluator.py, runs at
  BOTH public entrypoints BEFORE any cache load) only blocks a strategy
  whose actor plan needs a PORTED depth actor (DepthSnapshotActor/
  WallActor/StackingActor/ExhaustionActor — the ``dom_*``/``walls_*``/
  ``stacking_*``/``sat_*`` family). A strategy referencing an UNPORTED
  depth indicator (``pulling_*``/``spoofing_*``/``layering_*``) maps to NO
  actor at all, so ``depth_actor_trust_tiers`` is empty and this guard lets
  it through — it is the ONLY class of strategy that can reach L2
  (``_build_strategy_context``'s ``_validate_exit_condition_modules()``
  call) with a ``module: "depth"`` exit_condition in production.
- The fresh replay's ``on_start`` runs the SAME guard unscoped and flags
  such a strategy ``BacktestInvalidStrategyError`` at t=0 (depth is
  genuinely inactive — no depth data is ever fed in precise/compat mode
  for an unported indicator).
- Before this fix, the cache lane's L2 call passed
  ``skip_modules={"depth"}``, so it silently let the strategy through
  instead of matching the replay's terminal INVALID classification — a
  cache<->replay divergence that only surfaces (mid-run, lazily, and only
  if a position ever opens) via a different code path, or never surfaces
  at all if no position opens during the requested window.

This test proves the divergence is closed: the cache lane now classifies
such a strategy ``invalid_strategy=True`` at context-build time, the SAME
terminal classification the fresh replay assigns at t=0.
"""
from __future__ import annotations

import pytest

STRATEGY_NAME = "jdb001_unported_depth_exit_parity"

# spoofing_detected is a real depth indicator (module: "depth") that maps to
# NO Nautilus actor (unported — see backend_nautilus/backtest/actor_planner.py
# DEPTH_ACTORS / _actors_for_ref; confirmed empty via plan_for_strategies in
# this test). It therefore sails through `_raise_if_depth_actors_required`
# (empty `depth_actor_trust_tiers`) and is the real production path that
# reaches L2 with a depth exit_condition.
_YAML = """
name: "{name}"
version: "1.0"
description: "JD-B-001 fixture: UNPORTED depth indicator exit_condition (spoofing_detected)."
direction: "LONG"
enabled: true
primary_timeframe: "5m"
cooldown_seconds: 600
max_daily_trades: 50

allowed_market_modes:
  - RANGE
  - TRENDING_BULLISH
  - TRENDING_BEARISH
  - TRANSITION

required_conditions:
  - module: "general"
    indicator: "vwap_session_tap"
    operator: "=="
    value: true
    description: "entry condition, irrelevant to this fixture"

optional_conditions:
  min_required: 0
  conditions: []

exit_conditions:
  - module: "depth"
    indicator: "spoofing_detected"
    operator: "=="
    value: true
    description: "unported depth indicator — reaches L2 in production"

stop_loss:
  type: "fixed_pct"
  value: 0.3

take_profit:
  type: "rr_ratio"
  value: 1.0

position_size:
  sizing_mode: "fixed_usd"
  fixed_usd_amount: 333.33

exit_config:
  trailing:
    enabled: false
  tp1_close_pct: 100
  context_invalidation: false
  max_hold_seconds: 1800
  exit_on_exhaustion: false

tags:
  - test
""".format(name=STRATEGY_NAME)


@pytest.fixture
def strategies_dir(tmp_path):
    d = tmp_path / "strategies"
    d.mkdir()
    (d / f"{STRATEGY_NAME}.yaml").write_text(_YAML, encoding="utf-8")
    return d


def test_unported_depth_indicator_maps_to_no_actor(strategies_dir):
    """Precondition: confirm spoofing_detected is genuinely unported (empty
    depth_actor_trust_tiers), so _raise_if_depth_actors_required passes it
    through — this is what makes it the real production path to L2."""
    from backend_nautilus.backtest.actor_planner import PlannerMode, plan_for_strategies
    from backend_nautilus.signals.strategy_loader import load_strategies

    strategies = list(load_strategies(str(strategies_dir), strategy_name=STRATEGY_NAME).values())
    assert strategies, "fixture strategy must load"
    plan = plan_for_strategies(strategies, mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.depth_actor_trust_tiers == {}, (
        "spoofing_detected must map to NO depth actor for this test to exercise "
        "the real production path to L2 (an unported depth indicator)"
    )


def test_depth_guard_does_not_block_unported_depth_strategy(strategies_dir):
    """_raise_if_depth_actors_required must NOT reject this strategy (unlike
    a PORTED-depth strategy such as momentum_long/dom_imbalance_pct) — it
    sails through to _build_strategy_context/L2, which is the point of this
    fixture."""
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        _raise_if_depth_actors_required,
    )

    # Must not raise.
    _raise_if_depth_actors_required([STRATEGY_NAME], str(strategies_dir))


def test_cache_lane_classifies_unported_depth_exit_as_invalid_like_replay(strategies_dir):
    """The core JD-B-001 parity assertion: an unported-depth-exit strategy
    is flagged invalid_strategy=True at cache-lane context-build time — the
    SAME terminal classification a fresh replay assigns at t=0 via its
    unscoped on_start `_validate_exit_condition_modules()` call (depth is
    inactive in both lanes for this indicator)."""
    from backend_nautilus.backtest.nautilus_cache_evaluator import _build_strategy_context

    ctx = _build_strategy_context(
        STRATEGY_NAME,
        strategies_dir=str(strategies_dir),
        date_from="2026-03-10",
        date_to="2026-03-10",
        initial_capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        taker_fee=0.00055,
        execution_mode="compat_fixed_slippage",
    )
    assert ctx.invalid_strategy is True
    assert ctx.invalid_error is not None
    assert "depth" in ctx.invalid_error
    # The message must name WHY it was rejected — an exit_condition on an
    # inactive module — not just mention "depth" incidentally.
    assert "exit_condition" in ctx.invalid_error


def test_fresh_replay_on_start_raises_the_same_error(strategies_dir):
    """Direct proof of parity: the fresh replay's on_start path
    (`_validate_exit_condition_modules`, unscoped, called on a strategy
    object with depth inactive) raises BacktestInvalidStrategyError for the
    exact same reason the cache lane flags invalid_strategy=True above."""
    from types import SimpleNamespace

    from backend_nautilus.signals.models import BacktestInvalidStrategyError
    from backend_nautilus.signals.strategy_loader import load_strategies
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    strategies = load_strategies(str(strategies_dir), strategy_name=STRATEGY_NAME)

    obj = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    obj._trigger_evaluator = SimpleNamespace(_backtest_mode=True, _backtest_mode_str="precise")
    # Depth genuinely inactive — mirrors both the cache lane's bridge and a
    # real replay run in precise mode with no depth actor built.
    obj._bridge = SimpleNamespace(get_module=lambda name: None if name == "depth" else object())
    obj._strategies = strategies
    obj._config = SimpleNamespace(backtest_mode="precise")

    with pytest.raises(BacktestInvalidStrategyError, match="depth"):
        obj._validate_exit_condition_modules()
