"""Regression (BUG 3): the end-of-data synthetic close must NOT count in metrics.

Root cause: ``_force_close_native_end_of_data_if_backtest`` writes the final open
position as ``status="CLOSED"``, ``exit_reason="END_OF_DATA"``,
``exit_source="native_end_of_data_synthetic"`` with NO realized_pnl, so
``native_trades_for_metrics`` exports it with ``pnl_net=None`` (correct — auditable
in trades.json). But the metrics path coerced ``_safe_float(None) -> 0.0`` and
``is_winner = 0.0 > 0 -> False``, counting it as a $0 LOSING trade. That
contaminated ``total_trades``, ``win_rate``, ``avg_loss``, ``sharpe``, ``sortino``
and ``total_fees`` (NOT ``total_pnl``, which is equity-based). Bounded to <=1
row/backtest but can flip a borderline finalist — worst for low-trade backtests.

Fix: ``BacktestMetrics.calculate_from_event_ledger`` drops rows whose
``pnl_net``/``realized_pnl`` is None before scoring. The row stays in trades.json.

These tests exercise the REAL ``BacktestMetrics.calculate_from_event_ledger`` and
the REAL ``YAMLSignalStrategy.native_trades_for_metrics`` export — not a mirror.
"""
from __future__ import annotations

import sys
from pathlib import Path

_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from backend_nautilus.backtest.config import BacktestConfig  # noqa: E402
from backend_nautilus.backtest.metrics import BacktestMetrics  # noqa: E402
from backend_nautilus.registry.adapter import RegistryAdapter  # noqa: E402
from backend_nautilus.signals.yaml_signal_strategy import (  # noqa: E402
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)


def _winner_row() -> dict:
    return {
        "realized_pnl": 20.0,
        "pnl_net": 20.0,
        "entry_fee": 0.4,
        "exit_fee": 0.5,
        "convergence_score": 3,
        "market_mode": "RANGE",
        "exit_reason": "take_profit",
        "duration_seconds": 120,
        "status": "CLOSED",
    }


def _eod_synthetic_row() -> dict:
    """Mirror of what native_trades_for_metrics exports for the EOD synthetic close:
    status CLOSED, no realized PnL, pnl_net None, synthetic exit_source."""
    return {
        "realized_pnl": None,
        "pnl_net": None,
        "pnl_gross": None,
        "entry_fee": 0.4,
        "exit_fee": 0.0,
        "convergence_score": 2,
        "market_mode": "RANGE",
        "exit_reason": "END_OF_DATA",
        "exit_source": "native_end_of_data_synthetic",
        "duration_seconds": 300,
        "status": "CLOSED",
    }


def test_eod_synthetic_row_not_counted_in_trade_stats() -> None:
    """1 real winner + 1 EOD synthetic row → win_rate 100%, total_trades 1 (NOT
    50% / 2). FAIL-before: the EOD row was scored as a $0 loser."""
    trades = [_winner_row(), _eod_synthetic_row()]
    equity_curve = [
        {"timestamp": 1, "equity": 1_020.0, "peak": 1_020.0, "drawdown_pct": 0.0},
    ]

    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=trades, initial_capital=1_000.0, equity_curve=equity_curve,
    )

    assert metrics["total_trades"] == 1, (
        f"EOD synthetic close contaminated total_trades: {metrics['total_trades']}"
    )
    assert metrics["win_rate"] == 100.0, (
        f"EOD synthetic close counted as a loser → win_rate {metrics['win_rate']}"
    )
    # The phantom $0 loser also corrupts losers / avg_loss.
    assert metrics["losers"] == 0
    assert metrics["avg_loss"] == 0


def test_eod_synthetic_row_does_not_change_pnl() -> None:
    """total_pnl is equity-based and must be identical with or without the EOD row."""
    equity_curve = [
        {"timestamp": 1, "equity": 1_020.0, "peak": 1_020.0, "drawdown_pct": 0.0},
    ]
    without = BacktestMetrics.calculate_from_event_ledger(
        trades=[_winner_row()], initial_capital=1_000.0, equity_curve=equity_curve,
    )
    with_eod = BacktestMetrics.calculate_from_event_ledger(
        trades=[_winner_row(), _eod_synthetic_row()],
        initial_capital=1_000.0, equity_curve=equity_curve,
    )
    assert with_eod["total_pnl"] == without["total_pnl"]
    assert with_eod["total_trades"] == without["total_trades"] == 1


def test_eod_synthetic_row_real_entry_fee_still_in_total_fees() -> None:
    """JD-R2 item 1: the EOD synthetic close is dropped from WIN/LOSS/count stats,
    but its REAL entry_fee WAS charged to the account/equity, so it must still be
    summed in total_fees. Otherwise total_fees under-reports and is inconsistent
    with the equity-based total_pnl (which already reflects that fee).

    winner fees = 0.4 + 0.5 = 0.9 ; EOD row fees = 0.4 + 0.0 = 0.4 ; total = 1.3.
    FAIL-before: total_fees == 0.9 (EOD entry fee silently dropped)."""
    trades = [_winner_row(), _eod_synthetic_row()]
    equity_curve = [
        {"timestamp": 1, "equity": 1_020.0, "peak": 1_020.0, "drawdown_pct": 0.0},
    ]

    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=trades, initial_capital=1_000.0, equity_curve=equity_curve,
    )

    # Stats still exclude the EOD row (unchanged from BUG3 fix).
    assert metrics["total_trades"] == 1
    assert metrics["win_rate"] == 100.0
    # But its real fee is accounted for.
    assert metrics["total_fees"] == 1.3, (
        f"EOD synthetic entry fee dropped from total_fees: {metrics['total_fees']}"
    )


def test_total_fees_when_only_row_is_eod_synthetic() -> None:
    """Edge: a backtest whose only ledger row is the EOD synthetic close still
    reports its real entry fee. No scored trades → empty stats, but fees paid."""
    equity_curve = [
        {"timestamp": 1, "equity": 1_000.0, "peak": 1_000.0, "drawdown_pct": 0.0},
    ]
    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=[_eod_synthetic_row()], initial_capital=1_000.0, equity_curve=equity_curve,
    )
    assert metrics["total_trades"] == 0
    assert metrics["total_fees"] == 0.4, (
        f"EOD-only ledger lost its real entry fee: {metrics['total_fees']}"
    )


def test_native_export_marks_eod_row_pnl_net_none() -> None:
    """The REAL native_trades_for_metrics export emits pnl_net=None for a synthetic
    EOD close (so the metrics filter can drop it) while keeping the row auditable."""
    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=5)
    strat = YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        )
    )
    strat.native_trade_history.append(
        {
            "id": 1, "entry_side": "BUY", "entry_price": 50_000.0,
            "entry_quantity": 0.010, "entry_fee": 0.3, "entry_time": 0,
            "exit_time": 300_000_000_000, "exit_price": 50_100.0,
            "exit_reason": "END_OF_DATA", "status": "CLOSED",
            "exit_source": "native_end_of_data_synthetic",
            # NO realized_pnl — the synthetic close has no PositionClosed PnL.
        }
    )
    exported = strat.native_trades_for_metrics()
    assert len(exported) == 1
    assert exported[0]["pnl_net"] is None
    assert exported[0]["status"] == "CLOSED"

    # And it drops out of the metrics scoring entirely.
    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=exported, initial_capital=1_000.0,
        equity_curve=[{"timestamp": 1, "equity": 1_000.0, "peak": 1_000.0, "drawdown_pct": 0.0}],
    )
    assert metrics["total_trades"] == 0
