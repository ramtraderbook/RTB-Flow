"""Parity guard: dependency plan must match full plan behavior in compat path."""
from __future__ import annotations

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


PROJECT_ROOT = Path("C:/Users/ramir/Desktop/RTB-Flow-v1.0")
DATA_DIR = PROJECT_ROOT / "data"
STRATEGIES_DIR = PROJECT_ROOT / "backend" / "signals" / "strategies"
DAY = "2026-03-10"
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


def test_dependency_plan_matches_full_plan_signals_in_compat_mode():
    if not AGG_TRADES.exists():
        pytest.skip(f"aggTrades not found: {AGG_TRADES}")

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

    assert dep_signals == full_signals
    assert dep_trades == full_trades
