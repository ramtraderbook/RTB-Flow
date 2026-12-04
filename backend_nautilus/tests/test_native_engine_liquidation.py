"""LiquidationActor native parity contract, before the slot exists.

liquidation_seed(events) mirrors seed_events; liquidation_inject_live(event)
mirrors inject_liquidation_live. liquidation_on_trade(ts_event_ns, due_events)
and liquidation_on_bar(tf, ts_event_ns, open, close, due_events) consume the
passively loaded events due at that timestamp before publishing/closing.
The host owns the file cursor and supplies those events outside the engine
borrow. liquidation_state() mirrors _get_current_indicators(). There are no
timers, external registry reads, klines or published Data. on_start subscribes
to trades and all five bars and publishes 145 None values before restore.
"""
import pickle
from datetime import datetime, timezone

import pytest
from nautilus_trader.model.data import Bar
from nautilus_trader.model.objects import Price, Quantity

from backend_nautilus.indicators.orderflow.liquidations_actor import LiquidationActor
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.native.engine_native import IndicatorEngine
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.native_parity_helpers import assert_writes_equal
from backend_nautilus.tests.test_footprint_live_boundary import START, bar, tick


TFS = ('5m', '15m', '1h', '4h', '1D')


class RecordingRegistry(RegistryAdapter):
    def __init__(self):
        super().__init__()
        self.events = []

    def set(self, key, value):
        super().set(key, value)
        self.events.append((key, value))


def event(ts, price=100.0, quantity=2.0, side='SELL'):
    return dict(timestamp=ts, price=price, quantity=quantity, side=side)


def outcome(call):
    try:
        return ('ok', call())
    except Exception as exc:
        return ('error', type(exc), str(exc))


def compare(registry, python_call, native_call):
    registry.events.clear()
    expected = outcome(python_call)
    actual = outcome(native_call)
    assert actual[0] == expected[0], (expected, actual)
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert_writes_equal(actual[1], registry.events)


def pair(tmp_path):
    registry = RecordingRegistry()
    return LiquidationActor(registry, data_dir=tmp_path), registry, IndicatorEngine()


def seed(actor, registry, engine, events):
    compare(registry, lambda: actor.seed_events(events), lambda: engine.liquidation_seed(events))


def trade(actor, registry, engine, ns, price=100.0, size=1.0):
    value = tick(ns // 1_000_000, price)
    value.ts_event = ns
    value.size = size
    due = []
    idx = actor._next_idx
    while idx < len(actor._events) and actor._events[idx]['timestamp'] <= ns // 1_000_000:
        due.append(actor._events[idx]); idx += 1
    compare(registry, lambda: actor.on_trade_tick(value),
            lambda: engine.liquidation_on_trade(ns, due))


def close(actor, registry, engine, ns, tf, empty=False):
    value = bar(ns // 1_000_000, tf)
    if empty:
        p = Price.from_str('100')
        value = Bar(value.bar_type, p, p, p, p, Quantity.from_str('0'), ns, ns)
    else:
        value.ts_event = ns
    due = []
    idx = actor._next_idx
    while idx < len(actor._events) and actor._events[idx]['timestamp'] <= ns // 1_000_000:
        due.append(actor._events[idx]); idx += 1
    compare(registry, lambda: actor.on_bar(value),
            lambda: engine.liquidation_on_bar(tf, ns, float(value.open), float(value.close), due))


def test_seed_trade_throttle_and_passive_feed(tmp_path):
    actor, registry, engine = pair(tmp_path)
    seed(actor, registry, engine, [])
    assert len(registry.events) == 145
    actor._events = [event(START + 100), event(START + 249, side='BUY'), event(START + 500)]
    for offset in (0, 100, 249, 250, 499, 500, 501, 750):
        trade(actor, registry, engine, (START + offset) * 1_000_000)
    seed(actor, registry, engine, [event(START + 1000)])
    seed(actor, registry, engine, [])
    assert_writes_equal([('state', engine.liquidation_state())], [('state', actor._get_current_indicators())])


@pytest.mark.parametrize('tf', TFS)
def test_bar_boundary_drain_and_empty_bar(tmp_path, tf):
    actor, registry, engine = pair(tmp_path)
    seed(actor, registry, engine, [])
    actor._events = [event(START + 300000)]
    close(actor, registry, engine, (START + 300000) * 1_000_000, tf, empty=True)
    trade(actor, registry, engine, (START + 300100) * 1_000_000)
    close(actor, registry, engine, (START + 600000) * 1_000_000, tf)


def test_live_injection_checkpoint_and_resume(tmp_path):
    actor, registry, engine = pair(tmp_path)
    seed(actor, registry, engine, [])
    for ev in (event(START), event(START + 1000, side='BUY')):
        compare(registry, lambda: actor.inject_liquidation_live(ev),
                lambda: engine.liquidation_inject_live(ev))
    trade(actor, registry, engine, START * 1_000_000)
    before = engine.liquidation_state()
    engine = pickle.loads(pickle.dumps(engine))
    assert_writes_equal([('state', engine.liquidation_state())], [('state', before)])
    for tf in TFS:
        close(actor, registry, engine, (START + 3600000) * 1_000_000, tf)
    trade(actor, registry, engine, (START + 3600250) * 1_000_000)


def test_malformed_checkpoint_by_slot_name():
    engine = IndicatorEngine()
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('liquidation')] = ()
    with pytest.raises(ValueError, match='invalid liquidation state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


@pytest.mark.parametrize('ns,price,size', [
    (0, 100.0, 1.0), (2**64 - 1, 100.0, 1.0),
    (START * 1_000_000, float('nan'), 1.0),
    (START * 1_000_000, float('inf'), 1.0),
    (START * 1_000_000, -float('inf'), 1.0),
    (START * 1_000_000, 100.0, float('nan')),
    (START * 1_000_000, 100.0, float('inf')),
    (START * 1_000_000, 100.0, -float('inf')),
    (START * 1_000_000, 100.0, 0.0),
    (START * 1_000_000, -0.0, -0.0),
])
def test_trade_edges(tmp_path, ns, price, size):
    actor, registry, engine = pair(tmp_path)
    seed(actor, registry, engine, [event(START)])
    trade(actor, registry, engine, ns, price, size)


@pytest.mark.parametrize('offset', [-1000, -501, -500, -128, -1, 1, 999])
def test_submicrosecond_midnight(tmp_path, offset):
    actor, registry, engine = pair(tmp_path)
    seed(actor, registry, engine, [event(START)])
    ns = int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp()) * 1_000_000_000 + offset
    trade(actor, registry, engine, ns)
    close(actor, registry, engine, ns, '1D')


@pytest.mark.parametrize('value', [float('nan'), float('inf'), -float('inf'), 0.0, -0.0])
@pytest.mark.parametrize('field', ['price', 'quantity'])
def test_external_event_edges(tmp_path, value, field):
    actor, registry, engine = pair(tmp_path)
    ev = event(START)
    ev[field] = value
    seed(actor, registry, engine, [ev])
    trade(actor, registry, engine, START * 1_000_000)


def test_host_start_pre_restore_and_resume(monkeypatch, tmp_path):
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = LiquidationActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='liquidation')
    calls, published = [], []
    for cls in (LiquidationActor, NativeEngineActor):
        monkeypatch.setattr(cls, 'subscribe_trade_ticks', lambda self, x: calls.append(('trade', x)))
        monkeypatch.setattr(cls, 'subscribe_bars', lambda self, x: calls.append(('bar', x)))
        monkeypatch.setattr(cls, 'publish_data', lambda self, *x: published.append(x))
    actor.on_start(); host.on_start()
    assert [kind for kind, _ in calls] == ['trade'] + ['bar'] * 5 + ['trade'] + ['bar'] * 5
    assert len(left.events) == 145
    assert_writes_equal(right.events, left.events)
    actor.seed_events([event(START)]); host.seed_events([event(START)])
    for offset in (0, 249, 250, 500):
        value = tick(START + offset, 100)
        actor.on_trade_tick(value); host.on_trade_tick(value)
        assert_writes_equal(right.events, left.events)
    checkpoint = pickle.dumps(host._engine)
    resumed_registry = RecordingRegistry()
    resumed = NativeEngineActor(resumed_registry, data_dir=tmp_path, slot='liquidation')
    resumed.on_start()
    assert_writes_equal(resumed_registry.events, left.events[:145])
    resumed._engine = pickle.loads(checkpoint)
    resumed_registry.events.clear(); left.events.clear()
    for tf in TFS:
        value = bar(START + 3600000, tf)
        actor.on_bar(value); resumed.on_bar(value)
        assert_writes_equal(resumed_registry.events, left.events)
    assert published == []
