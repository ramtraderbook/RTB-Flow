"""Flow EMA native parity contract (methods and host slot not yet implemented).

flow_ema_seed() initializes the cold actor: on_start has no warmup or writes.
flow_ema_on_trade(ts_event_ns, price, size, is_buyer_maker) and
flow_ema_on_bar(tf, ts_event_ns, ts_init_ns) return ordered writes; both are
no-ops because FlowEmaActor subscribes to neither ticks nor bars. The host
must not subscribe to them. flow_ema_on_data(tf, indicators, ts_event_ns,
ts_init_ns) consumes a DeltaSnapshot and returns ordered writes; unrelated Data
is ignored by the host. flow_ema_state() maps TFs to current EMA values.
There are no registry reads, published Data, throttles, or calendar timers.
Checkpoint restore preserves the continuous EMA across all calendar boundaries.
"""
import pickle
from datetime import datetime, timezone

import pytest
import numpy as np
from nautilus_trader.common.component import MessageBus, TestClock as Clock
from nautilus_trader.model.data import DataType
from nautilus_trader.model.identifiers import InstrumentId, TraderId
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.orderflow.delta import TIMEFRAMES
from backend_nautilus.indicators.orderflow.delta_actor import DeltaSnapshot
from backend_nautilus.indicators.orderflow.flow_ema_actor import FlowEmaActor
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.native.engine_native import IndicatorEngine
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.native_parity_helpers import assert_writes_equal
from backend_nautilus.tests.test_footprint_live_boundary import START, bar, tick

INSTRUMENT = InstrumentId.from_str('BTCUSDT-PERP.BINANCE')


class RecordingRegistry(RegistryAdapter):
    def __init__(self):
        super().__init__()
        self.events = []

    def set(self, key, value):
        super().set(key, value)
        self.events.append((key, value))


def pair():
    registry = RecordingRegistry()
    return FlowEmaActor(registry, INSTRUMENT), registry, IndicatorEngine()


def snapshot(tf, indicators, ns):
    return DeltaSnapshot(instrument_id=str(INSTRUMENT), timeframe=tf,
                         ts_event=ns, ts_init=ns + 17, indicators=indicators)


def deliver(actor, registry, engine, tf, indicators, ns):
    obj = snapshot(tf, indicators, ns)
    registry.events.clear()
    def outcome(fn):
        try:
            return ('ok', fn())
        except Exception as exc:
            return ('error', type(exc), str(exc))
    expected = outcome(lambda: actor.on_data(obj))
    actual = outcome(lambda: engine.flow_ema_on_data(tf, indicators, ns, ns + 17))
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)
    return expected


@pytest.mark.parametrize('tf', [None, 42, ('x',), ['x']])
@pytest.mark.parametrize('present', [False, True])
def test_non_string_timeframe_matches_actor(tf, present, tmp_path):
    right = RecordingRegistry()
    host = NativeEngineActor(right, data_dir=tmp_path, slot='flow_ema')
    indicators = {f'delta_{tf}': 1.0} if present else {}
    before = host._engine.__getstate__()
    with pytest.raises(TypeError):
        host.on_data(snapshot(tf, indicators, 1))
    assert host._engine.__getstate__() == before
    assert right.events == []


def test_timeframe_subclass_is_rejected_without_state_change(tmp_path):
    class ChangingFormat(str):
        def __new__(cls):
            value = super().__new__(cls, '5m')
            value.calls = 0
            return value

        def __format__(self, spec):
            self.calls += 1
            return 'alternate' if self.calls == 1 else '5m'

    right = RecordingRegistry()
    host = NativeEngineActor(right, data_dir=tmp_path, slot='flow_ema')
    indicators = {'delta_alternate': 1, 'delta_5m': 1}
    tf = ChangingFormat()
    before = host._engine.__getstate__()
    with pytest.raises(TypeError):
        host.on_data(snapshot(tf, indicators, 1))
    assert tf.calls == 0
    assert host._engine.__getstate__() == before
    assert right.events == []


def test_cold_state_and_start_seed():
    actor, registry, engine = pair()
    engine.flow_ema_seed()
    assert_writes_equal(list(engine.flow_ema_state().items()),
                        [(tf, actor._calc.get(tf)) for tf in TIMEFRAMES])
    assert registry.events == []


@pytest.mark.parametrize('tf', list(TIMEFRAMES))
def test_delta_events_and_missing_values(tf):
    actor, registry, engine = pair()
    engine.flow_ema_seed()
    for i, indicators in enumerate(({}, {f'delta_{tf}': None},
                                    {f'delta_{tf}': 3.0}, {f'delta_{tf}': -2.0},
                                    {f'delta_{tf}': 0.0}, {f'delta_{tf}': 7.0})):
        deliver(actor, registry, engine, tf, indicators, START * 1_000_000 + i)
    assert_writes_equal(list(engine.flow_ema_state().items()),
                        [(name, actor._calc.get(name)) for name in TIMEFRAMES])


class FloatSubclass(float):
    pass


@pytest.mark.parametrize('first', [7, True, 7.25])
@pytest.mark.parametrize('checkpoint', [False, True])
def test_first_value_type_and_later_recurrence(first, checkpoint, tmp_path):
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = FlowEmaActor(left, INSTRUMENT)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='flow_ema')
    for value in (first, 2.5, -1.25):
        obj = snapshot('5m', {'delta_5m': value}, 1)
        actor.on_data(obj)
        host.on_data(obj)
        expected = left.events[-1]
        actual = right.events[-1]
        assert actual[0] == expected[0]
        assert type(actual[1]) is type(expected[1])
        assert actual[1] == expected[1]
        state = host._engine.flow_ema_state()['5m']
        assert type(state) is type(actor._calc.get('5m'))
        assert state == actor._calc.get('5m')
        if checkpoint:
            host._engine = pickle.loads(pickle.dumps(host._engine))
            restored = host._engine.flow_ema_state()['5m']
            assert type(restored) is type(actor._calc.get('5m'))
            assert restored == actor._calc.get('5m')


def test_float_subclass_is_rejected_without_state_change(tmp_path):
    registry = RecordingRegistry()
    host = NativeEngineActor(registry, data_dir=tmp_path, slot='flow_ema')
    before = host._engine.__getstate__()
    with pytest.raises(TypeError):
        host.on_data(snapshot('5m', {'delta_5m': FloatSubclass(7.25)}, 1))
    assert host._engine.__getstate__() == before
    assert registry.events == []


def test_no_trade_or_bar_writes_even_at_throttle_boundaries():
    actor, registry, engine = pair()
    engine.flow_ema_seed()
    for offset in (0, 1, 249, 250, 999, 1000, 1001):
        ts = (START + offset) * 1_000_000 + 37
        assert_writes_equal(engine.flow_ema_on_trade(ts, 95000.0, 1.0, False), [])
    for tf, seconds in TIMEFRAMES.items():
        ns = (START + seconds * 1000) * 1_000_000
        assert_writes_equal(engine.flow_ema_on_bar(tf, ns, ns + 17), [])
    assert registry.events == []
    assert_writes_equal(list(engine.flow_ema_state().items()),
                        [(tf, actor._calc.get(tf)) for tf in TIMEFRAMES])


@pytest.mark.parametrize('value', [0.0, -0.0, float('nan'), float('inf'), -float('inf')])
def test_delta_edge_values(value):
    actor, registry, engine = pair()
    engine.flow_ema_seed()
    for i, delta in enumerate((value, 1.0, value)):
        deliver(actor, registry, engine, '5m', {'delta_5m': delta}, i)


@pytest.mark.parametrize('price,size', [(float('nan'), 1.0), (float('inf'), 1.0),
    (-float('inf'), 1.0), (1.0, float('nan')), (1.0, float('inf')),
    (1.0, -float('inf')), (1.0, 0.0), (-0.0, -0.0)])
def test_ignored_trade_edge_inputs(price, size):
    engine = IndicatorEngine()
    engine.flow_ema_seed()
    assert_writes_equal(engine.flow_ema_on_trade(0, price, size, False), [])


@pytest.mark.parametrize('date', ['2026-01-03', '2026-01-05', '2026-04-01'])
def test_checkpoint_continues_across_calendar_boundary(date):
    actor, registry, engine = pair()
    engine.flow_ema_seed()
    boundary = int(datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp()) * 1_000_000_000
    for ns, value in ((boundary - 1000, 12.0), (boundary - 1, -3.0)):
        deliver(actor, registry, engine, '5m', {'delta_5m': value}, ns)
    engine = pickle.loads(pickle.dumps(engine))
    for ns, value in ((boundary, 1.0), (boundary + 501, 4.0)):
        deliver(actor, registry, engine, '5m', {'delta_5m': value}, ns)
    assert_writes_equal(list(engine.flow_ema_state().items()),
                        [(tf, actor._calc.get(tf)) for tf in TIMEFRAMES])


def test_malformed_checkpoint_rejected():
    engine = IndicatorEngine()
    engine.flow_ema_seed()
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('flow_ema')] = ()
    with pytest.raises(ValueError, match='invalid flow_ema state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


def register(actor, name):
    clock = Clock()
    bus = MessageBus(trader_id=TraderId(name), clock=clock)
    actor.register_base(portfolio=TestComponentStubs.portfolio(), msgbus=bus,
                        cache=TestComponentStubs.cache(), clock=clock)
    return bus


def test_host_full_start_bus_delivery_and_resume(tmp_path):
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = FlowEmaActor(left, INSTRUMENT)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='flow_ema', replay_start_ms=START)
    buses = [register(actor, 'FLOW-EMA-PY'), register(host, 'FLOW-EMA-NATIVE')]
    actor.start()
    host.start()
    for obj, bus in zip((actor, host), buses):
        for tf in TIMEFRAMES:
            data_type = DataType(DeltaSnapshot, metadata={'tf': tf})
            assert bus.is_subscribed(f'data.{data_type.topic}', obj.handle_data)
    assert_writes_equal(right.events, left.events)
    for i, tf in enumerate(TIMEFRAMES):
        for n, value in enumerate((2.0, -1.0, 4.0)):
            obj = snapshot(tf, {f'delta_{tf}': value}, START * 1_000_000 + i * 10 + n)
            topic = f'data.{DataType(DeltaSnapshot, metadata={"tf": tf}).topic}'
            for bus in buses:
                bus.publish(topic, obj)
            assert_writes_equal(right.events, left.events)
        if i == 1:
            host._engine = pickle.loads(pickle.dumps(host._engine))
    # No calendar timers, direct ticks/bars, or unrelated data produce writes.
    before = list(left.events)
    actor.on_data(object())
    host.on_data(object())
    host.on_trade_tick(tick(START, 95000.0))
    for tf, seconds in TIMEFRAMES.items():
        host.on_bar(bar(START + seconds * 1000, tf))
    assert_writes_equal(left.events, before)
    assert_writes_equal(right.events, before)
