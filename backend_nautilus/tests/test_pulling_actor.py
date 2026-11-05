from threading import Event, Thread

import pytest
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TradeId
from nautilus_trader.model.objects import Price, Quantity

from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.indicators.depth.pulling_actor import PullingActor
from backend_nautilus.indicators.depth.raw_book_tracker import RawBookTracker
from backend_nautilus.registry.adapter import RegistryAdapter

ID = InstrumentId.from_str('BTCUSDT-PERP.BINANCE')
OTHER = InstrumentId.from_str('ETHUSDT-PERP.BINANCE')
KEYS = ('pulling_bid_volume_5m', 'pulling_ask_volume_5m', 'pulling_bid_count_5m',
        'pulling_ask_count_5m', 'pulling_dominant', 'pulling_significant_last',
        'pulling_near_price', 'pulling_zones', 'pulling_direction_signal')


def snapshot(ms, bids=((100.01, 10), (99.99, 2)), asks=((101.01, 10),),
             *, instrument=ID, gap=False, no_data=False):
    return RawL2Snapshot(instrument_id=instrument, bid_prices=[p for p, q in bids],
                         bid_qtys=[q for p, q in bids], ask_prices=[p for p, q in asks],
                         ask_qtys=[q for p, q in asks], gap=gap, no_data=no_data,
                         ts_event=ms * 1_000_000, ts_init=ms * 1_000_000)


def tick(ms, price='100.01', qty='4', side=AggressorSide.SELLER, instrument=ID):
    return TradeTick(instrument, Price.from_str(price), Quantity.from_str(qty), side,
                     TradeId(str(ms)), ms * 1_000_000, ms * 1_000_000)


def setup(max_trades=10000):
    registry = RegistryAdapter()
    return PullingActor(registry, ID, max_trades=max_trades), registry


def values(registry):
    return {key: registry.get(key) for key in KEYS}


def test_seed_execution_exact_levels_and_expiry():
    actor, registry = setup()
    actor.on_data(snapshot(1000))
    assert values(registry) == dict.fromkeys(KEYS)
    actor.on_trade_tick(tick(1050))
    actor.on_data(snapshot(1100, bids=((100.01, 6), (99.99, 1))))
    result = values(registry)
    assert result == {'pulling_bid_volume_5m': 1, 'pulling_ask_volume_5m': 0,
                      'pulling_bid_count_5m': 1, 'pulling_ask_count_5m': 0,
                      'pulling_dominant': 'BID',
                      'pulling_significant_last': {'price': 99.99, 'side': 'bid', 'qty': 1,
                                                    'timestamp': 1.1, 'significant': True},
                      'pulling_near_price': True,
                      'pulling_zones': [{'price': 0.0, 'bid_qty': 1, 'ask_qty': 0.0}],
                      'pulling_direction_signal': 'BEARISH'}
    actor.on_data(snapshot(301101, bids=((100.01, 6), (99.99, 1))))
    assert registry.get('pulling_bid_volume_5m') == 0
    assert registry.get('pulling_bid_count_5m') == 0
    assert registry.get('pulling_zones') == []


@pytest.mark.parametrize('discontinuity', ['gap', 'no_data', 'invalid', 'duplicate', 'length', 'overflow'])
def test_discontinuity_clears_and_requires_reseed(discontinuity):
    actor, registry = setup(max_trades=1)
    actor.on_data(snapshot(1000))
    actor.on_data(snapshot(1100, bids=((100.01, 5), (99.99, 2))))
    assert registry.get('pulling_bid_volume_5m') == 5
    if discontinuity == 'overflow':
        actor.on_trade_tick(tick(1150))
        actor.on_trade_tick(tick(1151))
        bad = snapshot(1200)
    elif discontinuity in ('gap', 'no_data'):
        bad = snapshot(1200, **{discontinuity: True})
    elif discontinuity == 'invalid':
        bad = snapshot(1200, bids=((102, 1),))
    elif discontinuity == 'duplicate':
        bad = snapshot(1200, bids=((100, 1), (100, 2)))
    else:
        bad = snapshot(1200)
        bad.bid_qtys.pop()
    actor.on_data(bad)
    assert values(registry) == dict.fromkeys(KEYS)
    actor.on_data(snapshot(1300))
    assert values(registry) == dict.fromkeys(KEYS)
    actor.on_data(snapshot(1400))
    assert registry.get('pulling_bid_volume_5m') == 0
    assert registry.get('pulling_ask_volume_5m') == 0


def test_foreign_instruments_are_ignored_and_wrong_side_is_pulling():
    actor, registry = setup()
    actor.on_data(snapshot(1000))
    actor.on_trade_tick(tick(1050, side=AggressorSide.BUYER))
    actor.on_trade_tick(tick(1051, instrument=OTHER))
    actor.on_data(snapshot(1100, bids=((100.01, 6), (99.99, 2))))
    assert registry.get('pulling_bid_volume_5m') == 4
    before = values(registry)
    actor.on_data(snapshot(1200, instrument=OTHER, gap=True))
    actor.on_trade_tick(tick(1201, instrument=OTHER))
    assert values(registry) == before
    actor.on_data(snapshot(1300, bids=((100.01, 5), (99.99, 2))))
    assert registry.get('pulling_bid_volume_5m') == 5


def test_unknown_aggressor_invalidates_then_reseeds():
    actor, registry = setup()
    actor.on_data(snapshot(1000))
    actor.on_data(snapshot(1100, bids=((100.01, 5), (99.99, 2))))
    assert registry.get('pulling_bid_volume_5m') == 5
    actor.on_trade_tick(tick(1150, side=AggressorSide.NO_AGGRESSOR))
    assert values(registry) == dict.fromkeys(KEYS)
    actor.on_data(snapshot(1200))
    assert values(registry) == dict.fromkeys(KEYS)
    actor.on_data(snapshot(1300))
    assert registry.get('pulling_bid_volume_5m') == 0


def test_reference_is_raw_mid_not_bucket_floor():
    actor, registry = setup()
    actor.on_data(snapshot(1000, bids=((999.9, 1), (799.95, 2)), asks=((1000.1, 1),)))
    actor.on_data(snapshot(1100, bids=((999.9, 1), (799.95, 1)), asks=((1000.1, 1),)))
    assert registry.get('pulling_bid_volume_5m') == 1
    assert registry.get('pulling_near_price') is False


def test_buyer_trade_consumes_ask_and_bid_removal_remains_pulling():
    actor, registry = setup()
    actor.on_data(snapshot(1000))
    actor.on_trade_tick(tick(1050, price='101.01', side=AggressorSide.BUYER))
    actor.on_data(snapshot(1100, bids=((100.01, 9), (99.99, 2)), asks=((101.01, 6),)))
    assert registry.get('pulling_bid_volume_5m') == 1
    assert registry.get('pulling_ask_volume_5m') == 0
    assert registry.get('pulling_direction_signal') == 'BEARISH'


def test_lifecycle_subscribes_and_unsubscribes_both_streams():
    class Probe(PullingActor):
        def subscribe_data(self, data_type, **kwargs):
            calls.append(('data+', data_type.type, kwargs['instrument_id']))
        def subscribe_trade_ticks(self, instrument_id):
            calls.append(('tick+', instrument_id))
        def unsubscribe_data(self, data_type, **kwargs):
            calls.append(('data-', data_type.type, kwargs['instrument_id']))
        def unsubscribe_trade_ticks(self, instrument_id):
            calls.append(('tick-', instrument_id))
    calls = []
    registry = RegistryAdapter()
    actor = Probe(registry, ID)
    actor.on_data(snapshot(1000))
    actor.on_data(snapshot(1100, bids=((100.01, 5), (99.99, 2))))
    assert registry.get('pulling_bid_volume_5m') == 5
    actor.on_start()
    actor.on_stop()
    assert calls == [('data+', RawL2Snapshot, ID), ('tick+', ID),
                     ('data-', RawL2Snapshot, ID), ('tick-', ID)]
    assert values(registry) == dict.fromkeys(KEYS)


def test_repeatable_delivery():
    def run():
        actor, registry = setup()
        actor.on_data(snapshot(1000))
        actor.on_trade_tick(tick(1050))
        actor.on_data(snapshot(1100, bids=((100.01, 6), (99.99, 1))))
        return values(registry)
    assert run() == run()
    assert run()['pulling_bid_volume_5m'] == 1


def test_callbacks_serialize_compound_state(monkeypatch):
    entered, release, tick_started, tick_done = Event(), Event(), Event(), Event()
    original = RawBookTracker.process_snapshot
    def paused(self, *args, **kwargs):
        entered.set()
        assert release.wait(2)
        return original(self, *args, **kwargs)
    actor, registry = setup()
    actor.on_data(snapshot(1000))
    monkeypatch.setattr(RawBookTracker, 'process_snapshot', paused)
    worker = Thread(target=actor.on_data, args=(snapshot(1100),))
    def deliver():
        tick_started.set()
        actor.on_trade_tick(tick(1150))
        tick_done.set()
    trader = Thread(target=deliver)
    worker.start()
    try:
        assert entered.wait(2)
        trader.start()
        assert tick_started.wait(2)
        assert not tick_done.wait(0.1)
    finally:
        release.set()
        worker.join(2)
        if trader.ident is not None:
            trader.join(2)
    assert not worker.is_alive() and not trader.is_alive()
    assert tick_done.is_set()
    actor.on_data(snapshot(1200, bids=((100.01, 6), (99.99, 2))))
    assert registry.get('pulling_bid_volume_5m') == 0
