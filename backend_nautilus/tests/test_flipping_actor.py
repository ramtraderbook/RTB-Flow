import pytest
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.indicators.depth.flipping_actor import FlippingActor
from backend_nautilus.registry.adapter import RegistryAdapter

ID = InstrumentId.from_str('BTCUSDT-PERP.BINANCE')
KEYS = ('flipping_detected', 'flipping_last', 'flipping_count_30m',
        'flipping_to_support_count', 'flipping_to_resistance_count',
        'flipping_direction', 'flipping_zones')


def snapshot(seconds, bid, ask, *, gap=False, no_data=False, instrument=ID):
    return RawL2Snapshot(instrument_id=instrument, bid_prices=[bid], bid_qtys=[10.0],
                         ask_prices=[ask], ask_qtys=[10.0], gap=gap, no_data=no_data,
                         ts_event=int(seconds * 1e9), ts_init=int(seconds * 1e9))


def values(registry):
    return {k: registry.get(k) for k in KEYS}


def test_bid_to_ask_concrete_output():
    registry = RegistryAdapter()
    actor = FlippingActor(registry, ID)
    actor.on_data(snapshot(1, 100, 200))
    assert values(registry) == dict.fromkeys(KEYS)
    actor.on_data(snapshot(2, 50, 100))
    assert values(registry) == {
        'flipping_detected': True,
        'flipping_last': {'price': 100.0, 'old_side': 'bid', 'new_side': 'ask',
                          'old_qty': 10.0, 'new_qty': 10.0,
                          'flip_type': 'FLIP_TO_RESISTANCE', 'timestamp': 2.0},
        'flipping_count_30m': 1, 'flipping_to_support_count': 0,
        'flipping_to_resistance_count': 1, 'flipping_direction': 'BEARISH',
        'flipping_zones': [{'price': 100.0, 'flip_type': 'FLIP_TO_RESISTANCE', 'timestamp': 2.0}],
    }


def test_gap_clears_history_and_reseeds():
    registry = RegistryAdapter()
    actor = FlippingActor(registry, ID)
    actor.on_data(snapshot(1, 100, 200))
    actor.on_data(snapshot(2, 50, 100))
    assert registry.get('flipping_count_30m') == 1
    actor.on_data(snapshot(3, 50, 100, gap=True))
    assert values(registry) == dict.fromkeys(KEYS)
    actor.on_data(snapshot(4, 100, 200))
    assert values(registry) == dict.fromkeys(KEYS)
    actor.on_data(snapshot(5, 100, 200))
    assert registry.get('flipping_count_30m') == 0


def test_reverse_duplicate_and_windows():
    r = RegistryAdapter()
    a = FlippingActor(r, ID)
    for t, bid, ask in [(1, 100, 200), (2, 50, 100), (3, 100, 200),
                        (4, 50, 100)]:
        a.on_data(snapshot(t, bid, ask))
    assert r.get('flipping_count_30m') == 2
    assert r.get('flipping_to_support_count') == 1
    assert r.get('flipping_direction') == 'NEUTRAL'
    a.on_data(snapshot(62, 100, 200))
    a.on_data(snapshot(63, 50, 100))
    assert r.get('flipping_count_30m') == 4
    last = r.get('flipping_last')
    a.on_data(snapshot(363, 50, 100))
    assert r.get('flipping_detected') is True
    a.on_data(snapshot(363.001, 50, 100))
    assert r.get('flipping_detected') is False
    a.on_data(snapshot(1863, 50, 100))
    assert r.get('flipping_count_30m') == 2
    a.on_data(snapshot(1863.001, 50, 100))
    assert r.get('flipping_count_30m') == 0
    assert r.get('flipping_last') == last


@pytest.mark.parametrize('kind', ['no_data', 'crossed', 'duplicate', 'length', 'regressed', 'empty'])
def test_invalid_inputs_reset(kind):
    r = RegistryAdapter()
    a = FlippingActor(r, ID)
    a.on_data(snapshot(1, 100, 200))
    a.on_data(snapshot(2, 50, 100))
    assert r.get('flipping_count_30m') == 1
    bad = snapshot(3, 50, 100, no_data=kind == 'no_data')
    if kind == 'crossed':
        bad.bid_prices = [100]
    elif kind == 'duplicate':
        bad.bid_prices = [50, 50]
        bad.bid_qtys = [10, 10]
    elif kind == 'length':
        bad.bid_qtys = []
    elif kind == 'regressed':
        bad = snapshot(1, 50, 100)
    elif kind == 'empty':
        bad.bid_prices, bad.bid_qtys = [], []
    a.on_data(bad)
    assert values(r) == dict.fromkeys(KEYS)
    a.on_data(snapshot(4, 100, 200))
    assert values(r) == dict.fromkeys(KEYS)
    a.on_data(snapshot(5, 100, 200))
    assert r.get('flipping_count_30m') == 0


def test_association_foreign_and_repeatable():
    other = InstrumentId.from_str('ETHUSDT-PERP.BINANCE')
    def run():
        r = RegistryAdapter()
        a = FlippingActor(r, ID)
        a.on_data(snapshot(1, 125, 250))  # Python ties-to-even: 125 -> 100
        a.on_data(snapshot(2, 50, 124))
        before = values(r)
        a.on_data(snapshot(3, 50, 124, gap=True, instrument=other))
        assert values(r) == before
        return before
    assert run() == run()
    assert run()['flipping_last']['price'] == 100


@pytest.mark.parametrize('transition, resistance_count', [(30.1, 1), (30.101, 2)])
def test_strict_transition_and_duplicate_boundaries(transition, resistance_count):
    registry = RegistryAdapter()
    actor = FlippingActor(registry, ID)
    actor.on_data(snapshot(0.001, 100, 200))
    actor.on_data(snapshot(0.1, 50, 100))
    actor.on_data(snapshot(30, 100, 200))
    actor.on_data(snapshot(transition, 50, 100))
    assert registry.get('flipping_count_30m') == 2
    assert registry.get('flipping_to_resistance_count') == 1
    actor.on_data(snapshot(60.1, 50, 100))
    support = {'price': 100.0, 'old_side': 'ask', 'new_side': 'bid',
               'old_qty': 10.0, 'new_qty': 10.0,
               'flip_type': 'FLIP_TO_SUPPORT', 'timestamp': 30.0}
    resistance = {'price': 100.0, 'old_side': 'bid', 'new_side': 'ask',
                  'old_qty': 10.0, 'new_qty': 10.0,
                  'flip_type': 'FLIP_TO_RESISTANCE', 'timestamp': 60.1}
    zones = [{'price': 100.0, 'flip_type': 'FLIP_TO_RESISTANCE', 'timestamp': 0.1},
             {'price': 100.0, 'flip_type': 'FLIP_TO_SUPPORT', 'timestamp': 30.0}]
    if resistance_count == 2:
        zones.append({'price': 100.0, 'flip_type': 'FLIP_TO_RESISTANCE', 'timestamp': 60.1})
    assert values(registry) == {
        'flipping_detected': True,
        'flipping_last': resistance if resistance_count == 2 else support,
        'flipping_count_30m': 1 + resistance_count,
        'flipping_to_support_count': 1,
        'flipping_to_resistance_count': resistance_count,
        'flipping_direction': 'BEARISH' if resistance_count == 2 else 'NEUTRAL',
        'flipping_zones': zones,
    }


def test_history_cap_evicts_oldest_event():
    registry = RegistryAdapter()
    actor = FlippingActor(registry, ID)
    for i in range(201):
        price = 10000 + i * 100
        actor.on_data(snapshot(1 + i * 2, price, price + 1000000))
        actor.on_data(snapshot(2 + i * 2, price - 50, price))
    zones = [{'price': float(10000 + i * 100), 'flip_type': 'FLIP_TO_RESISTANCE',
              'timestamp': float(2 + i * 2)} for i in range(1, 201)]
    assert values(registry) == {
        'flipping_detected': True,
        'flipping_last': {'price': 30000.0, 'old_side': 'bid', 'new_side': 'ask',
                          'old_qty': 10.0, 'new_qty': 10.0,
                          'flip_type': 'FLIP_TO_RESISTANCE', 'timestamp': 402.0},
        'flipping_count_30m': 200,
        'flipping_to_support_count': 0,
        'flipping_to_resistance_count': 200,
        'flipping_direction': 'BEARISH',
        'flipping_zones': zones,
    }


def test_mocked_lifecycle():
    calls = []
    class Probe(FlippingActor):
        def subscribe_data(self, data_type, **kwargs):
            calls.append(('subscribe', data_type.type, kwargs['instrument_id']))
        def unsubscribe_data(self, data_type, **kwargs):
            calls.append(('unsubscribe', data_type.type, kwargs['instrument_id']))
    r = RegistryAdapter()
    a = Probe(r, ID)
    a.on_start()
    a.on_data(snapshot(1, 100, 200))
    a.on_data(snapshot(2, 50, 100))
    a.on_stop()
    assert calls == [('subscribe', RawL2Snapshot, ID), ('unsubscribe', RawL2Snapshot, ID)]
    assert values(r) == dict.fromkeys(KEYS)
