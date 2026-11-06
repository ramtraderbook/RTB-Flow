"""Contrato público del núcleo aislado, sin tocar registry ni estrategias."""
import pytest

from backend_nautilus.indicators.depth.refreshing_detector import (
    RawRefreshingDetector, RefreshingLevel,
)


class Scenario:
    def __init__(self, *, max_trades=10000, offset=0):
        self.detector = RawRefreshingDetector(max_trades=max_trades)
        self.bids = {99: 10, 100: 10}
        self.asks = {101: 10, 102: 10}
        self.offset = offset
        assert self.detector.get_state().active is None
        assert self.snapshot(0).status == 'seed'

    def snapshot(self, t, **overrides):
        args = dict(timestamp_ms=t + self.offset, bids=self.bids, asks=self.asks)
        args.update(overrides)
        return self.detector.process_snapshot(**args)

    def execution(self, t, side='bid', price=100):
        self.detector.add_trade(t - 1 + self.offset, price, 1,
                                'sell' if side == 'bid' else 'buy')
        book = self.bids if side == 'bid' else self.asks
        book[price] -= 1
        if book[price] == 0:
            del book[price]
        return self.snapshot(t)

    def refill(self, t, side='bid', price=100):
        book = self.bids if side == 'bid' else self.asks
        book[price] = book.get(price, 0) + 1
        return self.snapshot(t)

    def cycle(self, t, side='bid', price=100, delay=100):
        self.execution(t, side, price)
        return self.refill(t + delay, side, price)


def assert_level(state, *, side='bid', price=100, count=3, last=600):
    assert state.status == 'ready'
    assert state.active is True
    assert state.levels == (RefreshingLevel(price, side, count, last),)


def confirm(s):
    for t in (100, 300, 500):
        state = s.cycle(t)
    assert_level(state)
    return state


@pytest.mark.parametrize('side,price', [('bid', 100), ('ask', 101)])
def test_three_distinct_cycles_confirm_symmetrically(side, price):
    s = Scenario()
    for t in (100, 300):
        state = s.cycle(t, side, price)
        assert state.active is False
        assert state.levels == ()
    state = s.cycle(500, side, price)
    assert_level(state, side=side, price=price)
    assert state.timestamp_ms == 600


def test_nearby_price_cannot_borrow_execution():
    s = Scenario()
    s.execution(100)
    s.refill(200, price=100.04)  # Mismo redondeo a0,1; distinto precio exacto.
    for t in (300, 500):
        assert s.cycle(t, price=100.04).active is False
    assert_level(s.cycle(700, price=100.04), price=100.04, last=800)


def test_same_price_on_opposite_side_cannot_borrow_execution():
    s = Scenario()
    s.execution(100)
    del s.bids[100]
    s.asks[100] = 10
    assert s.snapshot(200).active is False
    for t in (300, 500):
        assert s.cycle(t, 'ask', 100).active is False
    assert_level(s.cycle(700, 'ask', 100), side='ask', last=800)


@pytest.mark.parametrize('remove', [False, True])
def test_cancellation_without_trade_evidence_never_starts_cycle(remove):
    s = Scenario()
    for t in (100, 300, 500):
        if remove:
            del s.bids[100]
        else:
            s.bids[100] -= 1
        s.snapshot(t)
        assert s.refill(t + 100).active is False
    for t in (700, 900):
        assert s.cycle(t).active is False
    assert_level(s.cycle(1100), last=1200)


@pytest.mark.parametrize('executions', [(100,), (100, 150)])
def test_one_execution_cannot_be_reused_by_multiple_refills(executions):
    s = Scenario()
    for t in executions:
        s.execution(t)
    for t in (200, 300, 400):
        assert s.refill(t).active is False
    assert s.cycle(500).active is False
    assert_level(s.cycle(700), last=800)


@pytest.mark.parametrize('delay,active', [(4999, True), (5000, False)])
def test_refill_is_strictly_before_five_seconds(delay, active):
    s = Scenario()
    for t in (100, 6100, 12100):
        state = s.cycle(t, delay=delay)
    assert state.active is active
    if active:
        assert_level(state, last=12100 + delay)
    else:
        assert state.levels == ()
        for t in (17300, 17500, 17700):
            state = s.cycle(t)
        assert_level(state, last=17800)


@pytest.mark.parametrize('span,active', [(60000, True), (60001, False)])
def test_confirmation_window_includes_exactly_sixty_seconds(span, active):
    s = Scenario()
    last = 1000 + span
    for refill in (1000, 31000, last):
        state = s.cycle(refill - 100)
    assert state.active is active
    if active:
        assert_level(state, last=last)
    else:
        assert state.levels == ()
    assert_level(s.cycle(last + 100), last=last + 200)


def test_recalculation_and_unpaired_adds_cannot_extend_inactivity_ttl():
    s = Scenario()
    original = confirm(s)
    assert_level(s.snapshot(1000))
    assert_level(s.refill(2000))  # No ejecución pendiente: no renueva last_refill.
    assert_level(s.snapshot(60600), count=1)
    assert_level(s.snapshot(120600), count=0)
    expired = s.snapshot(120601)
    assert expired.active is False and expired.levels == ()
    assert_level(original)  # Snapshot previamente retornado no mutó.


def test_real_new_cycle_extends_confirmation_from_its_refill_time():
    s = Scenario()
    confirm(s)
    assert_level(s.cycle(90000), count=1, last=90100)
    assert_level(s.snapshot(210100), count=0, last=90100)
    assert s.snapshot(210101).active is False


@pytest.mark.parametrize('cause', ['gap', 'no_data', 'invalid', 'overflow', 'reset'])
def test_discontinuity_erases_confirmation_and_requires_fresh_cycles(cause):
    s = Scenario(max_trades=1)
    previous = confirm(s)
    if cause == 'reset':
        s.detector.reset()
    elif cause == 'overflow':
        s.detector.add_trade(650, 100, 1, 'sell')
        s.detector.add_trade(651, 100, 1, 'sell')
        assert s.snapshot(700).status == 'overflow'
    elif cause == 'invalid':
        assert s.snapshot(700, bids={100: -1}).status == 'invalid'
    else:
        assert s.snapshot(700, **{cause: True}).status == cause
    state = s.detector.get_state()
    assert state.active is None and state.levels == ()
    assert s.snapshot(800).status == 'seed'
    assert s.detector.get_state().active is None
    assert s.snapshot(900).active is False
    for t in (1000, 1200):
        assert s.cycle(t).active is False
    assert_level(s.cycle(1400), last=1500)
    assert_level(previous)


def test_invalid_trade_clears_evidence_and_keeps_exact_error_contract(capsys):
    s = Scenario()
    confirm(s)
    with pytest.raises(ValueError, match='^invalid trade$'):
        s.detector.add_trade(650, 100, 0, 'sell')
    assert s.detector.get_state().status == 'invalid'
    assert s.detector.get_state().active is None
    assert s.detector.get_state().levels == ()
    assert s.snapshot(800).status == 'seed'
    assert s.snapshot(900).active is False
    for t in (1000, 1200):
        assert s.cycle(t).active is False
    assert_level(s.cycle(1400), last=1500)
    assert capsys.readouterr() == ('', '')


def test_exchange_time_translation_and_identical_replay_are_deterministic():
    def run(offset):
        s = Scenario(offset=offset)
        states = [s.detector.get_state()]
        states.extend(s.cycle(t) for t in (100, 300, 500))
        states.extend(s.snapshot(t) for t in (60600, 120600, 120601))
        assert states[3].active is True and states[-1].active is False
        return [(v.status, v.timestamp_ms - offset, v.active,
                 tuple((l.price, l.side, l.cycles_in_window,
                        l.last_refill_ms - offset) for l in v.levels)) for v in states]
    assert run(0) == run(0) == run(1_785_542_400_000)
