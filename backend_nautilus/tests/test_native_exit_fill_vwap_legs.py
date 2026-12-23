"""Synthetic callback-level coverage for native exit leg prices."""
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

import pytest
from nautilus_trader.model.identifiers import ClientOrderId

from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
from backend_nautilus.tests._native_stub import open_order
from backend_nautilus.tests.test_native_partial_fill import _build_strategy, _fill_event
from backend_nautilus.tests.test_native_ledger_condition_exit import _inline_condition_close


def fill(strategy, cid, qty, price, fee):
    event = _fill_event(quantity=qty, commission=fee, order_side='SELL', client_order_id=cid)
    event.last_px = price
    strategy.on_order_filled(event)


def test_deferred_partial_and_sibling_stop_have_independent_fill_prices():
    s = _build_strategy()
    s._native_submitted_client_ids.update({'CID-ENTRY', 'TP', 'SL'})
    s.on_order_filled(_fill_event(quantity=0.05, commission=0.01))
    s._native_bracket_exits = True
    s._sim = None
    s._bracket_tp1_id, s._bracket_sl_id = 'TP', 'SL'
    s._current_position = SimpleNamespace(direction='LONG', remaining_pct=100.0, tp1_hit=False,
        current_sl=49000.0, tp1_price=51000.0, tp2_price=52000.0,
        exit_config=SimpleNamespace(tp1_close_pct=50.0))
    s.cancel_order = lambda *a, **k: None
    def order(cid):
        assert isinstance(cid, ClientOrderId)
        return open_order(cid, is_closed=cid.value != 'TP')
    with patch.object(YAMLSignalStrategy, 'cache', new_callable=PropertyMock) as cache:
        cache.return_value = SimpleNamespace(order=order)
        for qty, price, pnl in [(0.004, 51000.0, 3.0), (0.006, 51200.0, 5.0)]:
            fill(s, 'TP', qty, price, 0.001)
            s.on_position_changed(SimpleNamespace(ts_event=1773148300000000000, position_id='POS-1',
                signed_qty=0.04, avg_px_close=51000.0, realized_pnl=pnl))
        fill(s, 'SL', 0.01, 49000.0, 0.001)
        fill(s, 'SL', 0.03, 48800.0, 0.003)
        s.on_position_closed(SimpleNamespace(ts_event=1773148500000000000, position_id='POS-1',
            avg_px_close=49000.0, realized_pnl=-20.0))
    ledger = s.native_trade_history
    rows = s.native_trades_for_metrics()
    assert [r['exit_reason'] for r in rows] == ['take_profit_1', 'stop_loss']
    assert [r['exit_price'] for r in rows] == pytest.approx([51120.0, 48850.0])
    assert [r['exit_fee'] for r in rows] == pytest.approx([0.002, 0.004])
    for raw, row in zip(ledger, rows):
        assert row['pnl_gross'] == pytest.approx(raw['realized_pnl'] + raw['entry_fee'] + raw['exit_fee'])
    assert sum(r['pnl_net'] for r in rows) == pytest.approx(-20.0)


def test_multiple_exit_orders_do_not_average_incomplete_order_as_full_leg():
    s = _build_strategy()
    s._native_submitted_client_ids.update({'CID-ENTRY', 'A', 'B'})
    s.on_order_filled(_fill_event(quantity=0.1, commission=0.01))
    s._pending_native_exit_reason = 'stop_loss'
    fill(s, 'A', 0.04, 100.0, 0.002)
    fill(s, 'B', 0.02, 200.0, 0.001)
    fill(s, 'B', 0.04, 300.0, 0.002)
    s.on_position_closed(SimpleNamespace(ts_event=1773148500000000000, position_id='POS-1',
        avg_px_close=999.0, realized_pnl=-12.0))
    raw = s.native_trade_history[0]
    row = s.native_trades_for_metrics()[0]
    assert row['exit_price'] == 999.0
    assert row['exit_fee'] == pytest.approx(0.005)
    assert row['pnl_gross'] == pytest.approx(raw['realized_pnl'] + raw['entry_fee'] + raw['exit_fee'])


def test_nonfinite_opposing_quantities_do_not_crash_export():
    s = _build_strategy()
    s._native_submitted_client_ids.update({'CID-ENTRY', 'EXIT'})
    s.on_order_filled(_fill_event(quantity=0.1, commission=0.01))
    s._pending_native_exit_reason = 'stop_loss'
    fill(s, 'EXIT', 0.04, 100.0, 0.001)
    fill(s, 'EXIT', 0.06, 200.0, 0.002)
    s.on_position_closed(SimpleNamespace(ts_event=1773148500000000000, position_id='POS-1',
        avg_px_close=150.0, realized_pnl=-12.0))
    # Model incomplete/corrupt recorded event data after real callbacks.
    events = [e for e in s.native_order_events if e.get('client_order_id') == 'EXIT']
    events[0]['quantity'], events[1]['quantity'] = float('inf'), float('-inf')
    row = s.native_trades_for_metrics()[0]
    assert row['exit_price'] == 150.0
    assert row['exit_fee'] == pytest.approx(0.003)


@pytest.mark.parametrize('quantities,prices', [
    ([1e308, 1e308], [1.0, 2.0]),  # finite quantities, overflowing sum
    ([0.04, 0.06], [1e308, 1e308]),  # identical prices retain fallback
    ([1.0, 1.0], [1e308, 1.7e308]),  # overflowing notional sum
    ([0.04, 0.06], [float('inf'), 200.0]),
    ([0.04, 0.06], [-1.0, 200.0]),
    ([0.04, 0.06], [1e-323, 2e-323]),  # underflowed notional
])
def test_invalid_or_overflowing_fills_keep_fallback(quantities, prices):
    s = _build_strategy()
    s._native_submitted_client_ids.update({'CID-ENTRY', 'EXIT'})
    s.on_order_filled(_fill_event(quantity=0.1, commission=0.01))
    s._pending_native_exit_reason = 'stop_loss'
    fill(s, 'EXIT', 0.04, 100.0, 0.001)
    fill(s, 'EXIT', 0.06, 200.0, 0.002)
    s.on_position_closed(SimpleNamespace(ts_event=1773148500000000000, position_id='POS-1',
        avg_px_close=150.0, realized_pnl=-12.0))
    events = [e for e in s.native_order_events if e.get('client_order_id') == 'EXIT']
    if quantities == [1.0, 1.0]:
        s.native_trade_history[0]['entry_quantity'] = 2.0
    for event, qty, price in zip(events, quantities, prices):
        event['quantity'], event['price'] = qty, price
    row = s.native_trades_for_metrics()[0]
    assert row['exit_price'] == 150.0
    assert row['exit_fee'] == pytest.approx(0.003)
    assert row['pnl_net'] == -12.0


def test_identical_fill_prices_preserve_existing_price_without_rounding_drift():
    s = _build_strategy()
    s._native_submitted_client_ids.update({'CID-ENTRY', 'EXIT'})
    s.on_order_filled(_fill_event(quantity=0.1, commission=0.01))
    s._pending_native_exit_reason = 'stop_loss'
    for qty in (0.04, 0.06):
        fill(s, 'EXIT', qty, 100.123456789, 0.001)
    s.on_position_closed(SimpleNamespace(ts_event=1773148500000000000, position_id='POS-1',
        avg_px_close=100.123456789, realized_pnl=-12.0))
    assert s.native_trades_for_metrics()[0]['exit_price'] == 100.123456789


def test_stashed_condition_close_exports_its_own_sliced_fill_vwap():
    s = _build_strategy()
    s._native_submitted_client_ids.update({'CID-ENTRY', 'EXIT'})
    s.on_order_filled(_fill_event(quantity=0.1, commission=0.01))
    s.on_position_opened(SimpleNamespace(ts_event=1000, position_id='POS-1'))
    _inline_condition_close(s, 'max_hold_time', ts=5000)
    assert s._native_open_trade is None
    assert s._native_ledger_trade_pending_close is not None
    fill(s, 'EXIT', 0.04, 100.0, 0.001)
    fill(s, 'EXIT', 0.06, 200.0, 0.002)
    s.on_position_closed(SimpleNamespace(ts_event=5000, position_id='POS-1',
        avg_px_close=150.0, realized_pnl=-12.0))
    rows = s.native_trades_for_metrics()
    assert len(rows) == 1
    assert rows[0]['exit_reason'] == 'max_hold_time'
    assert rows[0]['exit_price'] == pytest.approx(160.0)
    assert rows[0]['exit_fee'] == pytest.approx(0.003)
    assert rows[0]['pnl_net'] == -12.0
