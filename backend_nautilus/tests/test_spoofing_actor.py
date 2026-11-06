"""Public callback tests for experimental, execution-filtered spoofing."""
from threading import Event, Thread

import pytest
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.depth.spoofing_actor import SpoofingActor
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.indicators.depth.raw_book_tracker import RawBookTracker
from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.tests.test_pulling_actor import ID, OTHER, snapshot, tick

KEYS = ('spoofing_detected', 'spoofing_last', 'spoofing_count_5m',
        'spoofing_bid_count_5m', 'spoofing_ask_count_5m',
        'spoofing_direction', 'spoofing_zones', 'spoofing_recent')


def setup(**kwargs):
    registry = RegistryAdapter()
    return SpoofingActor(registry, ID, **kwargs), registry


def frame(ms, bid=10, ask=10, **kwargs):
    return snapshot(ms, bids=((100, bid),), asks=((200, ask),), **kwargs)


def values(registry):
    return {key: registry.get(key) for key in KEYS}


@pytest.mark.parametrize('side,direction', [('ask', 'BULLISH'), ('bid', 'BEARISH')])
def test_large_withdrawal_publishes_all_legacy_keys(side, direction):
    actor, registry = setup()
    actor.on_data(frame(1000))
    assert values(registry) == dict.fromkeys(KEYS)
    actor.on_data(frame(2000, **{side: 1}))
    event = {'price': 200 if side == 'ask' else 100, 'side': side, 'qty': 10,
             'existed_seconds': 1, 'distance_when_pulled': 50,
             'implied_direction': direction, 'timestamp': 2}
    assert values(registry) == {
        'spoofing_detected': True, 'spoofing_last': event, 'spoofing_count_5m': 1,
        'spoofing_bid_count_5m': int(side == 'bid'),
        'spoofing_ask_count_5m': int(side == 'ask'), 'spoofing_direction': direction,
        'spoofing_zones': [event['price']], 'spoofing_recent': [event],
    }


def assert_neutral(registry):
    assert values(registry) == {
        'spoofing_detected': False, 'spoofing_last': None, 'spoofing_count_5m': 0,
        'spoofing_bid_count_5m': 0, 'spoofing_ask_count_5m': 0,
        'spoofing_direction': 'NEUTRAL', 'spoofing_zones': [], 'spoofing_recent': [],
    }


@pytest.mark.parametrize('remaining', [4, 2])
def test_membership_loss_or_exact_eighty_percent_is_not_spoofing(remaining):
    actor, registry = setup()
    actor.on_data(frame(1000))
    actor.on_data(frame(2000, ask=remaining))
    assert_neutral(registry)
    actor.on_data(frame(2100, ask=remaining))
    assert_neutral(registry)


@pytest.mark.parametrize('side,price,aggressor', [
    ('ask', '200', AggressorSide.BUYER), ('bid', '100', AggressorSide.SELLER),
])
def test_execution_attributed_removal_never_becomes_later_spoofing(side, price, aggressor):
    actor, registry = setup()
    actor.on_data(frame(1000))
    actor.on_trade_tick(tick(1950, price=price, qty='9', side=aggressor))
    actor.on_data(frame(2000, **{side: 1}))
    assert_neutral(registry)
    actor.on_data(frame(2100, **{side: 1}))
    assert_neutral(registry)


def test_accumulated_execution_cannot_be_counted_as_withdrawal():
    actor, registry = setup()
    actor.on_data(frame(1000))
    actor.on_trade_tick(tick(1050, price='200', qty='5', side=AggressorSide.BUYER))
    actor.on_data(frame(1100, ask=5))
    assert_neutral(registry)
    actor.on_data(frame(1200, ask=1))
    assert_neutral(registry)
    actor.on_data(frame(1300, ask=1))
    assert_neutral(registry)


def test_withdrawal_below_wall_threshold_can_finish_over_multiple_snapshots():
    actor, registry = setup()
    actor.on_data(frame(1000))
    actor.on_data(frame(2000, ask=4))
    assert_neutral(registry)
    actor.on_data(frame(2100, ask=1.99))
    assert registry.get('spoofing_count_5m') == 1
    assert registry.get('spoofing_last')['timestamp'] == 2.1
    assert registry.get('spoofing_last')['qty'] == 10


@pytest.mark.parametrize('duration,ask_price,detected', [
    (600, 500, True), (600.001, 500, False), (1, 500.002, False),
])
def test_existing_lifetime_and_distance_limits(duration, ask_price, detected):
    actor, registry = setup()
    actor.on_data(snapshot(1000, bids=((100, 10),), asks=((ask_price, 10),)))
    actor.on_data(snapshot(round(1000 + duration * 1000),
                           bids=((100, 10),), asks=((ask_price, 1),)))
    if detected:
        assert registry.get('spoofing_detected') is True
        assert registry.get('spoofing_last')['existed_seconds'] == 600
        assert registry.get('spoofing_last')['distance_when_pulled'] == 200
        assert registry.get('spoofing_count_5m') == 1
    else:
        assert_neutral(registry)


def test_threshold_population_change_is_not_a_withdrawal():
    actor, registry = setup()
    actor.on_data(frame(1000))
    actor.on_data(snapshot(2000, bids=((100, 10),), asks=((200, 10), (201, 1000))))
    assert_neutral(registry)
    actor.on_data(snapshot(2100, bids=((100, 10),), asks=((200, 1), (201, 1000))))
    assert registry.get('spoofing_count_5m') == 1
    assert registry.get('spoofing_last')['price'] == 200
    assert registry.get('spoofing_last')['timestamp'] == 2.1


def test_terminal_candidate_waits_for_wall_reappearance_before_rearming():
    actor, registry = setup()
    actor.on_data(frame(1000, ask=100))
    actor.on_data(frame(2000, ask=10))
    assert registry.get('spoofing_count_5m') == 1
    actor.on_data(frame(2100, ask=10))
    actor.on_data(frame(3000, ask=1))
    assert registry.get('spoofing_count_5m') == 1
    actor.on_data(frame(4000, ask=10))
    actor.on_data(frame(5000, ask=1))
    assert registry.get('spoofing_count_5m') == 2
    assert registry.get('spoofing_last')['qty'] == 10


def test_partial_execution_is_subtracted_and_remaining_withdrawal_can_qualify():
    actor, registry = setup()
    actor.on_data(frame(1000))
    actor.on_trade_tick(tick(1050, price='200', qty='1', side=AggressorSide.BUYER))
    actor.on_data(frame(1100, ask=9))
    assert_neutral(registry)
    actor.on_data(frame(1200, ask=0.5))
    assert registry.get('spoofing_count_5m') == 1
    assert registry.get('spoofing_last')['qty'] == 10


def test_expiry_changes_only_time_window_indicators():
    actor, registry = setup()
    actor.on_data(frame(1000))
    actor.on_data(frame(2000, ask=1))
    original = values(registry)
    assert original['spoofing_count_5m'] == 1
    for ms, detected, count in [(122000, True, 1), (122001, False, 1),
                                (302000, False, 1), (302001, False, 0)]:
        actor.on_data(frame(ms, ask=1))
        assert values(registry) == {
            **original, 'spoofing_detected': detected, 'spoofing_count_5m': count,
            'spoofing_ask_count_5m': count, 'spoofing_direction': 'BULLISH' if count else 'NEUTRAL',
            'spoofing_zones': [200] if count else [],
        }


@pytest.mark.parametrize('kind', ['gap', 'no_data', 'crossed', 'regressed', 'arrays', 'overflow'])
def test_discontinuities_clear_events_and_require_reseed(kind):
    actor, registry = setup(max_trades=1)
    actor.on_data(frame(1000))
    actor.on_data(frame(2000, ask=1))
    assert registry.get('spoofing_count_5m') == 1
    bad = frame(2100, ask=1)
    if kind in ('gap', 'no_data'):
        bad = frame(2100, **{kind: True})
    elif kind == 'crossed':
        bad = snapshot(2100, bids=((300, 10),), asks=((200, 1),))
    elif kind == 'regressed':
        bad = frame(2000)
    elif kind == 'arrays':
        bad.ask_qtys.clear()
    else:
        actor.on_trade_tick(tick(2050))
        actor.on_trade_tick(tick(2051))
    actor.on_data(bad)
    assert values(registry) == dict.fromkeys(KEYS)
    actor.on_data(frame(2200))
    assert values(registry) == dict.fromkeys(KEYS)
    actor.on_data(frame(2300))
    assert_neutral(registry)


def test_foreign_data_is_ignored_but_invalid_own_trade_clears():
    actor, registry = setup()
    actor.on_data(frame(1000))
    actor.on_data(frame(2000, ask=1))
    before = values(registry)
    actor.on_data(frame(2100, instrument=OTHER, gap=True))
    actor.on_trade_tick(tick(2150, instrument=OTHER))
    assert values(registry) == before
    actor.on_trade_tick(tick(2151, side=AggressorSide.NO_AGGRESSOR))
    assert values(registry) == dict.fromkeys(KEYS)
    actor.on_data(frame(2200))
    actor.on_data(frame(2300))
    assert_neutral(registry)


def test_lifecycle_unsubscribes_both_streams_and_clears():
    calls = []
    class Probe(SpoofingActor):
        def subscribe_data(self, kind, **kwargs):
            calls.append(('data+', kind.type, kwargs['instrument_id']))
        def subscribe_trade_ticks(self, instrument_id):
            calls.append(('trade+', instrument_id))
        def unsubscribe_data(self, kind, **kwargs):
            calls.append(('data-', kind.type, kwargs['instrument_id']))
        def unsubscribe_trade_ticks(self, instrument_id):
            calls.append(('trade-', instrument_id))
    registry = RegistryAdapter()
    actor = Probe(registry, ID)
    actor.on_start()
    actor.on_data(frame(1000))
    actor.on_data(frame(2000, ask=1))
    actor.on_stop()
    assert calls == [('data+', RawL2Snapshot, ID), ('trade+', ID),
                     ('data-', RawL2Snapshot, ID), ('trade-', ID)]
    assert values(registry) == dict.fromkeys(KEYS)


def test_callbacks_serialize_and_preserve_execution_attribution(monkeypatch):
    entered, release, started, done = Event(), Event(), Event(), Event()
    original = RawBookTracker.process_snapshot
    def paused(self, *args, **kwargs):
        entered.set()
        assert release.wait(2)
        return original(self, *args, **kwargs)
    actor, registry = setup()
    actor.on_data(frame(1000))
    monkeypatch.setattr(RawBookTracker, 'process_snapshot', paused)
    book_thread = Thread(target=actor.on_data, args=(frame(1100),))
    def trade():
        started.set()
        actor.on_trade_tick(tick(1150, price='200', qty='9', side=AggressorSide.BUYER))
        done.set()
    trade_thread = Thread(target=trade)
    book_thread.start()
    try:
        assert entered.wait(2)
        trade_thread.start()
        assert started.wait(2)
        assert not done.wait(0.1)
    finally:
        release.set()
        book_thread.join(2)
        if trade_thread.ident is not None:
            trade_thread.join(2)
    assert not book_thread.is_alive() and not trade_thread.is_alive()
    assert done.is_set()
    actor.on_data(frame(1200, ask=1))
    assert_neutral(registry)


def test_history_cap_and_repeated_delivery_are_deterministic():
    def run():
        actor, registry = setup()
        for i in range(51):
            price, start = 1000 + i * 100, 1000 + i * 20
            actor.on_data(snapshot(start, bids=((price - 100, 1),), asks=((price, 10),)))
            actor.on_data(snapshot(start + 10, bids=((price - 100, 1),), asks=((price, 1),)))
        return values(registry)
    result = run()
    assert result == run()
    assert result['spoofing_detected'] is True
    assert result['spoofing_count_5m'] == result['spoofing_ask_count_5m'] == 50
    assert result['spoofing_bid_count_5m'] == 0
    assert result['spoofing_direction'] == 'BULLISH'
    assert sorted(result['spoofing_zones']) == list(range(1100, 6100, 100))
    expected = [
        {'price': 1000 + i * 100, 'side': 'ask', 'qty': 10,
         'existed_seconds': (1010 + i * 20) / 1000 - (1000 + i * 20) / 1000,
         'distance_when_pulled': 50, 'implied_direction': 'BULLISH',
         'timestamp': (1010 + i * 20) / 1000}
        for i in range(31, 51)
    ]
    assert result['spoofing_recent'] == expected
    assert result['spoofing_last'] == expected[-1]
