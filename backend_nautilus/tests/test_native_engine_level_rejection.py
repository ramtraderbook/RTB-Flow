"""Level rejection native parity contract, before the native slot exists.

level_rejection_seed() initializes the tick-driven calculator (no historical
warmup). level_rejection_on_trade(ts_event_ns, price, size, is_buyer_maker)
returns ordered writes; nanoseconds are required for Python's float throttle.
The host performs phased bar reads and updates. level_rejection_state()
returns get_indicators(). This actor consumes and publishes no Data objects and
has no calendar timers. The host performs the same full on_start lifecycle.
"""
import pickle
from datetime import datetime, timezone

import pytest

from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.base_accumulator_actor import TIMEFRAMES
from backend_nautilus.indicators.orderflow.level_rejection_actor import LevelRejectionActor
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.native.engine_native import IndicatorEngine
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.native_parity_helpers import assert_writes_equal
from backend_nautilus.tests.test_footprint_live_boundary import START, bar, tick


class RecordingRegistry(RegistryAdapter):
    def __init__(self):
        super().__init__()
        self.events = []

    def set(self, key, value):
        super().set(key, value)
        self.events.append((key, value))


def pair():
    registry = RecordingRegistry()
    actor = LevelRejectionActor(registry)
    engine = IndicatorEngine()
    engine.level_rejection_seed()
    return actor, registry, engine


def outcome(call):
    try:
        return ('ok', call())
    except Exception as exc:
        return ('error', type(exc), str(exc))


def trade(actor, registry, engine, ns, price=100.0, size=1.0, seller=False):
    value = tick(ns // 1_000_000, price)
    value.ts_event = ns
    value.size = size
    value.aggressor_side = AggressorSide.SELLER if seller else AggressorSide.BUYER
    registry.events.clear()
    expected = outcome(lambda: actor.on_trade_tick(value))
    actual = outcome(lambda: engine.level_rejection_on_trade(ns, price, size, seller))
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)


def close(actor, registry, engine, ts, tf, values=None):
    values = values or {}
    for key, value in values.items():
        registry.set(key, value)
    registry.events.clear()
    b = bar(ts, tf)
    keys = [f'footprint_{kind}_{tf}' for kind in ('vpoc', 'vah', 'val')]
    keys += [f'naked_vpoc_nearest_{side}_{tf}' for side in ('above', 'below')]
    keys.append('vwap_session')
    inputs = {key: registry.get(key) for key in keys}
    native_registry = RecordingRegistry()
    for key, value in inputs.items():
        native_registry.set(key, value)
    native_registry.events.clear()
    host = NativeEngineActor(native_registry, slot='level_rejection', engine=engine)
    expected = outcome(lambda: actor.on_bar(b))
    actual = outcome(lambda: host.on_bar(b))
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(native_registry.events, registry.events)


def test_order_throttle_rejection_timeout_and_ttl():
    actor, registry, engine = pair()
    close(actor, registry, engine, START, '1h', {'footprint_vpoc_1h': 100.0})
    base = START * 1_000_000
    for offset, price, size in [(0, 100.0, 1.0), (1, 100.0, 15.0),
                                (249_999_999, 100.0, 15.0), (250_000_000, 100.0, 1.0),
                                (251_000_000, 100.0, 1.0), (46_000_000_000, 100.0, 1.0),
                                (167_000_000_000, 110.0, 1.0)]:
        trade(actor, registry, engine, base + offset, price, size)
    assert_writes_equal([('state', engine.level_rejection_state())],
                        [('state', actor._calc.get_indicators())])


@pytest.mark.parametrize('tf', list(TIMEFRAMES))
def test_empty_and_populated_bars(tf):
    actor, registry, engine = pair()
    close(actor, registry, engine, START, tf)
    trade(actor, registry, engine, START * 1_000_000, 100.0)
    close(actor, registry, engine, START + 300000, tf, {
        f'footprint_vpoc_{tf}': 100.0, f'footprint_vah_{tf}': 101.0,
        f'footprint_val_{tf}': 99.0, f'naked_vpoc_nearest_above_{tf}': 102.0,
        f'naked_vpoc_nearest_below_{tf}': 98.0, 'vwap_session': 100.5})
    assert_writes_equal([('state', engine.level_rejection_state())],
                        [('state', actor._calc.get_indicators())])


def test_reference_replacement_and_empty_reads_preserve_existing():
    actor, registry, engine = pair()
    trade(actor, registry, engine, START * 1_000_000, 99.0)
    close(actor, registry, engine, START + 1000, '1h', {'footprint_vpoc_1h': 100.0, 'vwap_session': 99.0})
    close(actor, registry, engine, START + 1000, '4h', {'footprint_vpoc_4h': 99.0, 'vwap_session': 99.0})
    close(actor, registry, engine, START + 2000, '1h', {'footprint_vpoc_1h': None, 'vwap_session': None})
    trade(actor, registry, engine, (START + 3000) * 1_000_000, 99.0, 35.0)


def test_checkpoint_mid_window_and_resume():
    actor, registry, engine = pair()
    close(actor, registry, engine, START, '1h', {'footprint_vpoc_1h': 100.0})
    trade(actor, registry, engine, START * 1_000_000, 100.0)
    trade(actor, registry, engine, (START + 100) * 1_000_000, 100.0, 15.0)
    engine = pickle.loads(pickle.dumps(engine))
    trade(actor, registry, engine, (START + 250) * 1_000_000, 100.0, 16.0)
    for tf in TIMEFRAMES:
        close(actor, registry, engine, START + 300000, tf)


def test_rejects_malformed_checkpoint():
    engine = IndicatorEngine()
    engine.level_rejection_seed()
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('level_rejection')] = ()
    with pytest.raises(ValueError, match='invalid level_rejection state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


@pytest.mark.parametrize('ns,price,size', [
    (0, 100.0, 1.0), (START * 1_000_000 + 1, float('nan'), 1.0),
    (START * 1_000_000 + 1, float('inf'), 1.0), (START * 1_000_000 + 1, -float('inf'), 1.0),
    (START * 1_000_000 + 1, 100.0, float('nan')), (START * 1_000_000 + 1, 100.0, float('inf')),
    (START * 1_000_000 + 1, 100.0, -float('inf')), (START * 1_000_000 + 1, 100.0, 0.0),
    (START * 1_000_000 + 1, -0.0, -0.0),
])
def test_edge_trades(ns, price, size):
    actor, registry, engine = pair()
    trade(actor, registry, engine, ns, price, size)
    close(actor, registry, engine, ns // 1_000_000 + 300000, '5m')


@pytest.mark.parametrize('offset', [-1000, -501, -500, -128, -1, 0, 1])
def test_midnight_submicrosecond_resume(offset):
    actor, registry, engine = pair()
    boundary = int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp()) * 1_000_000_000
    close(actor, registry, engine, boundary // 1_000_000 - 2000, '1h', {'footprint_vpoc_1h': 100.0})
    trade(actor, registry, engine, boundary - 2_000_000_000, 100.0)
    engine = pickle.loads(pickle.dumps(engine))
    trade(actor, registry, engine, boundary + offset, 100.0, 31.0)
    close(actor, registry, engine, boundary // 1_000_000, '4h')


def test_host_full_lifecycle_and_ordered_writes(monkeypatch, tmp_path):
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = LevelRejectionActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='level_rejection')
    calls = []
    for obj in (actor, host):
        for name in ('_setup_bar_types', '_subscribe_all'):
            monkeypatch.setattr(obj, name, lambda name=name: calls.append(name))
        obj.on_start()
    assert calls == ['_setup_bar_types', '_subscribe_all'] * 2
    assert all(actor._is_warmed_up.values())
    for registry in (left, right):
        registry.set('footprint_vpoc_1h', 100.0)
        registry.set('vwap_session', 101.0)
        registry.events.clear()
    for obj in (actor, host):
        obj.on_bar(bar(START, '1h'))
    for i, size in enumerate((1.0, 15.0, 16.0)):
        value = tick(START + i * 250, 100.0)
        value.size = size
        actor.on_trade_tick(value)
        host.on_trade_tick(value)
    host._engine = pickle.loads(pickle.dumps(host._engine))
    for tf in TIMEFRAMES:
        value = bar(START + 300000, tf)
        actor.on_bar(value)
        host.on_bar(value)
    assert_writes_equal(right.events, left.events)


def test_registry_read_can_reenter_level_rejection_tick(tmp_path):
    class ReentrantRegistry(RecordingRegistry):
        def get(self, key):
            if key == 'footprint_vpoc_1h' and not self.triggered:
                self.triggered = True
                self.actor.on_trade_tick(tick(1000, 100.))
            return super().get(key)

    left, right = ReentrantRegistry(), ReentrantRegistry()
    actor = LevelRejectionActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='level_rejection')
    for registry, instance in ((left, actor), (right, host)):
        registry.actor = instance
        registry.triggered = False
        registry.set('footprint_vpoc_1h', 100.)
        registry.events.clear()
    actor.on_bar(bar(2000, '1h'))
    assert len(left.events) == 72
    host.on_bar(bar(2000, '1h'))
    assert_writes_equal(right.events, left.events)


def test_vwap_getter_reentrant_tick_sees_installed_levels(tmp_path):
    class ReentrantRegistry(RecordingRegistry):
        def get(self, key):
            if key == 'vwap_session' and not self.triggered:
                self.triggered = True
                self.actor.on_trade_tick(tick(1000, 100.))
            return super().get(key)

    left, right = ReentrantRegistry(), ReentrantRegistry()
    actor = LevelRejectionActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='level_rejection')
    for registry, instance in ((left, actor), (right, host)):
        registry.actor = instance
        registry.triggered = False
        registry.set('footprint_vpoc_1h', 100.)
        registry.events.clear()
    actor.on_bar(bar(2000, '1h'))
    assert dict(left.events)['level_rejection_watching'] is True
    host.on_bar(bar(2000, '1h'))
    assert_writes_equal(right.events, left.events)


def test_raising_vwap_getter_preserves_installed_footprint_levels(tmp_path):
    class RaisingRegistry(RecordingRegistry):
        def get(self, key):
            if key == 'vwap_session':
                raise ValueError('vwap read failed')
            return super().get(key)
    left, right = RaisingRegistry(), RaisingRegistry()
    actor = LevelRejectionActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='level_rejection')
    for registry in (left, right):
        registry.set('footprint_vpoc_1h', 100.)
        registry.events.clear()
    for instance in (actor, host):
        with pytest.raises(ValueError, match='vwap read failed'):
            instance.on_bar(bar(1000, '1h'))
    assert left.events == right.events == []
    value = tick(2000, 100.)
    actor.on_trade_tick(value); host.on_trade_tick(value)
    assert_writes_equal(right.events, left.events)
    assert dict(left.events)['level_rejection_watching'] is True


def test_restore_rejects_simultaneous_confirmations():
    engine = IndicatorEngine()
    state = list(pickle.loads(engine.__getstate__()))
    index = engine.checkpoint_slot_names().index('level_rejection')
    slot = list(state[index])
    slot[2] = (True, True, 100., 'VWAP', 1.)
    state[index] = tuple(slot)
    with pytest.raises(ValueError, match='invalid level_rejection state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))
