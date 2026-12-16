"""Frozen maker-execution replay regressions against installed Nautilus."""

from copy import copy
from types import SimpleNamespace

import pytest

from backend_nautilus.signals.execution_config import ExecutionConfig
from backend_nautilus.tests.test_limit_entry_replay import _Probe, _START, _bytes, _run

_CONDITION_TAPE = [(0, 50000, 1.), (1, 50000, 1.), (2, 49949, .003), (3, 51010, .003),
                   (4, 49948, .007), (5, 48990, 1.), (7, 50000, 1.), (10, 52000, 1.)]
_TP_RACE_TAPE = [(0, 50000, 1.), (1, 49949, .003), (2, 51010, .003), (3, 49949, .007),
                 (4, 48980, 1.), (5, 51010, 1.), (9, 50000, 1.)]


class _FollowupProbe(_Probe):
    fresh_execution = ExecutionConfig()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        fresh = copy(self._strategies['s'])
        fresh.execution = self.fresh_execution
        self._strategies['fresh'] = fresh
        self._trigger_evaluator = SimpleNamespace(evaluate_strategy=self._evaluate_probe_signal)
        self.followups = {}

    def _evaluate(self, now_ms):
        second = (now_ms - _START // 1_000_000) // 1_000
        before = [(order.tags, order.status.name) for order in self.cache.orders()
                  if order.is_reduce_only and not order.is_closed]
        super()._evaluate(now_ms)
        self.followups[second] = (before, self._daily_count.get('fresh', 0),
                                  self._last_signal_time.get('fresh'))

    def _evaluate_probe_signal(self, strategy, context, now_ms):
        at_start = now_ms == _START // 1_000_000
        first = strategy is self._strategies['s']
        fresh_stop = 52_000. if self.sl > 50_000. else 48_000.
        return SimpleNamespace(signal=self.kind.value if first == at_start else 'HOLD',
                               stop_loss_price=self.sl if first else fresh_stop)

    def _create_signal(self, strategy, evaluation, price, now_ms):
        signal = super()._create_signal(strategy, evaluation, price, now_ms)
        if strategy is self._strategies['fresh']:
            signal.strategy_name = 'fresh'
            signal.stop_loss = evaluation.stop_loss_price
        return signal


class _FollowupLimitProbe(_FollowupProbe):
    fresh_execution = ExecutionConfig(entry_order='limit', entry_offset_bps=10.,
                                      entry_timeout_seconds=4)


_DRAIN_TAPE = _CONDITION_TAPE[:5] + [(5, 50000, 1.), (6, 48990, 1.), (7, 51010, 1.),
                                    (8, 51010, 1.), (10, 51010, 1.), (14, 50000, 1.)]


@pytest.mark.parametrize('short', [False, True])
def test_fresh_market_waits_for_maker_protection_and_recovers_after_drain(short):
    tape = [(time, 100000. - price if short else price, size) for time, price, size in _DRAIN_TAPE]

    def run(cancel_ms, evaluations):
        return _run(tape, short=short, cancel_ms=cancel_ms, evaluations=evaluations,
                    probe_type=_FollowupProbe)

    blocked = run(4000., (0, 5))
    _fully_scored(blocked, .010)
    assert [row['strategy_name'] for row in blocked.rows] == ['s', 's']
    assert [order[:3] for order in blocked.orders['stop_loss']] == [('CANCELED', .003, 0.)]
    assert [order[:3] for order in blocked.orders['other']] == [('FILLED', .007, .007)]
    assert [(row['exit_reason'], row['exit_fill_quantity'], row['exit_fill_price'])
            for row in blocked.ledger] == [
        ('take_profit_1', .003, 49000. if short else 51000.),
        ('late_limit_entry_fill', .007, 50052. if short else 49948.),
    ]
    assert blocked.snapshots[5][1:] == blocked.snapshots[4][1:]
    assert blocked.followups[5] == ([(['RTB-LEG:stop_loss'], 'PENDING_CANCEL')], 0, None)

    for admitted in (run(4000., (0, 5, 7)), run(1000., (0, 5))):
        assert admitted.net == 0.
        assert [row['strategy_name'] for row in admitted.rows] == ['s', 's', 'fresh']
        assert admitted.orders['entry'][-1] == ('FILLED', .010, .010, False, False, 'GTC')
        assert admitted.orders['take_profit_1'][-1][:3] == ('FILLED', .010, .010)
        assert admitted.ledger[-1]['exit_fill_quantity'] == .010
    assert _bytes(blocked) == _bytes(run(4000., (0, 5)))


_FLATTEN_TAPE = _CONDITION_TAPE[:4] + [(4, 49948, .002), (5, 48990, .001), (6, 48989, .004),
                                      (7, 48988, 1.), (9, 50000, 1.), (12, 51010, 1.), (16, 50000, 1.)]


def test_fresh_limit_waits_for_maker_flatten_after_stale_stop_takes_residual():
    result = _run(_FLATTEN_TAPE, insert_ms=1000., cancel_ms=2000., evaluations=(0, 5),
                  probe_type=_FollowupLimitProbe)
    assert len(result.orders['entry']) == 1
    assert result.metrics['limit_entry']['submitted'] == 1
    _fully_scored(result, .006)
    assert [order[:3] for order in result.orders['other']] == [('REJECTED', .002, 0.)]
    assert result.followups[5] == ([(None, 'SUBMITTED')], 0, None)
    assert [row['exit_fill_quantity'] for row in result.ledger] == [.003, .001, .002]


def test_fresh_market_waits_for_unfilled_maker_cancel():
    tape = [(0, 50000, 1.), (4, 50000, 1.), (5, 50000, 1.), (7, 50000, 1.),
            (8, 51010, 1.), (10, 51010, 1.), (14, 51010, 1.)]
    result = _run(tape, cancel_ms=2000., evaluations=(0, 5, 7), probe_type=_FollowupProbe)
    assert result.followups[5] == ([], 0, None)
    assert result.followups[7] == ([], 1, _START // 1_000_000 + 7_000)
    assert result.orders['entry'] == [
        ('CANCELED', .010, 0., False, True, 'GTC'), ('FILLED', .010, .010, False, False, 'GTC'),
    ]
    assert result.net == 0.
    assert [row['strategy_name'] for row in result.rows] == ['fresh']
    assert result.metrics['limit_entry']['cancelled_on_timeout'] == 1
    assert result.metrics['limit_entry']['ignored_signals_while_resting'] == 1


def test_undrained_maker_lifecycle_at_replay_end_is_not_scored():
    with pytest.raises(RuntimeError, match=r'Maker lifecycle did not drain before replay end: .*SUBMITTED'):
        _run(_FLATTEN_TAPE[:6], insert_ms=1000., cancel_ms=2000., probe_type=_FollowupLimitProbe)


def _fully_scored(result, quantity):
    assert result.orders['entry'][0][2] == quantity
    assert all(row['status'] == 'CLOSED' for row in result.rows), result.rows
    assert sum(order[2] for leg, orders in result.orders.items() if leg != 'entry'
               for order in orders) == pytest.approx(quantity)
    assert result.net == 0.
    assert all(row['status'] == 'CLOSED' for row in result.ledger)
    assert sum(row['entry_quantity'] for row in result.ledger) == pytest.approx(quantity)
    assert [row['entry_quantity'] for row in result.ledger] == pytest.approx(
        [row['exit_fill_quantity'] for row in result.ledger]
    )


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


@pytest.mark.parametrize('insert_ms,cancel_ms', [(1000., 3000.), (1000., 1000.),
                                                (1000., 2000.), (0., 3000.)])
def test_late_entry_slice_during_condition_exit_stays_in_original_lifecycle(insert_ms, cancel_ms):
    r = _run(_CONDITION_TAPE, insert_ms=insert_ms, cancel_ms=cancel_ms, legacy_exit=3, brackets=False)
    _fully_scored(r, .010)
    assert [order[:3] for order in r.orders['other']] == [('FILLED', .003, .003), ('FILLED', .007, .007)]
    assert [row['exit_reason'] for row in r.rows] == ['take_profit_1', 'take_profit_1']
    first, residual = r.ledger
    if insert_ms:
        assert first['entry_time'] == residual['entry_time'] == _START + 2_000_000_000
        assert first['is_partial']
        assert [first['exit_fill_price'], residual['exit_fill_price']] == [49948., 48990.]
    else:
        # The venue did close and then reopen, so use separate lifecycles, but
        # don't let the late fill ride unscored to end of data.
        assert first['entry_time'] < residual['entry_time']
        assert [first['exit_fill_price'], residual['exit_fill_price']] == [51010., 49948.]


@pytest.mark.parametrize('insert_ms', [2000., 3000.])
def test_condition_exit_residual_closes_with_longer_insert_latency(insert_ms):
    first = int(insert_ms / 1000) + 1
    close = first + 1
    tape = [(s, 50000, 1.) for s in range(first)]
    tape += [(first, 49949, .003), (close, 51010, .003), (close + 1, 49948, .007)]
    tape += [(s, 48990, 1.) for s in range(close + 2, close + 10)]
    r = _run(tape, brackets=False, insert_ms=insert_ms, cancel_ms=3000., legacy_exit=close)
    _fully_scored(r, .010)
    assert [row['exit_reason'] for row in r.ledger] == ['take_profit_1', 'take_profit_1']
    assert r.ledger[0]['entry_time'] == r.ledger[1]['entry_time']
    assert [order[:3] for order in r.orders['other']] == [('FILLED', .003, .003), ('FILLED', .007, .007)]


def test_late_entry_after_tp_does_not_stack_stops_on_canceling_sibling():
    r = _run(_TP_RACE_TAPE, cancel_ms=3000.)
    _fully_scored(r, .010)
    assert [order[:3] for order in r.orders['stop_loss']] == [('CANCELED', .003, 0.)]
    assert r.orders['other'][0][:3] == ('FILLED', .007, .007)
    assert [row['exit_reason'] for row in r.rows] == ['take_profit_1', 'late_limit_entry_fill']


@pytest.mark.parametrize('cancel_ms,stale_qty', [(1000., 0.), (2000., .003), (3000., .003)])
def test_delayed_market_unwind_reconciles_old_stop_without_duplicate_exit(cancel_ms, stale_qty):
    r = _run(_CONDITION_TAPE, insert_ms=1000., cancel_ms=cancel_ms, legacy_exit=3, brackets=True)
    _fully_scored(r, .010)
    assert len(r.orders['stop_loss']) == len(r.orders['take_profit_1']) == 1
    assert r.orders['stop_loss'][0][2] == stale_qty
    # Exactly one market command: an intervening stale leg isn't proof that
    # this order finished. The venue caps its fill to the actual remainder.
    assert [order[:3] for order in r.orders['other']] == [('FILLED', .007 - stale_qty, .007 - stale_qty)]
    expected = [('take_profit_1', .003, 51010.)]
    if stale_qty:
        expected.append(('stale_stop_loss', stale_qty, 48990.))
    expected.append(('late_limit_entry_fill', .007 - stale_qty, 48990.))
    assert [(row['exit_reason'], row['exit_fill_quantity'], row['exit_fill_price'])
            for row in r.ledger] == expected


def test_stale_stop_partial_slices_do_not_consume_the_market_intent():
    tape = _CONDITION_TAPE[:5] + [(5, 48990, .001), (6, 48989, 1.)] + _CONDITION_TAPE[6:]
    r = _run(tape, insert_ms=1000., cancel_ms=3000.)
    _fully_scored(r, .010)
    assert [order[:3] for order in r.orders['stop_loss']] == [('FILLED', .003, .003)]
    assert [order[:3] for order in r.orders['other']] == [('FILLED', .004, .004)]
    assert [(row['exit_reason'], row['exit_fill_quantity']) for row in r.ledger] == [
        ('take_profit_1', .003), ('stale_stop_loss', .001), ('stale_stop_loss', .002),
        ('late_limit_entry_fill', .004),
    ]


@pytest.mark.parametrize('brackets', [False, True])
@pytest.mark.parametrize('insert_ms', [0., 1000., 2000., 3000.])
def test_no_residual_when_entry_cancel_wins(brackets, insert_ms):
    # Keep the first fill, protection insert, and close deterministic while
    # varying send latency; offer no second entry fill until cancel settles.
    delay = int(insert_ms / 1000)
    first = delay + 1
    close = first + delay + 1
    tape = [(0, 50000, 1.)] + [(s, 50000, 1.) for s in range(1, first)]
    tape += [(first, 49949, .003), (close, 51010, 1.), (close + delay + 1, 51010, 1.),
             (close + delay + 2, 49949, .007), (close + delay + 6, 48980, 1.)]
    r = _run(tape, brackets=brackets, insert_ms=insert_ms, cancel_ms=0., legacy_exit=close)
    _fully_scored(r, .003)
    assert [row['exit_reason'] for row in r.ledger] == ['take_profit_1']
    assert len(r.orders.get('stop_loss', [])) == int(brackets)


def test_short_market_stop_fallback_fills_against_consumed_quote():
    r = _run([(0, 50000, 1), (1, 50051, .004), (2, 51010, .002), (3, 51010, 1),
              (4, 51010, 1), (6, 51010, 1)], short=True)
    _fully_scored(r, .006)
    assert r.orders['other'][0][:3] == ('FILLED', .002, .002)
    assert r.rows[0]['exit_reason'] == 'stop_loss'
    assert all(row['pnl_net'] < 0 for row in r.rows)
