"""Synthetic native-engine probe of a sliced stop's exported price."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend_nautilus.backtest.metrics import BacktestMetrics
from backend_nautilus.campaign.monte_carlo import _adapt
from backend_nautilus.tests import test_native_fill_golden_partial_split as golden
from backend_nautilus.tests.test_native_partial_fill import _build_strategy, _fill_event


@pytest.mark.parametrize("after_partial", [False, True])
def test_terminal_exit_export_matches_actual_sliced_fill_vwap(after_partial):
    make_data = golden._mk_data
    prices_sizes = [(50000.0, 1.0)] * 3
    if after_partial:
        prices_sizes += [(51000.0, 1.0)] * 3
    prices_sizes += [(49000.0, 0.002), (48900.0, 0.003), (48800.0, 0.003), (48700.0, 0.003)]
    with patch.object(golden, '_mk_data', side_effect=lambda _: make_data(prices_sizes)):
        strategy, engine = golden._run()
    engine.dispose()
    rows = strategy.native_trades_for_metrics()
    terminal = next(row for row in rows if row['exit_reason'] == 'stop_loss')
    ledger_terminal = next(row for row in strategy.native_trade_history if row['exit_reason'] == 'stop_loss')
    fills = [event for event in strategy.native_order_events
             if event.get('client_order_id') == ledger_terminal['exit_client_order_id']]
    assert len(fills) >= 2, fills
    assert len({fill['price'] for fill in fills}) >= 2, fills
    expected = sum(fill['price'] * fill['quantity'] for fill in fills) / sum(fill['quantity'] for fill in fills)
    assert terminal['exit_price'] == pytest.approx(expected, rel=0, abs=1e-9)


def test_same_timestamp_fills_preserve_prices_and_restore_downstream_fee_classification():
    strategy = _build_strategy()
    strategy._native_submitted_client_ids.update({'CID-ENTRY', 'CID-EXIT'})
    entry_price = 64477.29166666667
    entry = _fill_event(quantity=0.012, commission=entry_price * 0.012 * 0.00055)
    entry.last_px = entry_price
    entry.ts_event = 1786058527000000000
    strategy.on_order_filled(entry)
    strategy._pending_native_exit_reason = 'stop_loss'
    for quantity, price, fee in [(0.008, 64219.3, 0.28256492), (0.004, 64219.2, 0.14128224)]:
        event = _fill_event(quantity=quantity, commission=fee, order_side='SELL', client_order_id='CID-EXIT')
        event.last_px = price
        event.ts_event = 1786058528187000000
        strategy.on_order_filled(event)
    gross = -3.0963
    strategy.on_position_closed(SimpleNamespace(
        ts_event=1786058528187000000, position_id='POS-1', last_px=64219.2,
        avg_px_close=64219.26666666667,
        realized_pnl=gross - entry.commission - 0.28256492 - 0.14128224,
    ))
    row = strategy.native_trades_for_metrics()[0]
    expected = (0.008 * 64219.3 + 0.004 * 64219.2) / 0.012
    assert row['exit_price'] == pytest.approx(expected, rel=0, abs=1e-9)
    assert row['pnl_gross'] == pytest.approx(gross, rel=0, abs=1e-9)
    assert row['exit_fee'] == pytest.approx(0.28256492 + 0.14128224, rel=0, abs=1e-12)
    cost = BacktestMetrics.execution_haircut_per_trade([row], 0.01)[0]
    assert cost['cost_usdt'] == pytest.approx((entry_price + expected) * 0.012 * 0.0001, rel=0, abs=1e-12)
    # The campaign adapter consumes milliseconds after normal output normalization.
    row['entry_time'] //= 1_000_000
    row['exit_time'] //= 1_000_000
    metrics = {'maker_fees_pct': 0.02, 'fees_pct': 0.055, 'slippage_pct': 0.01,
               'total_trades': 1, 'date_from': '2026-08-06', 'date_to': '2026-08-06'}
    _, baseline_error = _adapt([{**row, 'exit_price': 64219.2}], metrics, {})
    assert baseline_error == 'ambiguous liquidity side'
    adapted, error = _adapt([row], metrics, {})
    assert error == 0.0
    assert adapted[0]['legs'][1]['liquidity'] == 'taker'
