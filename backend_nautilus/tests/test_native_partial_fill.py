"""Unit tests for Nautilus-native partial fill ledger behavior."""

from __future__ import annotations

from types import SimpleNamespace

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig


def _build_strategy() -> YAMLSignalStrategy:
    cfg = BacktestConfig(strategy_file="", initial_capital=1_000.0, leverage=5)
    return YAMLSignalStrategy(
        YAMLSignalStrategyConfig(
            strategies_dir="backend/signals/strategies",
            registry=RegistryAdapter(),
            backtest_config=cfg,
            execution_mode="nautilus_trade_fill",
        )
    )


def _fill_event(
    *,
    quantity: float,
    commission: float,
    position_id: str = "POS-1",
    order_side: str = "BUY",
    client_order_id: str = "CID-ENTRY",
) -> SimpleNamespace:
    return SimpleNamespace(
        ts_event=1_773_148_200_000_000_000,
        client_order_id=client_order_id,
        order_id="OID-1",
        position_id=position_id,
        order_side=order_side,
        last_px=83_500.0,
        last_qty=quantity,
        commission=commission,
    )


def test_strategy_owns_native_event_ledger_and_preserves_trade_history_alias() -> None:
    strategy = _build_strategy()

    assert strategy.native_trade_history is strategy._native_ledger.native_trade_history
    assert strategy.native_order_events is strategy._native_ledger.order_events
    assert strategy.native_position_events is strategy._native_ledger.position_events


def test_entry_partial_fills_aggregate_into_one_native_trade_row() -> None:
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.add("CID-ENTRY")

    strategy.on_order_filled(_fill_event(quantity=0.10, commission=0.02))
    strategy.on_order_filled(_fill_event(quantity=0.15, commission=0.03))

    assert len(strategy.native_trade_history) == 1
    trade = strategy.native_trade_history[0]
    assert trade["entry_quantity"] == 0.25
    assert trade["entry_fee"] == 0.05
    assert trade["status"] == "OPEN"
    assert strategy._native_ledger.sanity_counters["commission_events"] == 2


def test_position_closed_records_realized_pnl_and_equity_snapshot() -> None:
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.add("CID-ENTRY")
    strategy.on_order_filled(_fill_event(quantity=0.10, commission=0.02))

    strategy.on_position_closed(
        SimpleNamespace(
            ts_event=1_773_148_500_000_000_000,
            position_id="POS-1",
            avg_px_close=83_750.0,
            realized_pnl=12.5,
        )
    )

    trade = strategy.native_trade_history[0]
    assert trade["status"] == "CLOSED"
    assert trade["realized_pnl"] == 12.5
    assert strategy._native_ledger.equity_snapshots == [
        {
            "timestamp": 1_773_148_500_000_000_000,
            "equity": 1_012.5,
            "peak": 1_012.5,
            "drawdown_pct": 0.0,
        }
    ]


def test_position_changed_updates_remaining_quantity_on_open_trade() -> None:
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.add("CID-ENTRY")
    strategy.on_order_filled(_fill_event(quantity=0.25, commission=0.05))

    strategy.on_position_changed(
        SimpleNamespace(
            ts_event=1_773_148_300_000_000_000,
            position_id="POS-1",
            signed_qty=0.12,
        )
    )

    assert strategy.native_trade_history[0]["position_id"] == "POS-1"
    assert strategy.native_trade_history[0]["remaining_quantity"] == 0.12
    assert strategy.native_position_events[0]["event_type"] == "position_changed"


def test_exit_partial_fills_aggregate_fee_and_quantity_before_position_close() -> None:
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update({"CID-ENTRY", "CID-EXIT-1", "CID-EXIT-2"})
    strategy.on_order_filled(_fill_event(quantity=0.25, commission=0.05))
    strategy._pending_native_exit = {"intended_price": 83_700.0, "exit_price": 83_700.0}

    strategy.on_order_filled(
        _fill_event(
            quantity=0.10,
            commission=0.02,
            order_side="SELL",
            client_order_id="CID-EXIT-1",
        )
    )
    strategy.on_order_filled(
        _fill_event(
            quantity=0.15,
            commission=0.03,
            order_side="SELL",
            client_order_id="CID-EXIT-2",
        )
    )
    strategy.on_position_closed(
        SimpleNamespace(
            ts_event=1_773_148_500_000_000_000,
            position_id="POS-1",
            avg_px_close=83_750.0,
            realized_pnl=12.5,
        )
    )

    trade = strategy.native_trade_history[0]
    assert trade["exit_fill_quantity"] == 0.25
    assert trade["exit_fee"] == 0.05
    assert trade["exit_fill_price"] == 83_500.0
    assert trade["exit_price"] == 83_750.0


def test_position_closed_exit_time_never_precedes_entry_time() -> None:
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.add("CID-ENTRY")
    strategy.on_order_filled(_fill_event(quantity=0.10, commission=0.02))

    strategy.on_position_closed(
        SimpleNamespace(
            ts_event=1,
            position_id="POS-1",
            avg_px_close=83_750.0,
            realized_pnl=-1.0,
        )
    )

    trade = strategy.native_trades_for_metrics()[0]
    assert trade["duration_seconds"] == 0.0
    assert trade["exit_time"] == trade["entry_time"]
