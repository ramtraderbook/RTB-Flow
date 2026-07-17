"""E2E: depth data must actually reach the production Nautilus backtest engine.

HISTORICAL CONTEXT — the defect this test was written to catch (fixed, kept
as a regression guard): as of 2026-07-02, `add_depth_data_to_engine()`
(`backend_nautilus/backtest/engine_runner.py`) had ZERO production callers.
Both real run loops in `scripts/run_backtest_nautilus.py` only called
`engine.add_data(ticks/bars)` + `engine.sort_data()` + `engine.run()` — depth
snapshots were never fed, so `DepthSnapshotActor`/`WallActor`/`StackingActor`/
`ExhaustionActor` never received `BucketedDepthSnapshot` and every depth
registry key stayed `None` in every real Cribado/Replay run, even when a
strategy referenced `dom_*`/wall/stacking/exhaustion keys. That gap is now
CLOSED — the feed is wired into both real run loops (Task 1.3/1.4) and
`RegistryBridge`'s `depth_active` flag activates the `depth` module for
evaluation whenever the dependency plan includes a depth actor (no more
hard-block in `precise` mode) — depth indicators are fed AND
evaluator-active in production, not just actor-published.

This test drives the REAL production wiring chain — `plan_for_strategies`
(from a real depth-key strategy YAML, loaded via `strategy_loader`) ->
`build_raw_actors_and_strategy` (the exact actor factory
`scripts/run_backtest_nautilus.py` calls) -> a REAL `nautilus_trader`
`BacktestEngine` -> `feed_depth_for_day_if_active` (the single gated feed
call site `scripts/run_backtest_nautilus.py`'s two run loops both invoke,
Task 1.3/1.4) — and asserts the DOM registry key lands non-None after
`engine.run()`. It deliberately does NOT register `YAMLSignalStrategy` on
the engine — this test's job is ACTOR data delivery specifically, kept
narrow and independent from `YAMLSignalStrategy`/`trigger_evaluator`
condition-evaluation coverage, which lives in its own tests
(`test_registry_bridge.py`'s `depth_active` coverage, plus the momentum
depth-activation nightly test in `test_actor_planner_parity.py`).

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_backtest_depth_feed_e2e.py -v
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money

from backend_nautilus.backtest.actor_planner import PlannerMode, plan_for_strategies
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator

_DEPTH_DAY = "2026-06-27"
_DEPTH_STRATEGY_NAME = "depth_feed_e2e_probe"

_DEPTH_STRATEGY_YAML = """\
name: "Depth_Feed_E2E_Probe"
version: "2.0"
description: "Test-only strategy — proves depth data reaches the engine (PR1)."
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
    description: "Depth feed E2E probe — requires DepthSnapshotActor in the plan"
stop_loss:
  type: "fixed_pct"
  value: 0.5
"""

_NON_DEPTH_STRATEGY_NAME = "non_depth_control"
_NON_DEPTH_STRATEGY_YAML = """\
name: "Non_Depth_Control"
version: "2.0"
description: "Test-only control strategy — no depth actor should ever be planned/fed."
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
    description: "Harmless always-supported condition (never evaluated in this test)"
stop_loss:
  type: "fixed_pct"
  value: 0.5
"""


def _write_depth_snapshot_parquet(path: Path, day: str, n_rows: int = 5) -> None:
    ts_base_ms = pd.Timestamp(f"{day}T00:00:00Z").value // 1_000_000
    rows = []
    for r in range(n_rows):
        ts_ms = ts_base_ms + r * 1_000
        row = {"timestamp": ts_ms, "mark_price": 70_050.5}
        for i in range(20):
            row[f"bid_price_{i}"] = 70_000.0 - i * 100.0
            row[f"bid_qty_{i}"] = round(1.0 + i * 0.01, 3)
            row[f"ask_price_{i}"] = 70_100.0 + i * 100.0
            row[f"ask_qty_{i}"] = round(2.0 + i * 0.01, 3)
        rows.append(row)
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_parquet(path, index=False)


def _build_plan(tmp_path: Path, yaml_name: str, yaml_text: str):
    strategies_dir = tmp_path / "strategies"
    strategies_dir.mkdir(parents=True, exist_ok=True)
    (strategies_dir / f"{yaml_name}.yaml").write_text(yaml_text, encoding="utf-8")
    loaded = load_strategies(str(strategies_dir), strategy_name=yaml_name)
    plan = plan_for_strategies(loaded.values(), mode="precise", planner_mode=PlannerMode.WARN)
    return plan


def _build_engine_actors_registry(tmp_path: Path, plan) -> tuple[BacktestEngine, list, RegistryAdapter]:
    """Mirror `scripts/run_backtest_nautilus.py`'s engine + actor wiring exactly
    (real BacktestEngine, real build_raw_actors_and_strategy, real
    dependency_plan_active semantics — a VALIDATED plan drives the actor_plan
    param), minus registering YAMLSignalStrategy on the engine (see module
    docstring: keeps this test's failure signal specific to the feed defect)."""
    instrument = make_instrument()
    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId("DEPTH-FEED-E2E-001"),
            logging=LoggingConfig(log_level="ERROR"),
        )
    )
    engine.add_venue(
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(500.0, USDT)],
        default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)

    registry = RegistryAdapter()
    dependency_plan_active = plan.validation_status == "VALIDATED"
    actors, _strategy = build_raw_actors_and_strategy(
        registry=registry,
        data_dir=tmp_path,
        instrument_id=instrument.id,
        replay_start_ms=0,
        strategies_dir=str(tmp_path / "strategies"),
        backtest_config=_backtest_config(),
        actor_plan=plan if dependency_plan_active else None,
    )
    for actor in actors:
        engine.add_actor(actor)

    # One trade tick so `engine.run()` has something to dispatch besides depth data.
    ts_base_ms = pd.Timestamp(f"{_DEPTH_DAY}T00:00:00Z").value // 1_000_000
    tick = TradeTick(
        instrument_id=instrument.id,
        price=instrument.make_price(70_050.0),
        size=instrument.make_qty(0.01),
        aggressor_side=AggressorSide.BUYER,
        trade_id=TradeId("T-DEPTH-FEED-E2E-0"),
        ts_event=ts_base_ms * 1_000_000,
        ts_init=ts_base_ms * 1_000_000,
    )
    engine.add_data([tick], sort=False)

    return engine, actors, registry


def _backtest_config(**overrides):
    from backend_nautilus.backtest.config import BacktestConfig

    defaults = dict(strategy_file="", strategy_name=None, execution_mode="nautilus_trade_fill")
    defaults.update(overrides)
    return BacktestConfig(**defaults)


class TestDepthFeedReachesTheEngine:
    """Task 1.1 (RED) — the teeth check. Must FAIL on current master: no
    production call site feeds depth into either run loop, and (until Task
    1.3/1.4) `feed_depth_for_day_if_active` does not exist at all —
    importing it from `engine_runner` raises ImportError."""

    def test_depth_actor_is_planned(self, tmp_path):
        """Sanity precondition: the dependency planner must pull
        DepthSnapshotActor into the plan for a dom_*-referencing strategy —
        otherwise the positive check below would fail for the wrong reason."""
        plan = _build_plan(tmp_path, _DEPTH_STRATEGY_NAME, _DEPTH_STRATEGY_YAML)
        assert plan.validation_status == "VALIDATED", plan.coverage_summary()
        assert bool(plan.actor_trust_tiers), (
            f"Expected a depth actor trust tier, got: {plan.actor_trust_tiers}"
        )
        assert "DepthSnapshotActor" in plan.actors

    def test_engine_received_depth_data_and_published_a_depth_key(self, tmp_path):
        """THE TEETH CHECK: feed depth via the production gated feed function
        and confirm the engine actually processed it — dom_mid_price (set
        unconditionally from mark_price in DepthSnapshotActor._build_dom_aggregate)
        must be non-None in the registry after engine.run()."""
        from backend_nautilus.backtest.engine_runner import feed_depth_for_day_if_active

        plan = _build_plan(tmp_path, _DEPTH_STRATEGY_NAME, _DEPTH_STRATEGY_YAML)
        engine, _actors, registry = _build_engine_actors_registry(tmp_path, plan)

        depth_dir = tmp_path / "btcusdt" / "depth_snapshots"
        _write_depth_snapshot_parquet(depth_dir / f"{_DEPTH_DAY}.parquet", _DEPTH_DAY)

        depth_active = bool(plan.actor_trust_tiers)
        fed_count = feed_depth_for_day_if_active(
            engine=engine,
            depth_active=depth_active,
            data_dir=str(tmp_path),
            symbol="btcusdt",
            day_str=_DEPTH_DAY,
        )
        assert fed_count == 5, f"Expected 5 BucketedDepthSnapshot fed, got {fed_count}"

        engine.sort_data()
        engine.run()
        engine.dispose()

        assert registry.get("dom_mid_price") is not None, (
            "dom_mid_price is still None after engine.run() — depth data did "
            "not reach DepthSnapshotActor via the production feed path"
        )
        assert registry.get("dom_mid_price") == pytest.approx(70_050.5)


class TestNonDepthControlIsUnaffected:
    """Task 1.2 — non-depth backtests must never invoke the depth feeder.
    Byte-identical guard: `depth_active` computed from a non-depth plan must
    be False, and `feed_depth_for_day_if_active` must be a strict no-op
    (never touches `engine.add_data`, returns 0) even if a depth_snapshots
    parquet happens to exist on disk for that day/symbol."""

    def test_no_depth_actor_planned(self, tmp_path):
        plan = _build_plan(tmp_path, _NON_DEPTH_STRATEGY_NAME, _NON_DEPTH_STRATEGY_YAML)
        assert not plan.actor_trust_tiers
        assert "DepthSnapshotActor" not in plan.actors

    def test_depth_feeder_never_invoked_when_no_depth_actor_planned(self, tmp_path):
        from backend_nautilus.backtest.engine_runner import feed_depth_for_day_if_active

        plan = _build_plan(tmp_path, _NON_DEPTH_STRATEGY_NAME, _NON_DEPTH_STRATEGY_YAML)
        depth_active = bool(plan.actor_trust_tiers)
        assert depth_active is False

        depth_dir = tmp_path / "btcusdt" / "depth_snapshots"
        _write_depth_snapshot_parquet(depth_dir / f"{_DEPTH_DAY}.parquet", _DEPTH_DAY)

        mock_engine = MagicMock()
        fed_count = feed_depth_for_day_if_active(
            engine=mock_engine,
            depth_active=depth_active,
            data_dir=str(tmp_path),
            symbol="btcusdt",
            day_str=_DEPTH_DAY,
        )

        assert fed_count == 0
        mock_engine.add_data.assert_not_called()


class TestDepthConditionEvaluatesWithoutAborting:
    """PR1 Task 1.1 (C4, RED) — the evaluator gap that survives the feed-wiring
    fix above (4f26724). Even though DepthSnapshotActor is planned + fed (see
    `TestDepthFeedReachesTheEngine`), `RegistryBridge.ACTIVE_MODULES["precise"]`
    hard-excludes "depth" — so `TriggerEvaluator._evaluate_condition` raises
    `BacktestInvalidStrategyError` for ANY `module: depth` YAML condition,
    regardless of whether the actor delivered data. Depth stays runtime-dead
    in the evaluator (empirically confirmed defect A1).

    This test wires `RegistryBridge` and `TriggerEvaluator` EXACTLY as
    `YAMLSignalStrategy.on_start()` does — real classes, not mocks/stubs — and
    calls `TriggerEvaluator.evaluate_strategy()`, the real entry point
    `YAMLSignalStrategy._evaluate()` delegates to. `depth_active` is derived
    from the plan the same way PR1's fix threads it through
    `engine_runner.build_raw_actors_and_strategy` ->
    `YAMLSignalStrategyConfig.depth_active` -> `on_start()`'s
    `RegistryBridge(..., depth_active=cfg.depth_active)`.

    MUST FAIL on master: `RegistryBridge.__init__` has no `depth_active`
    keyword yet (TypeError) — and even if it were merely ignored, the
    'precise' active set would still exclude 'depth', so
    `evaluate_strategy()` would raise `BacktestInvalidStrategyError` instead
    of evaluating the condition.
    """

    def test_depth_condition_evaluates_and_produces_a_signal(self, tmp_path):
        plan = _build_plan(tmp_path, _DEPTH_STRATEGY_NAME, _DEPTH_STRATEGY_YAML)
        assert plan.validation_status == "VALIDATED", plan.coverage_summary()
        assert bool(plan.actor_trust_tiers), (
            f"Expected a depth actor trust tier, got: {plan.actor_trust_tiers}"
        )

        registry = RegistryAdapter()
        registry.set("dom_mid_price", 70_050.5)

        # Plan-derived — never hardcoded (matches the production predicate:
        # engine_runner.build_raw_actors_and_strategy's
        # `depth_active = bool(actor_plan is not None and actor_plan.actor_trust_tiers)`).
        depth_active = bool(plan.actor_trust_tiers)
        bridge = RegistryBridge(registry, mode="precise", depth_active=depth_active)

        loaded = load_strategies(str(tmp_path / "strategies"), strategy_name=_DEPTH_STRATEGY_NAME)
        strategy_def = next(iter(loaded.values()))

        evaluator = TriggerEvaluator(bridge, freshness_tracker=None)
        evaluator._backtest_mode = True
        evaluator._backtest_mode_str = "precise"

        context = ContextState(
            evaluated_at=0.0,
            valid_until=1.0e15,
            market_mode="RANGE",
            long_context_allowed=True,
            short_context_allowed=True,
        )

        # THE TEETH CHECK: on master this raises BacktestInvalidStrategyError
        # (or TypeError before depth_active exists) instead of returning.
        result = evaluator.evaluate_strategy(strategy_def, context, now_ms=1_000.0)

        assert result.required_met, "no required conditions were evaluated"
        assert all(result.required_met.values()), (
            f"depth condition did not evaluate truthy: {result.required_met}"
        )
        assert result.signal == "LONG", f"expected LONG signal, got {result.signal!r}"

    def test_non_depth_control_is_unaffected_by_this_evaluator_path(self, tmp_path):
        """Byte-identical guard mirrored at the evaluator level: a non-depth
        plan's derived depth_active is False, and get_module('depth') stays
        None — a `module: depth` condition would still raise, exactly like
        master today."""
        plan = _build_plan(tmp_path, _NON_DEPTH_STRATEGY_NAME, _NON_DEPTH_STRATEGY_YAML)
        assert not plan.actor_trust_tiers

        registry = RegistryAdapter()
        depth_active = bool(plan.actor_trust_tiers)
        assert depth_active is False

        bridge = RegistryBridge(registry, mode="precise", depth_active=depth_active)
        assert bridge.get_module("depth") is None
