import pytest
from nautilus_trader.model.identifiers import InstrumentId
from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.indicators.depth.ltht_actor import LTHTActor
from backend_nautilus.registry.adapter import RegistryAdapter

ID = InstrumentId.from_str('BTCUSDT-PERP.BINANCE')
KEYS = ('ltht_bid_levels', 'ltht_ask_levels', 'stht_bid_levels', 'stht_ask_levels',
        'ltht_count_bid', 'ltht_count_ask', 'ltht_nearest_bid', 'ltht_nearest_ask',
        'channeling_active', 'channeling_high', 'channeling_low', 'channeling_range')

def snap(ms, bids=None, asks=None, instrument=ID, **flags):
    bids = {100: 5} if bids is None else bids
    asks = {200: 5} if asks is None else asks
    return RawL2Snapshot(instrument_id=instrument, bid_prices=list(bids), bid_qtys=list(bids.values()),
        ask_prices=list(asks), ask_qtys=list(asks.values()), gap=flags.get('gap', False),
        no_data=flags.get('no_data', False), ts_event=ms * 1000000, ts_init=ms * 1000000)

def values(registry):
    return {key: registry.get(key) for key in KEYS}

def test_gap_clears_and_reseeds():
    registry = RegistryAdapter()
    actor = LTHTActor(registry, ID)
    actor.on_data(snap(1000))
    actor.on_data(snap(601000))
    assert registry.get('channeling_active') is True
    actor.on_data(snap(602000, gap=True))
    assert values(registry) == dict.fromkeys(KEYS)
    actor.on_data(snap(603000))
    assert values(registry) == dict.fromkeys(KEYS)
    actor.on_data(snap(604000))
    assert registry.get('channeling_active') is False


@pytest.mark.parametrize('elapsed,kind', [(119999, None), (120000, 'STHT'),
    (599999, 'STHT'), (600000, 'LTHT'), (1799999, 'LTHT'), (1800000, 'STRONG_LTHT')])
def test_boundaries(elapsed, kind):
    registry = RegistryAdapter()
    actor = LTHTActor(registry, ID)
    actor.on_data(snap(1000))
    actor.on_data(snap(1000 + elapsed))
    stht, ltht = registry.get('stht_bid_levels'), registry.get('ltht_bid_levels')
    found = stht + ltht
    assert [entry['classification'] for entry in found] == ([kind] if kind else [])
    if found:
        assert found[0]['duration_s'] == elapsed / 1000


@pytest.mark.parametrize('failure', ['no_data', 'crossed', 'missing', 'duplicate', 'length', 'regression'])
def test_bad_books_clear_and_reseed(failure):
    registry = RegistryAdapter()
    actor = LTHTActor(registry, ID)
    actor.on_data(snap(1000))
    actor.on_data(snap(601000))
    assert registry.get('channeling_active') is True
    bad = snap(602000, no_data=failure == 'no_data')
    if failure == 'crossed':
        bad = snap(602000, bids={201: 5})
    elif failure == 'missing':
        bad = snap(602000, bids={})
    elif failure == 'duplicate':
        bad.bid_prices.append(100); bad.bid_qtys.append(5)
    elif failure == 'length':
        bad.bid_qtys.clear()
    elif failure == 'regression':
        bad = snap(600000)
    actor.on_data(bad)
    assert values(registry) == dict.fromkeys(KEYS)
    actor.on_data(snap(603000))
    assert values(registry) == dict.fromkeys(KEYS)
    actor.on_data(snap(604000))
    assert registry.get('channeling_active') is False


def test_ordering_and_one_sided_channel():
    registry = RegistryAdapter()
    actor = LTHTActor(registry, ID)
    bids = {100 + i: 1 for i in range(20)}
    asks = {200 + i: 1 for i in range(20)}
    bids.update({110: 10, 111: 10})
    asks.update({210: 10, 211: 10})
    actor.on_data(snap(1000, bids, asks))
    actor.on_data(snap(601000, bids, asks))
    assert [e['price'] for e in registry.get('ltht_bid_levels')] == [111, 110]
    assert [e['price'] for e in registry.get('ltht_ask_levels')] == [210, 211]
    assert registry.get('channeling_range') == 99
    actor.on_data(snap(602000, bids, {200: 1}))
    assert registry.get('channeling_active') is False
    assert [registry.get(k) for k in ('channeling_high', 'channeling_low', 'channeling_range')] == [None] * 3


@pytest.mark.parametrize('delay,first', [(1999, 3), (2000, 5)])
def test_returned_wall_observed_age(delay, first):
    registry = RegistryAdapter()
    actor = LTHTActor(registry, ID)
    actor.on_data(snap(1000))
    actor.on_data(snap(2000))
    actor.on_data(snap(3000, {100: 1}, {200: 1}))
    actor.on_data(snap(3000 + delay))
    actor.on_data(snap(3000 + delay + 120000))
    entry = registry.get('stht_bid_levels')[0]
    assert entry['first_seen'] == first
    assert entry['duration_s'] == (3000 + delay + 120000) / 1000 - first


def test_filter_stop_mocked_lifecycle_and_repeat():
    calls = []
    class Probe(LTHTActor):
        def subscribe_data(self, data_type, **kwargs):
            calls.append(('start', data_type.type, kwargs['instrument_id']))
        def unsubscribe_data(self, data_type, **kwargs):
            calls.append(('stop', data_type.type, kwargs['instrument_id']))
    def run():
        registry = RegistryAdapter()
        actor = Probe(registry, ID)
        actor.on_start()
        actor.on_data(snap(1000))
        actor.on_data(snap(601000))
        before = values(registry)
        actor.on_data(snap(602000, instrument=InstrumentId.from_str('ETHUSDT-PERP.BINANCE'), gap=True))
        assert values(registry) == before
        actor.on_stop()
        assert values(registry) == dict.fromkeys(KEYS)
        actor.on_data(snap(603000))
        assert values(registry) == dict.fromkeys(KEYS)
        return before
    assert run() == run()
    assert calls == [('start', RawL2Snapshot, ID), ('stop', RawL2Snapshot, ID)] * 2


def test_concrete_channel():
    registry = RegistryAdapter()
    actor = LTHTActor(registry, ID)
    actor.on_data(snap(1000))
    actor.on_data(snap(601000))
    bid = {'price': 100, 'qty': 5, 'duration_s': 600, 'classification': 'LTHT', 'first_seen': 1, 'peak_qty': 5}
    ask = {**bid, 'price': 200}
    assert values(registry) == {'ltht_bid_levels': [bid], 'ltht_ask_levels': [ask],
        'stht_bid_levels': [], 'stht_ask_levels': [], 'ltht_count_bid': 1, 'ltht_count_ask': 1,
        'ltht_nearest_bid': bid, 'ltht_nearest_ask': ask, 'channeling_active': True,
        'channeling_high': 200, 'channeling_low': 100, 'channeling_range': 100}
