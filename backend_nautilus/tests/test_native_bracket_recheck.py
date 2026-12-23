"""Behavioral probes from the independent verifier (live native brackets T6/T9/S3).

Drive the real `on_bar`, `_cancel_bracket_orders`, `_recompute_bracket_trailing`
and `on_order_filled` on minimal stubs; no network, no node.
"""
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from backend_nautilus.signals.yaml_signal_strategy import SignalType, YAMLSignalStrategy as S
from scripts import run_live_nautilus as runner


@pytest.mark.parametrize('alias', ['--real', '--mainnet-exec'])
def test_mainnet_compat_refuses_brackets(monkeypatch, capsys, alias):
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'x', alias,
                        '--execution-mode', 'compat_fixed_slippage', '--native-brackets'])
    monkeypatch.setattr(runner, '_load_dotenv', Mock())
    trap = Mock(side_effect=AssertionError('unexpected strategy lookup'))
    monkeypatch.setattr(runner, '_find_strategy_file', trap)
    with pytest.raises(SystemExit) as exc:
        runner.main()
    error = capsys.readouterr().err
    trap.assert_not_called()
    assert exc.value.code == 2
    assert error.startswith('ERROR: --native-brackets is only allowed for paper or --testnet-exec.')


def strategy(*, live=True):
    s = NS(_config=NS(live_mode=live, registry={'ohlcv_close': 103.}), _sim=None,
           _native_bracket_exits=True, _bar_type_5m='5m', _instrument_id='BTCUSDT-PERP.BINANCE',
           _current_position=None, _pending_native_entry=None, _pending_native_exit=None,
           _pending_native_exit_reason=None,
           _native_open_trade=None, _native_float=lambda v: float(v or 0), _bracket_sl_id='SL',
           _bracket_sl_trailing_raised=False, _bracket_sl_venue_stale=False)
    for name in ('_live_native_brackets_active', '_cancel_bracket_orders',
                 '_cancel_routine_bracket_order', '_has_venue_protection',
                 '_evaluation_config', '_submit_native_market_entry',
                 'has_open_protective_orders',
                 '_live_sweep_orphan_protective_orders', '_native_entry_blocked_at_start',
                 '_pending_native_exit_blocks_conditions', '_modify_bracket_sl'):
        method = getattr(S, name, None)
        if method is not None:
            setattr(s, name, method.__get__(s))
    return s


def test_flat_bar_waits_for_orphan_cancel():
    s = strategy()
    order = NS(is_closed=False, is_reduce_only=True, client_order_id='SL')
    s.cache = NS(order=lambda _: order, orders_open=lambda **_: [] if order.is_closed else [order])
    s.cancel_order = Mock(side_effect=[TimeoutError('cancel queue'), None])
    s._cancel_bracket_orders()
    assert s._bracket_sl_id == 'SL'
    s._update_mtm_drawdown = s._accrue_funding = s._check_liquidation = Mock()
    s._native_entry_quantity = lambda *_: 1.0
    s._safe_native_quantity = float
    s._entry_min_notional = lambda: 10.0
    s._rollback_tentative_native_entry = lambda: setattr(s, '_pending_native_entry', None)
    s.order_factory = NS(market=Mock(side_effect=RuntimeError('probe intercepted entry construction')))
    sig = NS(type=SignalType.LONG, strategy_name='probe', convergence_score=1, market_mode=None,
             macro_entry_decision=None)
    s._evaluate = lambda t: S._submit_native_entry(s, sig, 103.0, t)
    bar = NS(ts_event=42_000_000, low=99., high=105., close=103., bar_type='5m')
    watcher = runner._FlattenFileWatcherThread(None, s, s._instrument_id, 'not-used')
    watcher._pending_confirmation = True
    watcher._pending_since = runner.time.time()
    watcher.last_result = 'pending'
    S.on_bar(s, bar)
    watcher._check_pending_confirmation()
    assert (s.cancel_order.call_count, watcher.last_result) == (2, 'pending')
    s.order_factory.market.assert_not_called()
    order.is_closed = True
    watcher._check_pending_confirmation()
    assert watcher.last_result == 'ok'
    S.on_bar(s, bar)
    s.order_factory.market.assert_called_once()


@pytest.mark.parametrize('lookup', ['success', 'missing', 'error'])
def test_live_keeps_id_until_terminal(lookup):
    s = strategy()
    order = NS(is_closed=False, client_order_id='SL')
    read = Mock(return_value=order)
    if lookup == 'missing':
        read.return_value = None
    if lookup == 'error':
        read.side_effect = TimeoutError('cache read')
    s.cache, s.cancel_order = NS(order=read), Mock()
    s._cancel_bracket_orders()
    assert s._bracket_sl_id == 'SL'
    read.side_effect, read.return_value, order.is_closed = None, order, True
    s._cancel_bracket_orders()
    assert s._bracket_sl_id is None


def test_backtest_cancel_exception_clears_id():
    s = strategy(live=False)
    s.cache = NS(order=lambda _: NS(is_closed=False, client_order_id='SL'))
    s.cancel_order = Mock(side_effect=TimeoutError('cancel queue'))
    s._cancel_bracket_orders()
    assert s._bracket_sl_id is None


def stop(s):
    s._current_position = NS(direction='LONG', current_sl=100., exit_config=NS(trailing_enabled=True))
    s._exit_manager = NS(update_trailing_level=lambda p, *_: setattr(p, 'current_sl', 101.))
    s.modify_order = Mock()
    s.cache = NS(order=lambda _: NS(is_closed=False, quantity=2., client_order_id='SL'),
                 instrument=lambda _: NS(make_price=float))
    s._safe_native_quantity = float


def test_live_trigger_and_quantity_are_never_modified():
    s = strategy()
    stop(s)
    S._recompute_bracket_trailing(s, 110., 98., 105., 1.)
    assert (s._bracket_sl_trailing_raised, s._bracket_sl_venue_stale) == (True, True)
    s._bracket_sl_venue_stale = False
    S._resize_bracket_sl_to_remaining(s, 1.)
    assert s._bracket_sl_venue_stale
    s.modify_order.assert_not_called()


@pytest.mark.parametrize('bar_close', [105., 100.5])
def test_original_venue_stop_fill_keeps_stop_loss_label(bar_close):
    s = strategy()
    stop(s)
    s.close_all_positions = Mock()  # close submitted, not yet filled
    s._submit_native_exit = S._submit_native_exit.__get__(s)
    s.cancel_order = Mock()  # cancel submitted, not yet acknowledged
    S._recompute_bracket_trailing(s, 110., 100.1, bar_close, 1.)
    assert s._bracket_sl_trailing_raised
    s._native_open_trade = {'entry_time': 0}
    s._native_submitted_client_ids = {'SL'}
    s._native_event_dict = lambda event, _: event
    s._native_ledger = NS(record_order_event=Mock())
    s._is_native_entry_partial_fill = lambda _: False
    s._position_event_matches_trade = lambda *_: True
    s._finalize_deferred_partial_leg_before_full_close = Mock()
    s._bracket_leg_order_is_closed = lambda _: False
    s._guard_bracket_overfill_flip = Mock()
    s._sum_native_values = lambda a, b: (a or 0) + (b or 0)
    S.on_order_filled(s, {'client_order_id': 'SL', 'ts_event': 2, 'price': 100., 'quantity': 1.})
    assert s._pending_native_exit_reason == 'stop_loss'
