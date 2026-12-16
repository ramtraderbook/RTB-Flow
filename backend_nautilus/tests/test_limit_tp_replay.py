"""Post-only TP policies and liquidity accounting through SimulatedExchange."""
from __future__ import annotations

import pytest

from backend_nautilus.tests.test_limit_entry_replay import _bytes, _run


def _leg(*, maker=0, taker=0, maker_fee=0.0, taker_fee=0.0):
    return {
        'maker_fill_count': maker, 'taker_fill_count': taker,
        'maker_fees': pytest.approx(maker_fee, abs=1e-8),
        'taker_fees': pytest.approx(taker_fee, abs=1e-8),
    }


def test_limit_tp_rests_and_partial_entry_amend_preserves_post_only():
    r = _run([(0, 50_000., 1.), (1, 49_949., .004), (2, 49_948., .006),
              (3, 51_010., 1.), (4, 52_010., 1.)], tp_post_only=True, tp1_pct=50.)
    assert r.protection_accepted == [
        ('RTB-LEG:stop_loss', .004), ('RTB-LEG:take_profit_1', .002), ('RTB-LEG:take_profit_2', .002),
    ]
    assert r.orders['stop_loss'] == [('CANCELED', .005, 0., True, False, 'GTC')]
    for leg in ('take_profit_1', 'take_profit_2'):
        assert r.orders[leg] == [('FILLED', .005, .005, True, True, 'GTC')]
    entry_fee = 49_950. * .010 * .0002
    tp_fee = (51_000. + 52_000.) * .005 * .0002
    assert r.metrics['limit_execution'] == {
        **_leg(maker=4, maker_fee=entry_fee + tp_fee), 'tp_post_only_fallbacks': 0,
        'by_leg': {'entry': _leg(maker=2, maker_fee=entry_fee), 'tp': _leg(maker=2, maker_fee=tp_fee),
                   'sl': _leg(), 'other_exit': _leg()},
    }
    assert [row['exit_reason'] for row in r.rows] == ['take_profit_1', 'take_profit_2']
    assert sum(row['entry_fee'] for row in r.rows) == pytest.approx(entry_fee, abs=1e-8)
    assert sum(row['exit_fee'] for row in r.rows) == pytest.approx(tp_fee, abs=1e-8)


def test_limit_tp1_crosses_falls_back_to_taker_and_keeps_protective_siblings():
    r = _run([(0, 51_010., 1.), (1, 51_020., 1.), (2, 48_990., 1.), (3, 53_000., 1.)],
             market=True, tp_post_only=True, tp1_pct=50.)
    assert r.orders['take_profit_1'] == [
        ('REJECTED', .005, 0., True, True, 'GTC'), ('FILLED', .005, .005, True, False, 'GTC'),
    ]
    assert r.order_prices['take_profit_1'] == [51_000., 51_000.]
    assert r.orders['stop_loss'] == [('FILLED', .005, .005, True, False, 'GTC')]
    assert r.orders['take_profit_2'] == [('CANCELED', .005, 0., True, True, 'GTC')]
    assert [row['exit_reason'] for row in r.rows] == ['take_profit_1', 'stop_loss']
    entry_fee, tp_fee, sl_fee = (51_010. * .010 * .00055, 51_010. * .005 * .00055, 48_990. * .005 * .00055)
    assert r.metrics['limit_execution'] == {
        **_leg(taker=3, taker_fee=entry_fee + tp_fee + sl_fee), 'tp_post_only_fallbacks': 1,
        'by_leg': {'entry': _leg(taker=1, taker_fee=entry_fee), 'tp': _leg(taker=1, taker_fee=tp_fee),
                   'sl': _leg(taker=1, taker_fee=sl_fee), 'other_exit': _leg()},
    }
    assert 'limit_entry' not in r.metrics
    assert [row['exit_fee'] for row in r.rows] == pytest.approx([tp_fee, sl_fee], abs=1e-8)


def test_limit_tp2_crosses_with_zero_tp1_and_counts_only_actual_fills():
    r = _run([(0, 52_010., 1.), (1, 52_020., 1.)], market=True, tp_post_only=True, tp1_pct=0.)
    assert 'take_profit_1' not in r.orders
    assert r.orders['take_profit_2'] == [
        ('REJECTED', .01, 0., True, True, 'GTC'), ('FILLED', .01, .01, True, False, 'GTC'),
    ]
    assert r.order_prices['take_profit_2'] == [52_000., 52_000.]
    assert r.orders['stop_loss'] == [('CANCELED', .01, 0., True, False, 'GTC')]
    assert r.rows[0]['exit_reason'] == 'take_profit_2'
    assert r.metrics['limit_execution']['tp_post_only_fallbacks'] == 1
    assert r.metrics['limit_execution']['by_leg']['tp'] == _leg(taker=1, taker_fee=52_010. * .01 * .00055)


def test_limit_tp_both_legs_cross_and_each_falls_back_once():
    r = _run([(0, 52_010., 1.), (1, 52_020., 1.), (2, 48_990., 1.)],
             market=True, tp_post_only=True, tp1_pct=50.)
    for leg in ('take_profit_1', 'take_profit_2'):
        assert r.orders[leg] == [
            ('REJECTED', .005, 0., True, True, 'GTC'), ('FILLED', .005, .005, True, False, 'GTC'),
        ]
    assert r.orders['stop_loss'] == [('CANCELED', .005, 0., True, False, 'GTC')]
    assert [row['exit_reason'] for row in r.rows] == ['take_profit_1', 'take_profit_2']
    assert r.metrics['limit_execution']['tp_post_only_fallbacks'] == 2
    assert r.metrics['limit_execution']['by_leg']['tp'] == _leg(taker=2, taker_fee=52_010. * .01 * .00055)


def test_limit_tp_metrics_count_other_exit_and_repeat_byte_identically():
    tape = [(0, 50_000., 1.), (1, 49_949., .010), (4, 50_000., 1.), (5, 50_000., 1.)]
    r = _run(tape, tp_post_only=True)
    assert r.metrics['limit_execution']['by_leg']['other_exit'] == _leg(taker=1, taker_fee=50_000. * .01 * .00055)
    assert r.metrics['limit_execution']['by_leg']['tp'] == _leg()
    assert _bytes(r) == _bytes(_run(tape, tp_post_only=True))


def test_limit_tp_market_default_does_not_export_maker_breakdown():
    r = _run([(0, 50_000., 1.), (1, 51_010., 1.), (2, 51_020., 1.)], market=True)
    assert r.orders['take_profit_1'] == [('FILLED', .01, .01, True, False, 'GTC')]
    assert 'limit_execution' not in r.metrics
