from types import SimpleNamespace

from backend_nautilus.backtest.event_ledger import NativeEventLedger
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy


def _bare_strategy() -> YAMLSignalStrategy:
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._native_ledger = NativeEventLedger()
    strat.native_order_events = strat._native_ledger.order_events
    strat.native_position_events = strat._native_ledger.position_events
    strat.native_trade_history = strat._native_ledger.native_trade_history
    strat.native_orphan_fills = []
    strat._native_submitted_client_ids = set()
    strat._native_open_trade = None
    strat._native_trade_counter = 0
    strat._pending_native_entry = None
    strat._pending_native_exit = None
    strat._pending_native_exit_reason = None
    strat._current_position = None
    return strat


def test_fills_reference_submitted_orders_without_orphans():
    strat = _bare_strategy()
    strat._native_submitted_client_ids.add("CID-1")

    strat.on_order_filled(
        SimpleNamespace(
            ts_event=1_000_000_000,
            client_order_id="CID-1",
            order_id="OID-1",
            position_id="P-1",
            order_side="BUY",
            last_px=50_000.0,
            last_qty=0.01,
        )
    )

    assert len(strat.native_order_events) == 1
    assert strat.native_orphan_fills == []


def test_orphan_fill_is_detected_when_client_id_was_not_submitted():
    strat = _bare_strategy()

    strat.on_order_filled(
        SimpleNamespace(
            ts_event=1_000_000_000,
            client_order_id="CID-ORPHAN",
            order_id="OID-2",
            position_id="P-2",
            order_side="BUY",
            last_px=50_000.0,
            last_qty=0.01,
        )
    )

    assert len(strat.native_orphan_fills) == 1
    assert strat.native_orphan_fills[0]["client_order_id"] == "CID-ORPHAN"


def test_no_overlapping_opposing_native_positions_before_close():
    strat = _bare_strategy()
    strat._native_submitted_client_ids.update({"CID-LONG", "CID-SHORT"})

    strat.on_order_filled(
        SimpleNamespace(
            ts_event=1_000_000_000,
            client_order_id="CID-LONG",
            order_id="OID-LONG",
            position_id="P-1",
            order_side="BUY",
            last_px=50_000.0,
            last_qty=0.01,
        )
    )

    # Second fill on opposite side before position_closed should be treated as
    # exit/update of the same open native trade, not a new simultaneous position.
    strat.on_order_filled(
        SimpleNamespace(
            ts_event=1_000_001_000,
            client_order_id="CID-SHORT",
            order_id="OID-SHORT",
            position_id="P-1",
            order_side="SELL",
            last_px=50_100.0,
            last_qty=0.01,
        )
    )

    assert len(strat.native_trade_history) == 1
    assert strat._native_open_trade is strat.native_trade_history[0]
    assert strat.native_trade_history[0]["entry_side"] == "BUY"
    assert strat.native_trade_history[0]["exit_side"] == "SELL"
