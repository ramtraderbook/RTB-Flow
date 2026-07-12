"""Tests: FitnessEvaluator prefers haircut-adjusted PnL when available (H1 fidelity fix).

Run with default venv:
    python -m pytest tests/test_fitness_haircut_basis.py -v
"""
from __future__ import annotations

from backend.generator.fitness import FitnessEvaluator


def _base_metrics(**overrides) -> dict:
    metrics = {
        "total_pnl": 45.0,
        "profit_factor": 1.5,
        "max_drawdown_pct": 8.0,
        "max_drawdown_abs": 40.0,
        "total_trades": 50,
        "win_rate": 55.0,
        "avg_trade": 0.9,  # raw-PnL-based, 45.0 / 50
        "max_consecutive_losses": 5,
        "avg_win": 2.5,
        "avg_loss": -1.2,
        "sharpe_ratio": 1.2,
        "sortino_ratio": 1.8,
        "avg_duration_seconds": 1200.0,
    }
    metrics.update(overrides)
    return metrics


def _flat_equity(n: int = 10) -> list[dict]:
    return [
        {"timestamp": i * 3600_000, "equity": 500.0 + i, "peak": 500.0 + i, "drawdown_pct": 0.0}
        for i in range(n)
    ]


def test_haircut_present_drives_net_profit_and_avg_trade():
    """When total_pnl_haircut is present, net_profit/avg_trade_pnl derive from it."""
    metrics = _base_metrics(total_pnl_haircut=30.0)  # lower than raw total_pnl=45.0

    result = FitnessEvaluator().evaluate(
        strategy_name="native_run",
        metrics=metrics,
        equity_curve=_flat_equity(),
        trades=[],
        backtest_mode="precise",
        period_days=10,
    )

    assert result.haircut_applied is True
    assert result.net_profit == 30.0
    # avg_trade_pnl recomputed from haircut net_profit, NOT the raw avg_trade key
    assert result.avg_trade_pnl == 30.0 / 50


def test_haircut_absent_falls_back_to_raw_total_pnl():
    """Cribado/compat metrics (no total_pnl_haircut key) stay byte-identical to raw."""
    metrics = _base_metrics()  # no total_pnl_haircut key

    result = FitnessEvaluator().evaluate(
        strategy_name="cribado_run",
        metrics=metrics,
        equity_curve=_flat_equity(),
        trades=[],
        backtest_mode="precise",
        period_days=10,
    )

    assert result.haircut_applied is False
    assert result.net_profit == 45.0
    assert result.avg_trade_pnl == 0.9  # raw "avg_trade" key, unchanged


def test_haircut_applied_zero_trades_does_not_crash():
    """total_trades == 0 guard: avg_trade_pnl must not divide by zero."""
    metrics = _base_metrics(total_pnl_haircut=0.0, total_trades=0)

    result = FitnessEvaluator().evaluate(
        strategy_name="empty_run",
        metrics=metrics,
        equity_curve=[],
        trades=[],
        backtest_mode="precise",
        period_days=10,
    )

    assert result.haircut_applied is True
    assert result.net_profit == 0.0
    # total_trades == 0 → falls back to the raw "avg_trade" key (0.9), guard avoids ZeroDivisionError
    assert result.avg_trade_pnl == 0.9


def test_to_dict_includes_haircut_applied():
    metrics = _base_metrics(total_pnl_haircut=30.0)
    result = FitnessEvaluator().evaluate(
        strategy_name="native_run",
        metrics=metrics,
        equity_curve=_flat_equity(),
        trades=[],
        backtest_mode="precise",
        period_days=10,
    )
    d = result.to_dict()
    assert "haircut_applied" in d
    assert d["haircut_applied"] is True
