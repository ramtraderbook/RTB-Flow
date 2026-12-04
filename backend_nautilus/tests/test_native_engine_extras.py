"""Parity contract for the not-yet-implemented extras engine slot.

extras_seed() initializes the unseeded calculator (on_start only subscribes).
extras_on_trade(ts_event_ns, ts_init_ns, price, size, is_buyer_maker)
and extras_on_bar(tf, ts_event_ns, ts_init_ns) return ordered (key, value)
entries, with ('__data__', snapshot constructor kwargs) at publication.
extras_state() returns get_all_indicators(). There are no registry reads,
trade throttle, historical seed, or timers; VPIN publishes only when bucket
count increases. A UTC day change discards the incomplete VPIN bucket.
The host filters NATIVE-CLOSE trades and publishes the same DataType metadata.
"""
import pickle
from unittest.mock import patch

import pytest
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.orderflow.aggtrade_extras import TIMEFRAMES
from backend_nautilus.indicators.orderflow.aggtrade_extras_actor import (
    AggTradeOrderFlowExtrasActor, AggTradeOrderFlowExtrasSnapshot,
)
from backend_nautilus.native.engine_native import IndicatorEngine
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.native_parity_helpers import assert_writes_equal
from backend_nautilus.tests.test_footprint_live_boundary import START, bar, tick as _tick


def tick(*args, **kwargs):
    value = _tick(*args, **kwargs)
    value.ts_init = value.ts_event
    return value


class RecordingRegistry(RegistryAdapter):
    def __init__(self):
        super().__init__()
        self.events = []

    def set(self, key, value):
        super().set(key, value)
        self.events.append((key, value))


def pair():
    registry = RecordingRegistry()
    actor = AggTradeOrderFlowExtrasActor(registry)
    engine = IndicatorEngine()
    return actor, registry, engine


def capture(actor, registry, call):
    captured = []

    class Snapshot(AggTradeOrderFlowExtrasSnapshot):
        def __new__(cls, **kwargs):
            captured.append(kwargs.copy())
            return super().__new__(cls, **kwargs)

    actor.publish_data = lambda *_: registry.events.append(('__data__', captured[-1]))
    with patch('backend_nautilus.indicators.orderflow.aggtrade_extras_actor.AggTradeOrderFlowExtrasSnapshot', Snapshot):
        call()


def trade(actor, registry, engine, ts, price=95000.0, size=1.0, seller=False):
    value = tick(ts, price)
    value.size = size
    value.aggressor_side = AggressorSide.SELLER if seller else AggressorSide.BUYER
    registry.events.clear()
    capture(actor, registry, lambda: actor.on_trade_tick(value))
    assert_writes_equal(engine.extras_on_trade(value.ts_event, value.ts_init, price, size, seller), registry.events)


def close(actor, registry, engine, ts, tf):
    value = bar(ts, tf)
    registry.events.clear()
    capture(actor, registry, lambda: actor.on_bar(value))
    assert_writes_equal(engine.extras_on_bar(tf, value.ts_event, value.ts_init), registry.events)


def test_full_on_start_and_seed(monkeypatch):
    actor, registry, engine = pair()
    calls = []
    monkeypatch.setattr(actor, 'subscribe_trade_ticks', lambda instrument: calls.append(('trade', str(instrument))))
    monkeypatch.setattr(actor, 'subscribe_bars', lambda bt: calls.append(('bar', bt)))
    actor.on_start()
    assert calls[0][0] == 'trade'
    assert len(calls) == 1 + len(TIMEFRAMES)
    assert list(actor._bar_types) == list(TIMEFRAMES)
    assert registry.events == []
    engine.extras_seed()
    assert_writes_equal([('state', engine.extras_state())], [('state', actor._calc.get_all_indicators())])


def test_ordered_trade_publication_and_bucket_boundaries():
    actor, registry, engine = pair()
    engine.extras_seed()
    for i, size in enumerate([20., 29.999, .001, 125., 25., 0.]):
        trade(actor, registry, engine, START + i, 95000 + i * 10, size, bool(i % 2))
    # Reach both VPIN rolling and percentile warmups without any time throttle.
    for i in range(105):
        trade(actor, registry, engine, START + 10 + i, 95000 + (i % 5) * 10, 50., bool(i % 3))
    assert_writes_equal([('state', engine.extras_state())], [('state', actor._calc.get_all_indicators())])


@pytest.mark.parametrize('tf', list(TIMEFRAMES))
def test_bar_and_empty_period(tf):
    actor, registry, engine = pair()
    engine.extras_seed()
    close(actor, registry, engine, START + 1, tf)
    for i, (price, size, seller) in enumerate([(95000., 1., False), (95000., 2., True), (95010., 10., False), (95020., .1, True)]):
        trade(actor, registry, engine, START + 2 + i, price, size, seller)
    close(actor, registry, engine, START + TIMEFRAMES[tf] * 1000, tf)
    assert registry.events[-1][0] == '__data__'
    assert registry.events[-1][1]['source'] == tf
    close(actor, registry, engine, START + 2 * TIMEFRAMES[tf] * 1000, tf)


def test_checkpoint_mid_window_and_day_reset():
    actor, registry, engine = pair()
    engine.extras_seed()
    boundary = 86400000 * ((START // 86400000) + 1)
    trade(actor, registry, engine, boundary - 2, 95000., 75.)
    trade(actor, registry, engine, boundary - 1, 95010., 10., True)
    engine = pickle.loads(pickle.dumps(engine))
    trade(actor, registry, engine, boundary, 95020., 30.)
    trade(actor, registry, engine, boundary + 1, 95030., 20., True)
    for tf, seconds in TIMEFRAMES.items():
        close(actor, registry, engine, boundary + seconds * 1000, tf)
    assert_writes_equal([('state', engine.extras_state())], [('state', actor._calc.get_all_indicators())])


def test_malformed_checkpoint():
    engine = IndicatorEngine()
    engine.extras_seed()
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('extras')] = ()
    with pytest.raises(ValueError, match='invalid extras state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


@pytest.mark.parametrize('ts,price,size', [
    (0, 95000., 1.), (START + 1, float('nan'), 1.),
    (START + 1, float('inf'), 1.), (START + 1, -float('inf'), 1.),
    (START + 1, 95000., float('nan')), (START + 1, 95000., -float('inf')),
    (START + 1, 95000., 0.),
])
def test_edge_trade(ts, price, size):
    actor, registry, engine = pair()
    engine.extras_seed()
    value = tick(ts, price)
    value.size = size

    def outcome(call):
        try:
            return ('ok', call())
        except Exception as exc:
            return ('error', type(exc), str(exc))

    expected = outcome(lambda: capture(actor, registry, lambda: actor.on_trade_tick(value)))
    actual = outcome(lambda: engine.extras_on_trade(value.ts_event, value.ts_init, price, size, False))
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)
        close(actor, registry, engine, ts + 300000, '5m')


def test_positive_infinite_size_rejected():
    engine = IndicatorEngine()
    engine.extras_seed()
    for price in (90., 110., 120.):
        engine.extras_on_trade(START * 1_000_000, START * 1_000_000, price, 1., False)
    before = engine.__getstate__()
    with pytest.raises(ValueError, match='positive infinite trade size'):
        engine.extras_on_trade((START + 86400000) * 1_000_000, START * 1_000_000, 100., float('inf'), False)
    assert engine.__getstate__() == before


def test_nan_price_keeps_first_nearest_zone_after_rejection():
    actor, registry, engine = pair()
    for i, (price, size) in enumerate(((10., 1.), (20., 1.), (30., 1.), (100., 10.), (50., 5.))):
        trade(actor, registry, engine, START + i, price, size)
    value = tick(START + 6, float('nan'))
    with pytest.raises(ValueError, match='cannot convert float NaN to integer'):
        actor.on_trade_tick(value)
    with pytest.raises(ValueError, match='cannot convert float NaN to integer'):
        engine.extras_on_trade(value.ts_event, value.ts_init, float('nan'), 1., False)
    close(actor, registry, engine, START + 300000, '5m')
    assert registry.get('poi_nearest_buy_5m') == 100.


def test_negative_zero_auction_price_matches_python_bits():
    import math
    actor, registry, engine = pair()
    trade(actor, registry, engine, START, -0.0, 1.0)
    trade(actor, registry, engine, START + 1, -0.0, 1.0, True)
    close(actor, registry, engine, START + 300000, '5m')
    assert math.copysign(1.0, engine.extras_state()['unfinished_auction_low_price_5m']) == 1.0


def test_host_lifecycle_and_publication(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    left, right = RecordingRegistry(), RecordingRegistry()
    actor = AggTradeOrderFlowExtrasActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='extras', replay_start_ms=START)
    for obj in (actor, host):
        monkeypatch.setattr(obj, 'subscribe_trade_ticks', lambda *_: None)
        monkeypatch.setattr(obj, 'subscribe_bars', lambda *_: None)
    captured = {}
    class Snapshot(AggTradeOrderFlowExtrasSnapshot):
        def __new__(cls, **kwargs):
            obj = super().__new__(cls, **kwargs)
            captured[id(obj)] = kwargs.copy()
            return obj
    monkeypatch.setattr('backend_nautilus.indicators.orderflow.aggtrade_extras_actor.AggTradeOrderFlowExtrasSnapshot', Snapshot)
    monkeypatch.setattr('backend_nautilus.indicators.native_engine_actor.AggTradeOrderFlowExtrasSnapshot', Snapshot)
    def publish(registry):
        def record(data_type, snapshot):
            assert data_type.metadata == {'source': snapshot.source}
            registry.events.append(('__data__', captured[id(snapshot)]))
        return record
    monkeypatch.setattr(actor, 'publish_data', publish(left))
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda self, dt, snap: publish(right)(dt, snap))
    actor.on_start()
    host.on_start()
    for obj in (actor, host):
        value = tick(START + 1, 95000.)
        value.size = 50.
        obj.on_trade_tick(value)
        obj.on_bar(bar(START + 300000, '5m'))
    assert_writes_equal(right.events, left.events)
    host._engine = pickle.loads(pickle.dumps(host._engine))
    # Restart subscribes again but must not reset the restored partial bucket.
    host.on_start()
    for obj in (actor, host):
        ignored = tick(START + 300000, 95010.)
        ignored.trade_id = 'NATIVE-CLOSE-test'
        obj.on_trade_tick(ignored)
    for obj in (actor, host):
        obj.on_trade_tick(tick(START + 300001, 95010.))
        obj.on_bar(bar(START + 600000, '5m'))
    assert_writes_equal(right.events, left.events)
