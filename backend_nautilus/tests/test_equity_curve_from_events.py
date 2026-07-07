"""Focused tests for native event-ledger equity curve snapshots."""

from __future__ import annotations

from types import SimpleNamespace

from backend_nautilus.tests.test_native_partial_fill import _build_strategy, _fill_event


def test_native_equity_curve_from_position_closed_has_no_none_values() -> None:
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.add("CID-ENTRY")
    strategy.on_order_filled(_fill_event(quantity=0.10, commission=0.02))

    strategy.on_position_closed(
        SimpleNamespace(
            ts_event=1_773_148_500_000_000_000,
            position_id="POS-1",
            avg_px_close=83_750.0,
            realized_pnl=-5.0,
        )
    )

    assert len(strategy._native_ledger.equity_snapshots) == 1
    snapshot = strategy._native_ledger.equity_snapshots[0]
    assert snapshot["timestamp"] is not None
    assert snapshot["equity"] == 995.0
    assert snapshot["peak"] == 1_000.0
    # Drawdown is stored NEGATIVE by convention (see metrics.py consuming it as
    # < 0, and TradeSimulator._update_equity storing negative drawdowns).
    assert snapshot["drawdown_pct"] == -0.5
    assert all(value is not None for value in snapshot.values())


def test_native_equity_curve_parses_money_like_realized_pnl_strings() -> None:
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.add("CID-ENTRY")
    strategy.on_order_filled(_fill_event(quantity=0.10, commission=0.02))

    strategy.on_position_closed(
        SimpleNamespace(
            ts_event=1_773_148_500_000_000_000,
            position_id="POS-1",
            avg_px_close=83_750.0,
            realized_pnl="-1.80628272 USDT",
        )
    )

    assert strategy._native_ledger.equity_snapshots[0]["equity"] == 998.19371728
