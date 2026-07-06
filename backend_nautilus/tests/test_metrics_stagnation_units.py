"""Regression: max_stagnation_days must be computed in REAL days.

Root cause: the equity-curve ``timestamp`` recorded by
``YAMLSignalStrategy._record_native_equity_snapshot`` comes from
``position.get("ts_event")``, which is a Nautilus-native ``ts_event`` in
NANOSECONDS (confirmed empirically: ``native_trades_for_metrics`` divides
``exit_time - entry_time`` by ``1_000_000_000`` to get seconds, and
``test_metrics_eod_synthetic_exclusion.py`` uses ``exit_time=300_000_000_000``
for a 300-second duration).

``BacktestMetrics.calculate`` / ``calculate_from_event_ledger`` divided this
ns timestamp delta by ``86_400_000`` (ms-per-day), which under-divides by a
factor of 1e6, producing a ``max_stagnation_days`` around 1e6x too large for a
real multi-day stagnation window. Empirical evidence: a real 2-day run
produced ``max_stagnation_days: 1,607,787``.

Fix: divide by ``86_400_000_000_000`` (ns-per-day) so the metric is expressed
in real days.
"""
from __future__ import annotations

from backend_nautilus.backtest.metrics import BacktestMetrics

NS_PER_DAY = 86_400_000_000_000


def test_max_stagnation_days_is_real_days_not_1e6x() -> None:
    """2 real days of stagnation (ns timestamps, drawdown from t=1d to t=3d)
    -> ~2.0 days, NOT ~2e6."""
    trades = [
        {
            "realized_pnl": 10.0,
            "pnl_net": 10.0,
            "entry_fee": 0.0,
            "exit_fee": 0.0,
            "convergence_score": 3,
            "market_mode": "RANGE",
            "exit_reason": "take_profit",
            "duration_seconds": 60,
        },
    ]
    # Equity curve: peak at t=0, then 3 real days (in ns) below peak.
    equity_curve = [
        {"timestamp": 0, "equity": 1_010.0, "peak": 1_010.0, "drawdown_pct": 0.0},
        {"timestamp": 1 * NS_PER_DAY, "equity": 1_000.0, "peak": 1_010.0, "drawdown_pct": -0.99},
        {"timestamp": 2 * NS_PER_DAY, "equity": 1_000.0, "peak": 1_010.0, "drawdown_pct": -0.99},
        {"timestamp": 3 * NS_PER_DAY, "equity": 1_000.0, "peak": 1_010.0, "drawdown_pct": -0.99},
    ]

    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=trades, initial_capital=1_000.0, equity_curve=equity_curve,
    )

    assert metrics["max_stagnation_days"] == 2.0, (
        f"max_stagnation_days should be ~2.0 real days (drawdown window "
        f"t=1d..t=3d), got {metrics['max_stagnation_days']} (unit-mismatch "
        f"bug divides ns by ms-per-day, producing a value ~1e6x too large)"
    )
