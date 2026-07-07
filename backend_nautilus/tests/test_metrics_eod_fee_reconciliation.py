"""FIX 3b: total_fees reconciliation for the end-of-data synthetic close.

The EOD-synthetic close row (marker + pnl_net=None) is excluded from the persisted
trades.json and from every WIN/LOSS/count trade stat, but its entry fee is a real
cost that was charged to the account — so it MUST stay counted in metrics.total_fees.
This unit test pins that behavior with an explicit open-at-EOD fixture (deterministic,
no data/ dependency).
"""

from __future__ import annotations

from backend_nautilus.backtest.metrics import BacktestMetrics


def _closed_trade(**overrides) -> dict:
    base = {
        "pnl_net": 10.0,
        "entry_fee": 0.5,
        "exit_fee": 0.5,
        "status": "CLOSED",
        "duration_seconds": 300.0,
    }
    base.update(overrides)
    return base


def _eod_synthetic_row(**overrides) -> dict:
    """Last open-at-EOD position: marker + pnl_net None + a real entry fee, exit fee 0."""
    base = {
        "pnl_net": None,
        "entry_fee": 0.5,
        "exit_fee": 0.0,
        "exit_source": "native_end_of_data_synthetic",
        "exit_reason": "END_OF_DATA",
        "status": "CLOSED",
    }
    base.update(overrides)
    return base


def test_total_fees_keeps_eod_entry_fee_while_stats_exclude_row():
    trades = [_closed_trade(), _eod_synthetic_row()]
    equity = [
        {"equity": 1000.0, "peak": 1000.0, "drawdown_pct": 0.0},
        {"equity": 1009.0, "peak": 1009.0, "drawdown_pct": 0.0},
    ]

    metrics = BacktestMetrics.calculate_from_event_ledger(trades, 1000.0, equity)

    # The EOD row is NOT scored as a trade (it has no realized PnL).
    assert metrics["total_trades"] == 1
    # ...but its real entry fee stays in total_fees: closed(0.5+0.5) + eod(0.5+0.0).
    assert metrics["total_fees"] == 1.5


def test_total_fees_matches_scored_rows_when_no_open_at_eod():
    trades = [_closed_trade(), _closed_trade(pnl_net=-3.0)]
    equity = [
        {"equity": 1000.0, "peak": 1000.0, "drawdown_pct": 0.0},
        {"equity": 1007.0, "peak": 1007.0, "drawdown_pct": 0.0},
    ]

    metrics = BacktestMetrics.calculate_from_event_ledger(trades, 1000.0, equity)

    assert metrics["total_trades"] == 2
    assert metrics["total_fees"] == 2.0  # (0.5+0.5) * 2
