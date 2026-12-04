"""FlowConfluence parity contract for the not-yet-implemented native slot.

flow_confluence_seed() marks all five timeframes warmed, with no writes.
flow_confluence_on_trade(ts_ns, price, size, is_buyer_maker) returns no writes;
The host reads the registry and emits the three ordered flat writes.
The actor is pure,
reads no trade/bar fields, consumes and publishes no Data objects, and has no
calendar timers. flow_confluence_state() returns the per-TF warmup flags.
The host must subscribe exactly like full Python on_start (including trades),
read the registry anew on every bar, and preserve the Python no-op callbacks.
"""
import pickle
from datetime import datetime, timezone

import pytest
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.base_accumulator_actor import TIMEFRAMES
from backend_nautilus.indicators.orderflow.flow_confluence_actor import FlowConfluenceActor
from backend_nautilus.native.engine_native import IndicatorEngine
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.native_parity_helpers import assert_writes_equal
from backend_nautilus.tests.test_footprint_live_boundary import START, bar, tick


KEYS = ('cvd_direction_1h', 'cvd_direction_4h', 'delta_dominance_15m',
        'value_area_state_4h', 'vwap_session_position',
        'absorption_active_15m', 'volume_15m_unusual')


class RecordingRegistry(RegistryAdapter):
    def __init__(self):
        super().__init__()
        self.events = []

    def set(self, key, value):
        super().set(key, value)
        self.events.append((key, value))


@pytest.mark.parametrize('name', ['level_rejection_on_bar', 'flow_confluence_on_bar'])
def test_cross_read_bar_getter_interfaces_are_not_exposed(name):
    assert not hasattr(IndicatorEngine(), name)


def pair():
    registry = RecordingRegistry()
    return FlowConfluenceActor(registry), registry, IndicatorEngine()


def inputs(registry):
    return {key: registry.get(key) for key in KEYS}


def close(actor, registry, engine, tf, ts):
    value = bar(ts // 1_000_000, tf)
    value.ts_event = ts
    registry.events.clear()
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    native_registry = RecordingRegistry()
    for key, item in inputs(registry).items():
        native_registry.set(key, item)
    native_registry.events.clear()
    host = NativeEngineActor(native_registry, slot='flow_confluence', engine=engine)
    actor.on_bar(value)
    host.on_bar(value)
    assert_writes_equal(native_registry.events, registry.events)


def outcome(fn):
    try:
        return ('ok', fn())
    except Exception as exc:
        return ('error', type(exc), str(exc))


def trade(actor, registry, engine, ns, price, size, seller=False):
    value = tick(ns // 1_000_000, price)
    value.ts_event = ns
    value.size = size
    value.aggressor_side = AggressorSide.SELLER if seller else AggressorSide.BUYER
    registry.events.clear()
    # The runner's bar-only route does not call the inherited typed Nautilus
    # callback (which rejects our synthetic SimpleNamespace tick).
    expected = ('ok', None)
    actual = outcome(lambda: engine.flow_confluence_on_trade(ns, price, size, seller))
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)


@pytest.mark.parametrize('tf', list(TIMEFRAMES))
@pytest.mark.parametrize('values,expected', [
    ({}, (0, 0, 'NEUTRAL')),
    (dict(cvd_direction_1h='RISING', cvd_direction_4h='RISING', delta_dominance_15m='BUYERS', value_area_state_4h='ABOVE_VA', vwap_session_position='ABOVE', absorption_active_15m=True), (5, 0, 'LONG')),
    (dict(cvd_direction_1h='FALLING', cvd_direction_4h='FALLING', delta_dominance_15m='SELLERS', value_area_state_4h='BELOW_VA', vwap_session_position='BELOW', volume_15m_unusual=True), (0, 5, 'SHORT')),
    (dict(cvd_direction_1h='RISING', cvd_direction_4h='RISING', delta_dominance_15m='SELLERS', absorption_active_15m=True), (1, 1, 'NEUTRAL')),
    (dict(delta_dominance_15m='BUYERS', absorption_active_15m=False, volume_15m_unusual=True), (1, 0, 'NEUTRAL')),
    (dict(delta_dominance_15m='BUYERS', value_area_state_4h='ABOVE_VA', absorption_active_15m=None, volume_15m_unusual=True), (3, 0, 'LONG')),
])
def test_bar_cross_reads_and_empty_periods(tf, values, expected):
    actor, registry, engine = pair()
    for key, value in values.items():
        registry.set(key, value)
    close(actor, registry, engine, tf, (START + TIMEFRAMES[tf] * 1000) * 1_000_000)
    assert [value for _, value in registry.events] == list(expected)


def test_full_on_start_seed_and_subscriptions(monkeypatch):
    actor, registry, engine = pair()
    calls = []
    monkeypatch.setattr(FlowConfluenceActor, 'subscribe_trade_ticks', lambda self, instrument: calls.append(('trade', instrument)))
    monkeypatch.setattr(FlowConfluenceActor, 'subscribe_bars', lambda self, bt: calls.append(('bar', bt)))
    actor.on_start()
    assert [kind for kind, _ in calls] == ['trade'] + ['bar'] * 5
    assert engine.flow_confluence_seed() == []
    assert_writes_equal(list(engine.flow_confluence_state().items()), list(actor._is_warmed_up.items()))
    assert registry.events == []


def test_ordered_trade_noop_and_throttle_boundaries():
    actor, registry, engine = pair()
    for i, offset in enumerate((0, 1, 249, 250, 251, 999, 1000, 1001, 2000)):
        trade(actor, registry, engine, (START + offset) * 1_000_000, 95000.0 + i, 0.25, bool(i % 2))
        assert registry.events == []
        close(actor, registry, engine, '5m', (START + offset) * 1_000_000)


@pytest.mark.parametrize('ns,price,size', [
    (0, 95000., 1.), (START * 1_000_000 + 1, float('nan'), 1.),
    (START * 1_000_000 + 1, float('inf'), 1.), (START * 1_000_000 + 1, -float('inf'), 1.),
    (START * 1_000_000 + 1, 95000., float('nan')), (START * 1_000_000 + 1, 95000., float('inf')),
    (START * 1_000_000 + 1, 95000., -float('inf')), (START * 1_000_000 + 1, -0.0, -0.0),
    (START * 1_000_000 + 1, 95000., 0.0),
])
def test_edge_trade_exception_or_writes(ns, price, size):
    actor, registry, engine = pair()
    trade(actor, registry, engine, ns, price, size)
    close(actor, registry, engine, '5m', ns)


@pytest.mark.parametrize('offset', [-1, -128, -500, -1000, 1])
def test_submicrosecond_midnight_is_ignored(offset):
    actor, registry, engine = pair()
    boundary = int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp()) * 1_000_000_000
    trade(actor, registry, engine, boundary + offset, 100., 1.)
    close(actor, registry, engine, '5m', boundary + offset)


def test_checkpoint_mid_window_and_resume():
    actor, registry, engine = pair()
    engine.flow_confluence_seed()
    trade(actor, registry, engine, START * 1_000_000, 100., 1.)
    registry.set('delta_dominance_15m', 'BUYERS')
    close(actor, registry, engine, '5m', (START + 300000) * 1_000_000)
    engine = pickle.loads(pickle.dumps(engine))
    for tf, seconds in TIMEFRAMES.items():
        registry.set('delta_dominance_15m', 'SELLERS')
        close(actor, registry, engine, tf, (START + seconds * 1000) * 1_000_000)


def test_rejects_malformed_checkpoint():
    engine = IndicatorEngine()
    engine.flow_confluence_seed()
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('flow_confluence')] = ()
    with pytest.raises(ValueError, match='invalid flow_confluence state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


def test_registry_read_can_reenter_shared_level_rejection_tick(tmp_path):
    from backend_nautilus.indicators.orderflow.level_rejection_actor import LevelRejectionActor
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    class ReentrantRegistry(RecordingRegistry):
        def get(self, key):
            if key == 'cvd_direction_1h' and not self.triggered:
                self.triggered = True
                self.actor.on_trade_tick(tick(1000, 100.))
            return super().get(key)

    left, right = ReentrantRegistry(), ReentrantRegistry()
    py_level = LevelRejectionActor(left, data_dir=tmp_path)
    native_level = NativeEngineActor(right, data_dir=tmp_path, slot='level_rejection')
    actor = FlowConfluenceActor(left)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='flow_confluence', engine=native_level._engine)
    for registry, instance in ((left, py_level), (right, native_level)):
        registry.actor = instance
        registry.triggered = False
    actor.on_bar(bar(2000, '5m'))
    assert len(left.events) == 39
    host.on_bar(bar(2000, '5m'))
    assert_writes_equal(right.events, left.events)


def test_host_interleaves_registry_reads_and_comparisons(tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    class Trigger(str):
        def __new__(cls, registry):
            obj = super().__new__(cls, 'RISING')
            obj.registry = registry
            return obj
        def __eq__(self, other):
            self.registry.set('delta_dominance_15m', 'BUYERS')
            return super().__eq__(other)
    left, right = RecordingRegistry(), RecordingRegistry()
    for registry in (left, right):
        registry.set('cvd_direction_1h', Trigger(registry))
        registry.set('cvd_direction_4h', 'RISING')
        registry.set('vwap_session_position', 'ABOVE')
        registry.events.clear()
    actor = FlowConfluenceActor(left)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='flow_confluence')
    actor.on_bar(bar(1000, '5m')); host.on_bar(bar(1000, '5m'))
    assert_writes_equal(right.events, left.events)
    assert left.events[-3:] == [('flow_confluence_long', 3), ('flow_confluence_short', 0), ('flow_confluence_signal', 'LONG')]


def test_host_lifecycle_cross_reads_and_resume(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    left, right = RecordingRegistry(), RecordingRegistry()
    actor = FlowConfluenceActor(left)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='flow_confluence', replay_start_ms=START)
    calls = []
    for cls in (FlowConfluenceActor, NativeEngineActor):
        monkeypatch.setattr(cls, 'subscribe_trade_ticks', lambda self, instrument: calls.append(('trade', instrument)))
        monkeypatch.setattr(cls, 'subscribe_bars', lambda self, bt: calls.append(('bar', bt)))
        monkeypatch.setattr(cls, 'publish_data', lambda self, *args: calls.append(('data', args)))
    actor.on_start()
    host.on_start()
    assert [kind for kind, _ in calls] == (['trade'] + ['bar'] * 5) * 2
    for i, tf in enumerate(TIMEFRAMES):
        for registry in (left, right):
            registry.set('delta_dominance_15m', 'BUYERS' if i % 2 else 'SELLERS')
            registry.set('value_area_state_4h', 'ABOVE_VA')
            registry.events.clear()
        b = bar(START + (i + 1) * 300000, tf)
        actor.on_bar(b)
        host.on_bar(b)
        assert_writes_equal(right.events, left.events)
        if i == 1:
            host._engine = pickle.loads(pickle.dumps(host._engine))
    assert not any(kind == 'data' for kind, _ in calls)
    assert actor._is_warmed_up == host._is_warmed_up
    assert not actor._enable_daily_reset
