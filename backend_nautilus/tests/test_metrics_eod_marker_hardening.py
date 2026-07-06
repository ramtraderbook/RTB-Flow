"""Hardening (JD-B2 follow-up): EOD exclusion should key off the explicit
``exit_source == "native_end_of_data_synthetic"`` marker, not ONLY the
incidental ``pnl_net is None`` check.

Today the two signals always coincide (the synthetic close never carries a
real PnL), so relying on ``pnl_net is None`` alone works — but it is
fragile: it implicitly assumes the synthetic marker is the ONLY source of a
None PnL. A future exit leg that legitimately writes ``realized_pnl=None``
for some other reason (or a marker set defensively before PnL is populated)
should still be governed by an explicit, intentional signal rather than an
incidental one.

Fix: exclude a row from win/loss/count scoring if EITHER:
  - ``exit_source == "native_end_of_data_synthetic"`` (primary, explicit), OR
  - ``pnl_net``/``realized_pnl`` is None (defensive fallback)

``total_fees`` continues to sum over ALL rows (unchanged, JD-R2 item 1).
"""
from __future__ import annotations

from backend_nautilus.backtest.metrics import BacktestMetrics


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


def test_real_pnl_row_is_never_excluded_regardless_of_marker() -> None:
    """A normal closed trade with a real pnl_net and no EOD marker must always
    be scored — the hardening must not introduce any new false exclusion."""
    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=[_winner_row()],
        initial_capital=1_000.0,
        equity_curve=[{"timestamp": 1, "equity": 1_020.0, "peak": 1_020.0, "drawdown_pct": 0.0}],
    )
    assert metrics["total_trades"] == 1
    assert metrics["win_rate"] == 100.0


def test_eod_marker_excludes_row_even_if_pnl_net_is_defensively_populated() -> None:
    """RED before fix: today's filter ONLY checks pnl_net is None. If a row
    carries the explicit EOD synthetic marker but (hypothetically, e.g. a
    future defensive default) also carries a non-None pnl_net, the marker
    must still win — the synthetic close must NEVER be scored as a real
    trade, since it never went through a real Nautilus PositionClosed fill.
    """
    eod_row_with_stray_pnl = {
        "realized_pnl": 0.0,
        "pnl_net": 0.0,
        "entry_fee": 0.4,
        "exit_fee": 0.0,
        "convergence_score": 2,
        "market_mode": "RANGE",
        "exit_reason": "END_OF_DATA",
        "exit_source": "native_end_of_data_synthetic",
        "duration_seconds": 300,
        "status": "CLOSED",
    }
    trades = [_winner_row(), eod_row_with_stray_pnl]

    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=trades,
        initial_capital=1_000.0,
        equity_curve=[{"timestamp": 1, "equity": 1_020.0, "peak": 1_020.0, "drawdown_pct": 0.0}],
    )

    assert metrics["total_trades"] == 1, (
        f"EOD synthetic marker must exclude the row from scoring regardless "
        f"of pnl_net, got total_trades={metrics['total_trades']}"
    )
    assert metrics["win_rate"] == 100.0


def test_non_eod_row_with_none_pnl_is_still_excluded_defensively() -> None:
    """Locks the intended fallback behavior: a NON-EOD row that (hypothetically,
    e.g. an unexpected future exit path) writes pnl_net=None must still be
    excluded from win/loss/count scoring — the system must never count an
    unrealized/unknown-PnL trade as a $0 loser. This is the defensive
    fallback leg of the OR condition (marker is the primary signal, None-PnL
    is the safety net for anything the marker doesn't yet cover).
    """
    unexplained_none_pnl_row = {
        "realized_pnl": None,
        "pnl_net": None,
        "entry_fee": 0.2,
        "exit_fee": 0.2,
        "convergence_score": 2,
        "market_mode": "RANGE",
        "exit_reason": "SOME_FUTURE_REASON",
        # No exit_source marker at all — not the EOD path.
        "duration_seconds": 60,
        "status": "CLOSED",
    }
    trades = [_winner_row(), unexplained_none_pnl_row]

    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=trades,
        initial_capital=1_000.0,
        equity_curve=[{"timestamp": 1, "equity": 1_020.0, "peak": 1_020.0, "drawdown_pct": 0.0}],
    )

    assert metrics["total_trades"] == 1
    assert metrics["win_rate"] == 100.0


def test_total_fees_still_sums_all_rows_including_eod_marker() -> None:
    """Unchanged JD-R2 behavior: total_fees sums over ALL ledger rows, even
    ones excluded from win/loss scoring by the marker."""
    eod_row = {
        "realized_pnl": None,
        "pnl_net": None,
        "entry_fee": 0.4,
        "exit_fee": 0.0,
        "convergence_score": 2,
        "market_mode": "RANGE",
        "exit_reason": "END_OF_DATA",
        "exit_source": "native_end_of_data_synthetic",
        "duration_seconds": 300,
        "status": "CLOSED",
    }
    trades = [_winner_row(), eod_row]

    metrics = BacktestMetrics.calculate_from_event_ledger(
        trades=trades,
        initial_capital=1_000.0,
        equity_curve=[{"timestamp": 1, "equity": 1_020.0, "peak": 1_020.0, "drawdown_pct": 0.0}],
    )
    assert metrics["total_fees"] == 1.3  # winner (0.4+0.5) + EOD (0.4+0.0)
