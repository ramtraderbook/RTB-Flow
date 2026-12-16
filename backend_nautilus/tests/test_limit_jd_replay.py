"""Frozen maker-execution replay regressions against installed Nautilus."""

import pytest

from backend_nautilus.tests.test_limit_entry_replay import _run


def _fully_scored(result, quantity):
    assert result.orders['entry'][0][2] == quantity
    assert all(row['status'] == 'CLOSED' for row in result.rows), result.rows
    assert sum(order[2] for leg, orders in result.orders.items() if leg != 'entry'
               for order in orders) == pytest.approx(quantity)


def test_stop_crossing_with_late_entry_slice_is_fully_scored():
    r = _run([(0, 50000, 1.), (1, 49949, .003), (2, 48990, .003), (3, 48980, 1.),
              (4, 48970, 1.), (7, 50000, 1.)])
    _fully_scored(r, .006)
    assert [row['exit_reason'] for row in r.rows] == ['stop_loss', 'stop_loss']
    assert all(row['pnl_net'] < 0 for row in r.rows)
    assert r.orders['other'][0][:3] == ('FILLED', .003, .003)


def test_crossing_tp_fallback_submits_latest_confirmed_size():
    r = _run([(0, 50000, 1.), (2, 50000, 1.), (3, 49949, .003), (4, 49948, .007),
              (5, 51010, 1.), (6, 51010, 1.), (7, 51010, 1.), (8, 48980, 1.),
              (10, 48980, 1.), (12, 48980, 1.)], insert_ms=2000., tp_post_only=True, tp1_pct=50.)
    _fully_scored(r, .010)
    assert [order[:3] for order in r.orders['take_profit_1']] == [
        ('REJECTED', .002, 0.), ('FILLED', .005, .005),
    ]
    assert sum(order[2] for order in r.orders['stop_loss']) == .005
    assert all('not found' not in str(update) for update in r.protection_updates)


def test_late_entry_slice_during_condition_exit_stays_in_original_lifecycle():
    r = _run([(0, 50000, 1.), (1, 50000, 1.), (2, 49949, .003), (3, 51010, .003),
              (4, 49948, .007), (5, 48990, 1.), (7, 50000, 1.), (10, 52000, 1.)],
             insert_ms=1000., cancel_ms=3000., legacy_exit=3, brackets=False)
    _fully_scored(r, .010)
    assert [order[:3] for order in r.orders['other']] == [('FILLED', .003, .003), ('FILLED', .007, .007)]
    assert [row['exit_reason'] for row in r.rows] == ['take_profit_1', 'take_profit_1']
    assert r.rows[0]['entry_time'] == r.rows[1]['entry_time']
    assert r.rows[0]['is_partial']


def test_late_entry_after_tp_does_not_stack_stops_on_canceling_sibling():
    r = _run([(0, 50000, 1.), (1, 49949, .003), (2, 51010, .003), (3, 49949, .007),
              (4, 48980, 1.), (5, 51010, 1.), (9, 50000, 1.)], cancel_ms=3000.)
    _fully_scored(r, .010)
    assert [order[:3] for order in r.orders['stop_loss']] == [('CANCELED', .003, 0.)]
    assert r.orders['other'][0][:3] == ('FILLED', .007, .007)
    assert [row['exit_reason'] for row in r.rows] == ['take_profit_1', 'late_limit_entry_fill']


def test_short_market_stop_fallback_fills_against_consumed_quote():
    r = _run([(0, 50000, 1), (1, 50051, .004), (2, 51010, .002), (3, 51010, 1),
              (4, 51010, 1), (6, 51010, 1)], short=True)
    _fully_scored(r, .006)
    assert r.orders['other'][0][:3] == ('FILLED', .002, .002)
    assert r.rows[0]['exit_reason'] == 'stop_loss'
    assert all(row['pnl_net'] < 0 for row in r.rows)
