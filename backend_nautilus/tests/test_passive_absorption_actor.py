"""Public-callback contract for standalone passive absorption."""
from threading import Event, Thread

import pytest
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.indicators.depth.passive_absorption_actor import PassiveAbsorptionActor
from backend_nautilus.indicators.depth.raw_book_tracker import RawBookTracker
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.test_pulling_actor import ID, OTHER, snapshot, tick

KEYS = ('passive_absorption_active', 'passive_absorption_levels',
        'passive_absorption_volume_bid', 'passive_absorption_volume_ask',
        'passive_absorption_direction')
EMPTY = dict(zip(KEYS, (False, [], 0, 0, 'NONE')))


def setup(max_trades=10000):
    reg = RegistryAdapter()
    for name in ('sat_on_bid', 'sat_on_offer', 'sat_on_bid_price', 'sat_on_offer_price'):
        reg.set(name, 'preserve')
    return PassiveAbsorptionActor(reg, ID, max_trades=max_trades), reg


def values(reg):
    assert all(reg.get(name) == 'preserve' for name in (
        'sat_on_bid', 'sat_on_offer', 'sat_on_bid_price', 'sat_on_offer_price'))
    return {key: reg.get(key) for key in KEYS}


def prime(actor):
    actor.on_data(snapshot(1000))
    actor.on_trade_tick(tick(1050, qty='0.5'))
    actor.on_data(snapshot(1100, bids=((100.01, 9), (99.99, 2))))


@pytest.mark.parametrize('bid,ask,direction', [(1, 1, 'BULLISH'), (1, 2, 'BEARISH'),
                                               (0, 0.5, 'BEARISH'), (0.5, 0, 'BULLISH')])
def test_complete_payload_and_direction(bid, ask, direction):
    actor, reg = setup()
    actor.on_data(snapshot(1000))
    assert values(reg) == dict.fromkeys(KEYS)
    if bid:
        actor.on_trade_tick(tick(1050, qty=str(bid)))
    if ask:
        actor.on_trade_tick(tick(1050, price='101.01', qty=str(ask), side=AggressorSide.BUYER))
    actor.on_data(snapshot(1100, bids=((100.01, 9), (99.99, 2)), asks=((101.01, 11),)))
    levels = []
    if bid:
        levels.append(dict(price=100.01, side='bid', initial_qty=10, current_qty=9,
                           trade_volume=bid, first_seen=1.1))
    if ask:
        levels.append(dict(price=101.01, side='ask', initial_qty=10, current_qty=11,
                           trade_volume=ask, first_seen=1.1))
    assert values(reg) == dict(zip(KEYS, (True, levels, bid, ask, direction)))


@pytest.mark.parametrize('quantity,trade,active', [(9, '0.49', False), (9, '0.5', True),
    (8.99, '0.5', False), (11, '0.5', True), (11.01, '0.5', False)])
def test_qualifying_volume_and_quantity_boundaries(quantity, trade, active):
    actor, reg = setup()
    actor.on_data(snapshot(1000))
    actor.on_trade_tick(tick(1050, qty=trade))
    actor.on_data(snapshot(1100, bids=((100.01, quantity), (99.99, 2))))
    expected = dict(zip(KEYS, (True, [dict(price=100.01, side='bid', initial_qty=10,
        current_qty=quantity, trade_volume=0.5, first_seen=1.1)], 0.5, 0, 'BULLISH')))
    assert values(reg) == (expected if active else EMPTY)


@pytest.mark.parametrize('price,side', [('100.02', AggressorSide.SELLER),
                                      ('100.01', AggressorSide.BUYER)])
def test_exact_price_and_aggressor_side(price, side):
    actor, reg = setup()
    actor.on_data(snapshot(1000))
    actor.on_trade_tick(tick(1050, price=price, qty='1', side=side))
    actor.on_data(snapshot(1100, bids=((100.01, 9), (99.99, 2))))
    assert values(reg) == EMPTY


def test_per_update_threshold_accumulation_and_inactivity_boundary():
    actor, reg = setup()
    actor.on_data(snapshot(1000))
    for ms, quantity in [(1100, 9.9), (1200, 9.8)]:
        actor.on_trade_tick(tick(ms - 50, qty='0.3'))
        actor.on_data(snapshot(ms, bids=((100.01, quantity), (99.99, 2))))
        assert values(reg) == EMPTY  # Two subthreshold updates do not qualify.
    for ms, quantity in [(1300, 9.7), (1400, 9.6)]:
        actor.on_trade_tick(tick(ms - 50, qty='0.5'))
        actor.on_data(snapshot(ms, bids=((100.01, quantity), (99.99, 2))))
    expected = dict(zip(KEYS, (True, [dict(price=100.01, side='bid', initial_qty=9.8,
        current_qty=9.6, trade_volume=1.0, first_seen=1.3)], 1.0, 0, 'BULLISH')))
    assert values(reg) == expected
    actor.on_data(snapshot(31400, bids=((100.01, 9.6), (99.99, 2))))
    assert values(reg) == expected
    actor.on_data(snapshot(31401, bids=((100.01, 9.6), (99.99, 2))))
    assert values(reg) == EMPTY


def test_nonqualifying_update_preserves_legacy_last_observation_not_current_depth():
    actor, reg = setup()
    prime(actor)
    expected = values(reg)
    assert expected['passive_absorption_active'] is True
    actor.on_data(snapshot(1200, bids=((100.01, 15), (99.99, 2))))
    assert values(reg) == expected
    actor.on_data(snapshot(31100, bids=((99.99, 2),)))
    assert values(reg) == expected  # Legacy retains the last qualifying level until its TTL.
    actor.on_data(snapshot(31101, bids=((99.99, 2),)))
    assert values(reg) == EMPTY


def test_seed_late_future_and_unchanged_quantity_trade_consumption():
    actor, reg = setup()
    actor.on_trade_tick(tick(950, qty='1'))
    for key in KEYS:
        reg.set(key, 'stale')
    actor.on_data(snapshot(1000))
    assert values(reg) == dict.fromkeys(KEYS)
    actor.on_trade_tick(tick(1000, qty='1'))  # Not after the book seed.
    actor.on_trade_tick(tick(1150, qty='0.5'))
    actor.on_data(snapshot(1100, bids=((100.01, 9.5), (99.99, 2))))
    assert values(reg) == EMPTY
    actor.on_data(snapshot(1200, bids=((100.01, 9.6), (99.99, 2))))
    assert values(reg)['passive_absorption_levels'] == [dict(price=100.01, side='bid',
        initial_qty=9.5, current_qty=9.6, trade_volume=0.5, first_seen=1.2)]
    actor.on_trade_tick(tick(1250, qty='1'))
    actor.on_data(snapshot(1300, bids=((100.01, 9.6), (99.99, 2))))
    actor.on_data(snapshot(1400, bids=((100.01, 9.7), (99.99, 2))))
    assert reg.get('passive_absorption_volume_bid') == 0.5


@pytest.mark.parametrize('kind', ['gap', 'no_data', 'crossed', 'duplicate', 'length',
                                  'regression', 'flags', 'nan', 'overflow', 'aggressor'])
def test_discontinuity_clears_history_and_requires_reseed(kind):
    actor, reg = setup(max_trades=1)
    prime(actor)
    # A consumer can observe stale values from the previous publisher/session.
    for key in KEYS:
        reg.set(key, 'stale')
    if kind == 'aggressor':
        actor.on_trade_tick(tick(1150, side=AggressorSide.NO_AGGRESSOR))
    else:
        bad = snapshot(1000 if kind == 'regression' else 1200,
                       gap=kind == 'gap', no_data=kind == 'no_data')
        if kind == 'crossed': bad.bid_prices[0] = 102
        if kind == 'duplicate': bad.bid_prices[1] = bad.bid_prices[0]
        if kind == 'length': bad.bid_qtys.pop()
        if kind == 'flags': bad.gap = 1
        if kind == 'nan': bad.bid_qtys[0] = float('nan')
        if kind == 'overflow':
            actor.on_trade_tick(tick(1150))
            actor.on_trade_tick(tick(1151))
        actor.on_data(bad)
    assert values(reg) == dict.fromkeys(KEYS)
    actor.on_data(snapshot(1300))
    assert values(reg) == dict.fromkeys(KEYS)
    actor.on_data(snapshot(1400))
    assert values(reg) == EMPTY


def test_foreign_events_and_lifecycle_preserve_other_keys():
    calls = []
    class Probe(PassiveAbsorptionActor):
        def subscribe_data(self, typ, **kw): calls.append(('data+', typ.type, kw['instrument_id']))
        def subscribe_trade_ticks(self, instrument): calls.append(('tick+', instrument))
        def unsubscribe_data(self, typ, **kw): calls.append(('data-', typ.type, kw['instrument_id']))
        def unsubscribe_trade_ticks(self, instrument): calls.append(('tick-', instrument))
    _, reg = setup()
    actor = Probe(reg, ID)
    actor.on_start()
    prime(actor)
    before = values(reg)
    actor.on_data(snapshot(1200, instrument=OTHER, gap=True))
    actor.on_trade_tick(tick(1201, instrument=OTHER, side=AggressorSide.NO_AGGRESSOR))
    assert values(reg) == before
    for key in KEYS:
        reg.set(key, 'stale')
    actor.on_stop()
    assert values(reg) == dict.fromkeys(KEYS)
    assert calls == [('data+', RawL2Snapshot, ID), ('tick+', ID),
                     ('data-', RawL2Snapshot, ID), ('tick-', ID)]


def test_callback_serialization_and_repeatable_exchange_time(monkeypatch):
    entered, release, started, done = Event(), Event(), Event(), Event()
    original = RawBookTracker.process_snapshot
    def paused(self, *args, **kwargs):
        entered.set()
        assert release.wait(2)
        return original(self, *args, **kwargs)
    actor, reg = setup()
    actor.on_data(snapshot(1000))
    monkeypatch.setattr(RawBookTracker, 'process_snapshot', paused)
    worker = Thread(target=actor.on_data, args=(snapshot(1100, bids=((100.01, 9.5), (99.99, 2))),))
    def deliver():
        started.set()
        actor.on_trade_tick(tick(1150, qty='0.5'))
        done.set()
    trader = Thread(target=deliver)
    worker.start()
    try:
        assert entered.wait(2)
        trader.start()
        assert started.wait(2)
        assert not done.wait(0.1)
    finally:
        release.set()
        worker.join(2)
        if trader.ident is not None: trader.join(2)
    assert not worker.is_alive() and not trader.is_alive() and done.is_set()
    actor.on_data(snapshot(1200, bids=((100.01, 9.6), (99.99, 2))))
    repeat, other = setup()
    repeat.on_data(snapshot(1000))
    repeat.on_data(snapshot(1100, bids=((100.01, 9.5), (99.99, 2))))
    repeat.on_trade_tick(tick(1150, qty='0.5'))
    repeat.on_data(snapshot(1200, bids=((100.01, 9.6), (99.99, 2))))
    assert values(reg) == values(other)
    assert reg.get('passive_absorption_volume_bid') == 0.5
