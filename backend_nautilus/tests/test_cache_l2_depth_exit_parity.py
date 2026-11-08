"""Ported Spoofing exits fail closed in Cribado before cache access.

The historical JD-B-001 fixture also retains defense-in-depth checks for an
intentionally inactive depth bridge. Those unit probes do not execute a fresh
Replay or establish cache/replay fill parity for an active raw-L2 strategy.
"""
from __future__ import annotations

import pytest

STRATEGY_NAME = "jdb001_unported_depth_exit_parity"

# Preserve the historical fixture identity; Spoofing is now ported, SCREENING-only.
_YAML = """
name: "{name}"
version: "1.0"
description: "JD-B-001 fixture: ported SCREENING depth exit_condition (spoofing_detected)."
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
    description: "ported depth exit requires fresh Replay, never Cribado"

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


def test_ported_spoofing_exit_maps_to_screening_actor(strategies_dir):
    from backend_nautilus.backtest.actor_planner import PlannerMode, plan_for_strategies
    from backend_nautilus.signals.strategy_loader import load_strategies

    strategies = list(load_strategies(str(strategies_dir), strategy_name=STRATEGY_NAME).values())
    assert strategies, "fixture strategy must load"
    plan = plan_for_strategies(strategies, mode="precise", planner_mode=PlannerMode.WARN)
    assert plan.depth_actor_trust_tiers == {"SpoofingActor": "SCREENING"}
    assert not plan.is_promotable


@pytest.mark.parametrize("batch", [False, True])
def test_cache_public_entrypoints_reject_depth_exit_before_access(strategies_dir, tmp_path, batch):
    from backend_nautilus.backtest.nautilus_cache_evaluator import (
        NautilusCacheDepthUnsupportedError,
        batch_evaluate_from_nautilus_cache,
        evaluate_from_nautilus_cache,
    )

    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "untouched.pkl.gz").write_bytes(b"must not be opened")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    evaluate = batch_evaluate_from_nautilus_cache if batch else evaluate_from_nautilus_cache
    with pytest.raises(NautilusCacheDepthUnsupportedError) as error:
        evaluate([STRATEGY_NAME] if batch else STRATEGY_NAME, "2026-03-10", "2026-03-10",
                 strategies_dir=str(strategies_dir), cache_dir=str(cache))
    assert "SpoofingActor" in str(error.value)
    assert "fresh Replay Nautilus" in str(error.value)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


def test_cache_context_rejects_an_intentionally_inactive_depth_exit(strategies_dir):
    """An inactive depth bridge must reject the exit even below the public guard."""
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


def test_replay_validator_rejects_an_intentionally_inactive_depth_bridge(strategies_dir):
    """Unit validator contract, not an executed Replay with a raw-L2 feed."""
    from types import SimpleNamespace

    from backend_nautilus.signals.models import BacktestInvalidStrategyError
    from backend_nautilus.signals.strategy_loader import load_strategies
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    strategies = load_strategies(str(strategies_dir), strategy_name=STRATEGY_NAME)

    obj = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    obj._trigger_evaluator = SimpleNamespace(_backtest_mode=True, _backtest_mode_str="precise")
    # Deliberately inactive unit bridge, not the production Replay setup
    # for this ported raw-L2 indicator.
    obj._bridge = SimpleNamespace(get_module=lambda name: None if name == "depth" else object())
    obj._strategies = strategies
    obj._config = SimpleNamespace(backtest_mode="precise")

    with pytest.raises(BacktestInvalidStrategyError, match="depth"):
        obj._validate_exit_condition_modules()
