"""Regression r3: max_stagnation_days must be correct for BOTH ns and ms
equity curves.

``BacktestMetrics.calculate`` / ``calculate_from_event_ledger`` is SHARED:
  - the native path feeds NANOSECOND timestamps
    (YAMLSignalStrategy._record_native_equity_snapshot, ts_event=ns);
  - the compat/Cribado path feeds MILLISECOND timestamps
    (TradeSimulator.equity_curve, "timestamp ms").

A fixed ns divisor (fix from commit 2a6a23bb) zeroed the ms lanes:
a real 2-day stagnation on an ms curve reported ~0.0. The unit-sniff fix
makes the divisor per-timestamp so BOTH conventions yield real days.
"""
from __future__ import annotations

import pytest

from backend_nautilus.backtest.metrics import BacktestMetrics

NS_PER_DAY = 86_400_000_000_000
MS_PER_DAY = 86_400_000

# Realistic epoch anchors so the sniff threshold (1e15) is exercised the same
# way production does: an ns epoch is ~1.7e18, an ms epoch ~1.7e12.
NS_EPOCH = 1_700_000_000_000_000_000  # ~2023-11 in ns
MS_EPOCH = 1_700_000_000_000  # ~2023-11 in ms


def _curve(epoch: int, per_day: int) -> list:
    """Peak at t=epoch, then 3 real days below peak (2-day stagnation window)."""
    return [
        {"timestamp": epoch + 0 * per_day, "equity": 1_010.0, "peak": 1_010.0, "drawdown_pct": 0.0},
        {"timestamp": epoch + 1 * per_day, "equity": 1_000.0, "peak": 1_010.0, "drawdown_pct": -0.99},
        {"timestamp": epoch + 2 * per_day, "equity": 1_000.0, "peak": 1_010.0, "drawdown_pct": -0.99},
        {"timestamp": epoch + 3 * per_day, "equity": 1_000.0, "peak": 1_010.0, "drawdown_pct": -0.99},
    ]


@pytest.mark.parametrize(
    "epoch,per_day,label",
    [
        (NS_EPOCH, NS_PER_DAY, "nanoseconds"),
        (MS_EPOCH, MS_PER_DAY, "milliseconds"),
    ],
)
def test_max_stagnation_days_real_days_both_units(epoch, per_day, label) -> None:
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
    equity_curve = _curve(epoch, per_day)

    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=trades, initial_capital=1_000.0, equity_curve=equity_curve,
    )

    assert metrics["max_stagnation_days"] == pytest.approx(2.0), (
        f"[{label}] 2 real days of stagnation must report ~2.0 days, got "
        f"{metrics['max_stagnation_days']}"
    )
