"""Legacy maker Replay via the production paired feed and native venue."""

from dataclasses import replace

import pytest

from backend_nautilus.tests.test_limit_entry_replay import Bar, Price, _Probe, _START, _bytes, _run
from backend_nautilus.tests.test_limit_jd_replay import _FollowupProbe


class _TwoSidedEntryBar(_Probe):
    def _create_signal(self, *args, **kwargs):
        signal = super()._create_signal(*args, **kwargs)
        return replace(signal, take_profit_2=48_000.) if signal.take_profit < 50_000. else signal

    def on_bar(self, b):
        px = Price.from_str
        super().on_bar(Bar(b.bar_type, px('50000.0'), px('51200.0'), px('48800.0'),
                           b.close, b.volume, b.ts_event + 1_000_000, b.ts_init))


@pytest.mark.parametrize('first_qty', [.004, .010])
def test_legacy_short_partial_tp_then_stop_preserves_fill_identity(first_qty):
    tape = [(0, 50000, 1), (1, 50051, first_qty), (2, 48800, .003), (3, 51200, .001),
            (4, 50000, 1), (5, 50000, 1), (6, 50000, 1)]
    r = _run(tape, legacy_exit=4, short=True, brackets=False, tp1_pct=50., cli_eof=True,
             probe_type=_TwoSidedEntryBar)
    assert [row['exit_reason'] for row in r.ledger] == ['take_profit_1', 'stop_loss']
    tp, = r.orders['exit:take_profit_1']
    stop, = r.orders['other']
    assert tp[0] == stop[0] == 'FILLED'
    assert [row['exit_fill_quantity'] for row in r.ledger] == [tp[2], stop[2]]
    assert sum(row['exit_fill_quantity'] for row in r.ledger) == pytest.approx(r.orders['entry'][0][2])
    assert r.net == 0.


@pytest.mark.parametrize('depth', [.001, .006])
def test_legacy_partial_tp_and_stop_with_delayed_thin_fills(depth):
    tape = [(0, 50000, 1), (1, 50000, 1), (2, 50051, .010), (3, 48800, .003),
            (4, 51200, .001), (5, 50000, depth), (6, 50001, depth), (7, 50002, depth),
            (8, 50003, 1), (10, 50004, 1)]
    r = _run(tape, legacy_exit=5, short=True, brackets=False, tp1_pct=50., cli_eof=True,
             probe_type=_TwoSidedEntryBar, insert_ms=500., cancel_ms=500.)
    assert [(x['exit_reason'], x['exit_fill_quantity']) for x in r.ledger] == [
        ('take_profit_1', .005), ('stop_loss', .005),
    ]
    assert len(r.orders['other']) == 1
    assert r.metrics['limit_execution']['taker_fill_count'] == 3
    assert r.net == 0.


def test_legacy_long_stop_precedes_partial_tp_when_both_levels_cross():
    # The legacy low→high→close checks reach the LONG stop before TP1.
    tape = [(0, 50000, 1), (1, 49949, .010), (2, 51200, 1), (3, 48800, 1),
            (4, 50000, 1), (5, 50000, 1), (6, 50000, 1)]
    r = _run(tape, legacy_exit=4, brackets=False, tp1_pct=50., cli_eof=True,
             probe_type=_TwoSidedEntryBar)
    row, = r.ledger
    other, = r.orders['other']
    assert row['exit_reason'] == 'stop_loss'
    assert row['exit_fill_quantity'] == r.orders['entry'][0][2] == other[2] == .010
    assert other[0] == 'FILLED'
    assert 'exit:take_profit_1' not in r.orders
    assert r.net == 0.


def test_legacy_post_only_tp_fallback_and_bar_stop_on_confirmed_remainder():
    r = _run([(0, 51_010., 1.), (1, 51_020., 1.), (2, 48_990., 1.),
              (3, 48_980., 1.), (4, 48_970., 1.)], market=True, tp_post_only=True,
             tp1_pct=50., brackets=False, legacy_exit=3, cli_eof=True)
    assert r.orders['take_profit_1'] == [
        ('REJECTED', .005, 0., True, True, 'GTC'), ('FILLED', .005, .005, True, False, 'GTC'),
    ]
    assert r.order_prices['take_profit_1'] == [51_000., 51_000.]
    assert r.orders['take_profit_2'] == [('CANCELED', .005, 0., True, True, 'GTC')]
    assert 'stop_loss' not in r.orders
    assert [row['exit_reason'] for row in r.rows] == ['take_profit_1', 'stop_loss']
    assert r.metrics['limit_execution']['tp_post_only_fallbacks'] == 1
    assert r.metrics['limit_execution']['by_leg']['tp']['taker_fill_count'] == 1
    assert r.rows[1]['exit_fill_time_ms'] >= _START // 1_000_000 + 3000
    assert r.net == 0.


@pytest.mark.parametrize('rule,fill_second', [('cross', 4), ('touch', 2)])
def test_legacy_post_only_tp_is_not_also_executed_by_the_bar(rule, fill_second):
    tape = [(0, 50000., 1.), (1, 49949., .010), (2, 51000., 1.),
            (3, 50000., 1.), (4, 51010., 1.)]
    r = _run(tape, brackets=False, tp_post_only=True, legacy_exit=2,
             limit_fill_rule=rule, cli_eof=True)
    row, = r.rows
    assert row['exit_reason'] == 'take_profit_1'
    assert row['exit_fill_time_ms'] == _START // 1_000_000 + fill_second * 1000
    assert r.orders['take_profit_1'] == [('FILLED', .010, .010, True, True, 'GTC')]
    assert r.metrics['limit_execution']['by_leg']['tp']['maker_fill_count'] == 1
    assert set(r.orders) == {'entry', 'take_profit_1'}
    assert r.net == 0.


def test_legacy_maker_drain_blocks_new_entry_until_tp_cancel_is_terminal():
    tape = [(0, 50000., 1.), (1, 49949., .010), (2, 48990., 1.), (3, 50000., 1.),
            (4, 50000., 1.), (7, 50000., 1.), (8, 50000., 1.), (10, 50000., 1.)]
    r = _run(tape, brackets=False, tp_post_only=True, legacy_exit=2, evaluations=(0, 4, 7),
             cancel_ms=4000., cli_eof=True, probe_type=_FollowupProbe)
    assert r.followups[4] == ([(['RTB-LEG:take_profit_1'], 'PENDING_CANCEL')], 0, None)
    assert r.followups[7][0] == []
    assert r.followups[7][1:] == (1, _START // 1_000_000 + 7000)
    assert [row['strategy_name'] for row in r.rows] == ['s', 'fresh']
    assert [row['exit_reason'] for row in r.rows] == ['stop_loss', 'END_OF_DATA']
    assert r.orders['take_profit_1'] == [('CANCELED', .010, 0., True, True, 'GTC')]
    assert r.net == 0.


@pytest.mark.parametrize('thin_tp', [False, True])
def test_legacy_maker_eof_and_deterministic_protection(thin_tp):
    tape = [(0, 50_000., 1.), (1, 49_949., .004), (2, 49_948., .006),
            (3, 51_010., .001 if thin_tp else .010), (4, 50_000., 1.)]
    kwargs = dict(brackets=False, tp_post_only=True, cli_eof=True)
    r = _run(tape, **kwargs)
    assert r.protection_accepted == [('RTB-LEG:take_profit_1', .004)]
    assert r.protection_updates[0][1:] == ('RTB-LEG:take_profit_1', .010)
    assert r.orders['take_profit_1'][0][2] == (.001 if thin_tp else .010)
    assert r.net == 0.
    if thin_tp:
        eof, = [role for role in r.orders if role.startswith('RTB-MAKER-EOF:')]
        assert r.signed_fills[eof] == [-.009]
        row, = r.rows
        assert (row['exit_reason'], row['exit_source'], row['pnl_net']) == (
            'END_OF_DATA', 'native_end_of_data_synthetic', None,
        )
        assert r.metrics['total_pnl'] == 0.
    else:
        row, = r.rows
        assert (row['status'], row['exit_reason']) == ('CLOSED', 'take_profit_1')
    assert _bytes(r) == _bytes(_run(tape, **kwargs))
