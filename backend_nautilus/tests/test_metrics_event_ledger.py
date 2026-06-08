"""Tests for metrics calculated from Nautilus-native event ledger trades."""

from __future__ import annotations

import pytest

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.metrics import BacktestMetrics
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.models import Signal, SignalType
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)


def _build_strategy(initial_capital: float = 1_000.0, leverage: int = 5) -> YAMLSignalStrategy:
    """Kernel-free strategy builder (mirrors test_native_order_creation._build_strategy)."""
    cfg = BacktestConfig(strategy_file="", initial_capital=initial_capital, leverage=leverage)
    return YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        )
    )


def test_calculate_from_event_ledger_matches_calculate_for_same_trade_values() -> None:
    trades = [
        {
            "realized_pnl": 12.0,
            "pnl_net": 12.0,
            "entry_fee": 0.4,
            "exit_fee": 0.5,
            "convergence_score": 3,
            "market_mode": "RANGE",
            "exit_reason": "take_profit",
            "duration_seconds": 120,
        },
        {
            "realized_pnl": -5.0,
            "pnl_net": -5.0,
            "entry_fee": 0.3,
            "exit_fee": 0.3,
            "convergence_score": 2,
            "market_mode": "RANGE",
            "exit_reason": "stop_loss",
            "duration_seconds": 60,
        },
    ]
    equity_curve = [
        {"timestamp": 1, "equity": 1_012.0, "peak": 1_012.0, "drawdown_pct": 0.0},
        {"timestamp": 2, "equity": 1_007.0, "peak": 1_012.0, "drawdown_pct": -0.4940711462},
    ]

    native_metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=trades,
        initial_capital=1_000.0,
        equity_curve=equity_curve,
    )
    proxy_metrics = BacktestMetrics.calculate(
        trades=[BacktestMetrics.event_ledger_trade_proxy(t) for t in trades],
        initial_capital=1_000.0,
        equity_curve=equity_curve,
    )

    assert native_metrics["_source"] == "event_ledger"
    for key, expected in proxy_metrics.items():
        assert native_metrics[key] == expected


def test_calculate_from_event_ledger_empty_marks_source() -> None:
    metrics = BacktestMetrics.calculate_from_event_ledger([], 1_000.0, [])

    assert metrics["_source"] == "event_ledger"
    assert metrics["total_trades"] == 0
    assert metrics["final_capital"] == 1_000.0


# ── TDD RED tests (tasks 1.1 & 1.2) ─────────────────────────────────────────


def test_sizing_shrinks_after_loss() -> None:
    """Sizing uses rolling equity; after a -200 loss on 1000 capital, qty shrinks ~20%.

    RED until _native_entry_quantity reads self._native_current_equity instead of
    cfg.initial_capital.
    """
    strat = _build_strategy(initial_capital=1_000.0, leverage=5)
    sig = Signal(
        type=SignalType.LONG,
        strategy_name="s",
        timestamp=0,
        price=50_000.0,
        position_size_pct=100.0,
    )

    qty_before = strat._native_entry_quantity(sig, 50_000.0)
    assert qty_before == pytest.approx(0.1)

    strat._record_native_equity_snapshot({"realized_pnl": -200.0, "ts_event": 1})

    qty_after = strat._native_entry_quantity(sig, 50_000.0)
    assert qty_after < qty_before
    assert qty_after == pytest.approx(qty_before * 0.8)


def test_pnl_gross_includes_fees() -> None:
    """pnl_gross = realized_pnl + entry_fee + exit_fee; pnl_net = realized_pnl only.

    RED until native_trades_for_metrics computes pnl_gross via the _native_float sum.
    None fees degrade gracefully so that pnl_gross == pnl_net when fees are absent.
    """
    strat = _build_strategy()

    # Trade with explicit fees: gross should be 10.0 + 0.4 + 0.5 = 10.9
    strat.native_trade_history.append(
        {
            "realized_pnl": 10.0,
            "entry_fee": 0.4,
            "exit_fee": 0.5,
            "entry_side": "BUY",
        }
    )
    # Trade with None fees: gross must equal net (no fee double-subtraction)
    strat.native_trade_history.append(
        {
            "realized_pnl": 5.0,
            "entry_fee": None,
            "exit_fee": None,
            "entry_side": "BUY",
        }
    )

    result = strat.native_trades_for_metrics()

    assert len(result) == 2
    assert result[0]["pnl_gross"] == pytest.approx(10.9)
    assert result[0]["pnl_net"] == 10.0
    # None fees must not produce a different gross value
    assert result[1]["pnl_gross"] == pytest.approx(result[1]["pnl_net"])
