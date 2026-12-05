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
import struct
from types import SimpleNamespace
from datetime import datetime, timezone

import pandas as pd
import pytest
from nautilus_trader.model.data import Bar
from nautilus_trader.model.objects import Price, Quantity

from backend_nautilus.indicators.orderflow.liquidations_actor import LiquidationActor
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor, _liquidation_event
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
    compare(registry, lambda: actor.seed_events(events), lambda: engine.liquidation_seed([_liquidation_event(ev) for ev in events])[0])


def trade(actor, registry, engine, ns, price=100.0, size=1.0):
    value = tick(ns // 1_000_000, price)
    value.ts_event = ns
    value.size = size
    due = []
    idx = actor._next_idx
    while idx < len(actor._events) and actor._events[idx]['timestamp'] <= ns // 1_000_000:
        due.append(actor._events[idx]); idx += 1
    compare(registry, lambda: actor.on_trade_tick(value),
            lambda: engine.liquidation_on_trade(ns, [_liquidation_event(ev) for ev in due])[0])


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
            lambda: engine.liquidation_on_bar(tf, ns, float(value.open), float(value.close), [_liquidation_event(ev) for ev in due])[0])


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
                lambda: engine.liquidation_inject_live(_liquidation_event(ev))[0])
    trade(actor, registry, engine, START * 1_000_000)
    before = engine.liquidation_state()
    engine = pickle.loads(pickle.dumps(engine))
    assert_writes_equal([('state', engine.liquidation_state())], [('state', before)])
    for tf in TFS:
        close(actor, registry, engine, (START + 3600000) * 1_000_000, tf)
    trade(actor, registry, engine, (START + 3600250) * 1_000_000)


@pytest.mark.parametrize('bad', [True, object(), {'price': True}, {'quantity': object()}])
def test_out_of_domain_event_does_not_mutate_engine(bad):
    engine = IndicatorEngine()
    before = engine.__getstate__()
    with pytest.raises(TypeError):
        engine.liquidation_inject_live(_liquidation_event(bad))
    assert engine.__getstate__() == before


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
        value.open = value.close
        actor.on_bar(value); resumed.on_bar(value)
        assert_writes_equal(resumed_registry.events, left.events)
    assert published == []


def recorded_file(root, rows):
    directory = root / 'btcusdt' / 'liquidations'
    directory.mkdir(parents=True, exist_ok=True)
    day = datetime.fromtimestamp(START / 1000, timezone.utc).date().isoformat()
    path = directory / (day + '.parquet')
    pd.DataFrame(rows).to_parquet(path, index=False)
    return path


def start_pair(monkeypatch, root):
    for cls in (LiquidationActor, NativeEngineActor):
        monkeypatch.setattr(cls, 'subscribe_trade_ticks', lambda *_: None)
        monkeypatch.setattr(cls, 'subscribe_bars', lambda *_: None)
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = LiquidationActor(left, data_dir=root, replay_start_ms=START)
    host = NativeEngineActor(right, data_dir=root, slot='liquidation', replay_start_ms=START)
    actor.on_start()
    host.on_start()
    assert_writes_equal(right.events, left.events)
    assert len(left.events) == 145
    return actor, host, left, right


def host_call(actor, host, left, right, value, is_bar=False):
    left.events.clear(); right.events.clear()
    method = 'on_bar' if is_bar else 'on_trade_tick'
    expected = outcome(lambda: getattr(actor, method)(value))
    actual = outcome(lambda: getattr(host, method)(value))
    assert actual == expected
    assert_writes_equal(right.events, left.events)
    return expected


def test_host_current_confidence_uses_current_period(monkeypatch, tmp_path):
    actor, host, left, right = start_pair(monkeypatch, tmp_path)

    def apply(method, value):
        left.events.clear(); right.events.clear()
        getattr(actor, method)(value); getattr(host, method)(value)
        assert len(left.events) == len(right.events) == 145
        assert_writes_equal(right.events, left.events)

    apply('seed_events', [event(START, 95000, 2, 'SELL')])
    value = bar(START + 300000, '5m')
    value.open = Price.from_str('94900')
    apply('on_bar', value)
    apply('inject_liquidation_live', event(START + 301000, 95100, 3, 'BUY'))
    values = dict(right.events)
    assert values['liq_confidence_score_5m'] == 0.0
    recent = values['liq_recent_list']
    assert recent[-1]['confidence_score'] == 36.3
    assert recent[-1]['summary_total_count'] == 2
    assert recent[-1]['summary_total_value_usd'] == 475300.0


def test_host_real_recorded_files_are_passive_and_filtered(monkeypatch, tmp_path):
    recorded_file(tmp_path, [event(START + 1000, side='BUY'), event(START - 1),
                             event(START + 100), event(START + 250)])
    actor, host, left, right = start_pair(monkeypatch, tmp_path)
    assert [row['timestamp'] for row in actor._events] == [START + 100, START + 250, START + 1000]
    for offset in (0, 99, 100, 249, 250, 999):
        assert host_call(actor, host, left, right, tick(START + offset, 100.0)) == ('ok', None)
        if offset < 100:
            assert left.events == []
    value = bar(START + 1000, '5m')
    value.open = value.close
    assert host_call(actor, host, left, right, value, True) == ('ok', None)
    assert left.events
    assert actor._next_idx == 3


@pytest.mark.parametrize('kind', ['missing', 'corrupt'])
def test_host_missing_or_corrupt_recorded_file(monkeypatch, tmp_path, kind):
    if kind == 'corrupt':
        path = recorded_file(tmp_path, [event(START)])
        path.write_bytes(b'not a parquet file')
    actor, host, left, right = start_pair(monkeypatch, tmp_path)
    assert actor._events == []
    assert host_call(actor, host, left, right, tick(START, 100.0)) == ('ok', None)
    assert left.events == []


@pytest.mark.parametrize('use_bar', [False, True])
def test_host_malformed_recorded_row_fails_at_drain(monkeypatch, tmp_path, use_bar):
    good = event(START, price='100.0')
    bad = event(START + 1000, price='bad future value')
    recorded_file(tmp_path, [good, bad])
    actor, host, left, right = start_pair(monkeypatch, tmp_path)
    assert host_call(actor, host, left, right, tick(START, 100.0)) == ('ok', None)
    assert host_call(actor, host, left, right, tick(START + 999, 100.0)) == ('ok', None)
    value = bar(START + 1000, '5m') if use_bar else tick(START + 1000, 100.0)
    for _ in range(2):
        result = host_call(actor, host, left, right, value, use_bar)
        assert result == ('error', ValueError, "could not convert string to float: 'bad future value'")
        assert left.events == []


def test_recorded_checkpoint_first_close_differential(monkeypatch, tmp_path):
    from backend_nautilus.backtest.state_checkpoint import actor_names, capture_state, restore_state
    from backend_nautilus.native.engine_native import load_native, PINNED_SHA256
    from backend_nautilus.indicators.native_engine_actor import NATIVE_ENGINE_SHA256

    assert PINNED_SHA256 == NATIVE_ENGINE_SHA256
    assert load_native(PINNED_SHA256).IndicatorEngine is IndicatorEngine
    rows = [event(START + 299000, 95000, 2, 'SELL'),
            event(START + 600000, 95100, 3, 'BUY'),
            event(START + 600500, 95200, 4, 'SELL')]
    recorded_file(tmp_path, rows)
    actor, host, left, right = start_pair(monkeypatch, tmp_path)
    assert actor._events == host._events == rows
    assert host_call(actor, host, left, right, tick(START + 298999, 100)) == ('ok', None)
    assert left.events == []
    assert host_call(actor, host, left, right, tick(START + 299000, 100)) == ('ok', None)
    assert len(left.events) == 145
    assert actor._next_idx == host._next_idx == 1

    # Sensitivity: an altered recorded due row must change the observable stream.
    altered_root = tmp_path / 'altered'
    altered = [dict(row) for row in rows]
    altered[0]['quantity'] = 7
    recorded_file(altered_root, altered)
    other = RecordingRegistry()
    negative = NativeEngineActor(other, data_dir=altered_root, slot='liquidation', replay_start_ms=START)
    negative.on_start(); other.events.clear()
    negative.on_trade_tick(tick(START + 299000, 100))
    with pytest.raises(AssertionError):
        assert_writes_equal(other.events, left.events)

    # The first recorded event belongs to a genuinely closed warmup period.
    warmup = bar(START + 300000, '5m')
    warmup.open = warmup.close
    assert host_call(actor, host, left, right, warmup, True) == ('ok', None)
    assert len(left.events) == 145
    assert actor._next_idx == host._next_idx == 1
    assert dict(left.events)['liq_history_bars_5m'] == 1

    snapper = SimpleNamespace()
    checkpoint = capture_state([host], right, snapper)
    resumed_registry = RecordingRegistry()
    resumed = NativeEngineActor(resumed_registry, data_dir=tmp_path, slot='liquidation', replay_start_ms=START)
    resumed.on_start()
    restore_state(checkpoint, [resumed], resumed_registry, SimpleNamespace(), expected_actor_names=actor_names([host]))
    assert resumed._next_idx == 1
    assert resumed._engine is not host._engine
    value = bar(START + 600000, '5m')
    value.open = Price.from_str('94900')
    assert host_call(actor, resumed, left, resumed_registry, value, True) == ('ok', None)
    assert len(left.events) == 145
    values = dict(left.events)
    # One event in the closed period fails the two-event threshold; the
    # rolling feed includes both events and one prior history bar: 36.3.
    assert values['liq_total_count_5m'] == 1
    assert values['liq_history_bars_5m'] == 2
    assert values['liq_recent_list'][-1]['summary_total_count'] == 2
    assert values['liq_confidence_score_5m'] == 0.0
    assert values['liq_recent_list'][-1]['confidence_score'] == 36.3
    assert values['liq_confidence_score_5m'] != values['liq_recent_list'][-1]['confidence_score']

    def bits(value):
        if type(value) is float:
            return (float, struct.pack('!d', value))
        if type(value) is dict:
            return (dict, [(bits(k), bits(v)) for k, v in value.items()])
        if type(value) in (list, tuple):
            return (type(value), [bits(v) for v in value])
        return (type(value), value)
    assert bits(resumed_registry.events) == bits(left.events)
    assert actor._next_idx == resumed._next_idx == 2
    for offset in (600249, 600499, 600500, 600750):
        assert host_call(actor, resumed, left, resumed_registry, tick(START + offset, 100)) == ('ok', None)
        assert bits(resumed_registry.events) == bits(left.events)
        assert actor._next_idx == resumed._next_idx == (2 if offset < 600500 else 3)
    next_bar = bar(START + 900000, '5m')
    next_bar.open = next_bar.close
    assert host_call(actor, resumed, left, resumed_registry, next_bar, True) == ('ok', None)
    assert bits(resumed_registry.events) == bits(left.events)
    assert actor._next_idx == resumed._next_idx == 3


def test_registry_callback_reenters_host_during_recorded_drain(monkeypatch, tmp_path):
    recorded_file(tmp_path, [event(START)])
    class ReentrantRegistry(RecordingRegistry):
        def __init__(self):
            super().__init__()
            self.target = None
            self.snapshots = []

        def set(self, key, value):
            super().set(key, value)
            if self.target is not None and not self.snapshots:
                self.snapshots.append(self.target._get_current_indicators())

    for cls in (LiquidationActor, NativeEngineActor):
        monkeypatch.setattr(cls, 'subscribe_trade_ticks', lambda *_: None)
        monkeypatch.setattr(cls, 'subscribe_bars', lambda *_: None)
    left, right = ReentrantRegistry(), ReentrantRegistry()
    actor = LiquidationActor(left, data_dir=tmp_path, replay_start_ms=START)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='liquidation', replay_start_ms=START)
    actor.on_start(); host.on_start()
    left.target = actor; right.target = host
    assert host_call(actor, host, left, right, tick(START, 100.0)) == ('ok', None)
    assert len(left.snapshots) == len(right.snapshots) == 1
    assert_writes_equal([('snapshot', right.snapshots[0])], [('snapshot', left.snapshots[0])])
