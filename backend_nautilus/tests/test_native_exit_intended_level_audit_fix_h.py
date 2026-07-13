"""FIX H — intended-level audit honesty in the native trade export.

The exit record already stores both ``exit_intended_price`` (the poll price at
dispatch) and ``exit_signal_price`` (the true SL/TP/exit signal LEVEL). But the
report exporter (native_trades_for_metrics) only surfaced the fill-vs-poll delta
(``exit_fill_delta`` against ``exit_intended_price``), hiding the honest
fill-vs-LEVEL gap. Wire ``exit_signal_price`` + ``exit_signal_fill_delta`` into
the export so slippage/audit can compare the fill against the intended level.

Display/audit ONLY — these fields do NOT feed realized_pnl (pnl_net/pnl_gross
come from Nautilus Position.realized_pnl, untouched here).
"""
from __future__ import annotations

import pytest

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)


def _build_strategy() -> YAMLSignalStrategy:
    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=5)
    return YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        )
    )


def test_export_surfaces_signal_level_and_fill_delta():
    strategy = _build_strategy()
    # A legacy full exit: SL LEVEL was 100.0, poll price 99.9, actual fill 99.5.
    strategy.native_trade_history = [
        {
            "id": 1,
            "entry_side": "BUY",
            "entry_price": 105.0,
            "exit_price": 99.5,
            "exit_fill_price": 99.5,
            "exit_intended_price": 99.9,   # poll price
            "exit_signal_price": 100.0,    # true SL/exit LEVEL
            "exit_reason": "stop_loss",
        }
    ]

    rows = strategy.native_trades_for_metrics()
    row = rows[0]

    # both the intended LEVEL and the actual FILL must be exposed
    assert row["exit_signal_price"] == 100.0, "the intended exit LEVEL must be surfaced"
    assert row.get("exit_fill_price", row["exit_price"]) == 99.5
    # honest fill-vs-level delta (99.5 fill − 100.0 level = −0.5)
    assert row["exit_signal_fill_delta"] == pytest.approx(-0.5)
    # the poll-based delta is still there (unchanged behavior)
    assert row["exit_fill_delta"] == pytest.approx(99.5 - 99.9)
    # audit fields must NOT have manufactured a PnL
    assert row["pnl_net"] is None
