"""Tests for metrics calculated from Nautilus-native event ledger trades."""

from __future__ import annotations

from backend_nautilus.backtest.metrics import BacktestMetrics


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
