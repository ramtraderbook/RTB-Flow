"""Unit tests for Nautilus native event ledger primitives."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend_nautilus.backtest.event_ledger import NativeEventLedger
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy


def test_native_event_ledger_stores_trade_commission_and_equity_snapshots() -> None:
    ledger = NativeEventLedger()

    trade = {"id": 1, "realized_pnl": 12.5, "status": "CLOSED"}
    commission = {"event_type": "order_filled", "commission": 0.042}
    equity = {"timestamp": 1_773_148_200_000, "equity": 1_012.5}

    ledger.record_trade(trade)
    ledger.record_commission(commission)
    ledger.record_equity(equity)

    assert ledger.native_trade_history == [trade]
    assert ledger.commission_events == [commission]
    assert ledger.equity_snapshots == [equity]
    assert ledger.all_equity == [equity]
    assert ledger.sanity_counters["trades"] == 1
    assert ledger.sanity_counters["commission_events"] == 1
    assert ledger.sanity_counters["equity_snapshots"] == 1


def test_native_event_dict_extracts_order_fill_fields_from_event_like_object() -> None:
    strategy = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    event = SimpleNamespace(
        ts_event=1_773_148_200_000_000_000,
        client_order_id="CID-1",
        venue_order_id="OID-1",
        position_id="POS-1",
        side=SimpleNamespace(value="BUY"),
        last_px=83_512.25,
        last_qty=0.125,
        commission=0.031,
        instrument_id=SimpleNamespace(value="BTCUSDT-PERP.BINANCE"),
    )

    event_dict = strategy._native_event_dict(event, "order_filled")

    assert event_dict["event_type"] == "order_filled"
    assert event_dict["position_id"] == "POS-1"
    assert event_dict["order_side"] == "BUY"
    assert event_dict["last_px"] == 83_512.25
    assert event_dict["price"] == 83_512.25
    assert event_dict["quantity"] == 0.125
    assert event_dict["commission"] == 0.031
    assert event_dict["realized_pnl"] is None


@pytest.mark.parametrize(
    ("event", "expected_price", "expected_realized_pnl"),
    [
        (SimpleNamespace(avg_px_close=83_600.0, realized_pnl=7.25), 83_600.0, 7.25),
        (SimpleNamespace(price=83_590.5, pnl=SimpleNamespace(value=-1.5)), 83_590.5, -1.5),
    ],
)
def test_native_event_dict_extracts_position_close_price_and_pnl(
    event: SimpleNamespace,
    expected_price: float,
    expected_realized_pnl: float,
) -> None:
    strategy = YAMLSignalStrategy.__new__(YAMLSignalStrategy)

    event_dict = strategy._native_event_dict(event, "position_closed")

    assert event_dict["price"] == expected_price
    assert event_dict["realized_pnl"] == expected_realized_pnl
