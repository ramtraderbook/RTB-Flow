"""Parity guard: dependency plan must match full plan behavior in compat path."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pandas as pd
import pytest
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.actor_planner import PlannerMode, plan_for_strategies
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import (
    build_registry_and_actors,
    build_strategy,
    run_replay_loop,
)
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.signals.models import SignalCondition
from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir


PROJECT_ROOT = Path(__file__).resolve().parents[2]
STRATEGIES_DIR = PROJECT_ROOT / "backend" / "signals" / "strategies"
DAY = "2026-03-10"
REQUIRED_DATA_FILES = (f"btcusdt/aggTrades/{DAY}.parquet",)
# Guard: resolve_data_dir raises only when both local data/ and committed fixture are absent.
# On a standard CI checkout the committed fixture satisfies this automatically.
try:
    DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
    _DATA_AVAILABLE = True
except FileNotFoundError:
    DATA_DIR = PROJECT_ROOT / "data"  # placeholder — never accessed when _DATA_AVAILABLE=False
    _DATA_AVAILABLE = False
AGG_TRADES = DATA_DIR / "btcusdt" / "aggTrades" / f"{DAY}.parquet"
REPLAY_START_MS = 1_773_100_800_000
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


def _run_for_plan(strategy_name: str, actor_names: set[str] | None):
    registry, actors_with_bar, actors_tick = build_registry_and_actors(
        data_dir=DATA_DIR,
        replay_start_ms=REPLAY_START_MS,
        instrument_id=INSTRUMENT_ID,
        trader_id=f"PLANNER-PARITY-{strategy_name}",
        verbose=False,
    )
    if actor_names is not None:
        actors_with_bar = [a for a in actors_with_bar if a.__class__.__name__ in actor_names]
        actors_tick = [a for a in actors_tick if a.__class__.__name__ in actor_names]

    config = BacktestConfig(
        strategy_file=str(STRATEGIES_DIR),
        strategy_name=strategy_name,
        execution_mode="compat_fixed_slippage",
    )
    build_strategy(
        registry=registry,
        instrument_id=INSTRUMENT_ID,
        strategies_dir=str(STRATEGIES_DIR),
        backtest_config=config,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
    )

    df = pd.read_parquet(AGG_TRADES).head(50_000)
    result = run_replay_loop(
        df_trades=df,
        actors_with_bar=actors_with_bar,
        actors_tick=actors_tick,
        instrument_id=INSTRUMENT_ID,
        strategy=actors_tick[-1],
        verbose=False,
    )
    return result.signals, result.trade_history


def _normalize_signal(signal) -> tuple:
    signal_type = getattr(signal.type, "value", signal.type)
    return (
        signal_type,
        signal.timestamp,
        signal.convergence_score,
        signal.market_mode,
        signal.strategy_name,
    )


def _normalize_trade(trade: dict) -> tuple:
    return (
        trade.get("side") or trade.get("direction") or trade.get("entry_side"),
        trade.get("entry_time"),
        trade.get("exit_time"),
        trade.get("entry_price"),
        trade.get("exit_price"),
        trade.get("quantity") or trade.get("qty"),
        trade.get("pnl") or trade.get("realized_pnl"),
    )


@pytest.mark.signal_parity
@pytest.mark.skipif(not _DATA_AVAILABLE, reason="aggTrades fixture data absent — skip replay-based signal parity check")
def test_dependency_plan_vs_full_plan_signal_equality():
    strategy_name = "05152026_diagnostic_vwap_tap_fidelity"
    strategy = list(load_strategies(str(STRATEGIES_DIR), strategy_name=strategy_name).values())[0]
    dependency_plan = plan_for_strategies(
        [strategy],
        mode="precise",
        include_context=True,
        planner_mode=PlannerMode.WARN,
    )

    full_signals, full_trades = _run_for_plan(strategy_name, actor_names=None)
    dep_signals, dep_trades = _run_for_plan(strategy_name, actor_names=set(dependency_plan.actors))

    assert [_normalize_signal(sig) for sig in dep_signals] == [
        _normalize_signal(sig) for sig in full_signals
    ]
    assert [_normalize_trade(trade) for trade in dep_trades] == [
        _normalize_trade(trade) for trade in full_trades
    ]


@pytest.mark.signal_parity
def test_missing_dependency_detection_blocks_before_replay():
    """Strict dependency planning blocks unsupported indicators before replay."""
    strategy_name = "05152026_diagnostic_vwap_tap_fidelity"
    strategy = deepcopy(
        list(load_strategies(str(STRATEGIES_DIR), strategy_name=strategy_name).values())[0]
    )
    strategy.required_conditions.append(
        SignalCondition(
            module="general",
            indicator="liq_fake_missing_dependency",
            operator=">",
            value=0,
            description="Synthetic unsupported dependency for planner gate test",
        )
    )

    plan = plan_for_strategies(
        [strategy],
        mode="precise",
        include_context=True,
        planner_mode=PlannerMode.STRICT,
    )

    assert plan.validation_status == "BLOCKED"
    assert "liq_fake_missing_dependency" in plan.coverage_summary()["unsupported_indicators"]
