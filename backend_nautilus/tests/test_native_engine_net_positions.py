"""NetPositions native parity contract (slot not implemented yet).

net_positions_seed(events) installs the passively loaded, replay-filtered
recorded rows without feeding them and returns no writes. on_trade takes full
ns and price, drains rows as-of floor(ns/1e6), injects that price, and returns
ordered writes; on_bar takes tf and full ns, drains only for 1h, and returns
writes. net_positions_on_data(event) models inject_net_live and returns writes;
net_positions_state() returns _get_current_indicators(). There are no timers,
registry reads, klines, OI, funding or published Data objects in this actor.
The host uses the actor's passive _load_recorded_events seam and on_start
publishes the eight None values even before a subsequent checkpoint restore.
"""
import pickle
from datetime import datetime, timezone

import pytest

from backend_nautilus.indicators.general.net_positions_actor import NetPositionsActor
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


def row(ts, ratio=1.0, price=100.0):
    return dict(timestamp=ts, longAccount=0.55, shortAccount=0.45,
                longShortRatio=ratio, price=price)


def pair(monkeypatch, tmp_path, rows=()):
    def load(self):
        self._events = [dict(r) for r in rows if self._replay_start_ms is None
                        or r['timestamp'] >= self._replay_start_ms]
    monkeypatch.setattr(NetPositionsActor, '_load_recorded_events', load)
    registry = RecordingRegistry()
    actor = NetPositionsActor(registry, data_dir=tmp_path, replay_start_ms=START)
    engine = IndicatorEngine()
    assert_writes_equal(engine.net_positions_seed(actor._events), [])
    return actor, registry, engine


def compare_call(registry, python_call, native_call):
    registry.events.clear()
    def outcome(call):
        try:
            return ('ok', call())
        except Exception as exc:
            return ('error', type(exc), str(exc))
    expected = outcome(python_call)
    actual = outcome(native_call)
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)


def trade(actor, registry, engine, ns, price=100.0, size=1.0):
    value = tick(ns // 1_000_000, price)
    value.ts_event = ns
    value.size = size
    compare_call(registry, lambda: actor.on_trade_tick(value),
                 lambda: engine.net_positions_on_trade(ns, price, size))


def close(actor, registry, engine, tf, ns):
    value = bar(ns // 1_000_000, tf)
    value.ts_event = ns
    compare_call(registry, lambda: actor.on_bar(value),
                 lambda: engine.net_positions_on_bar(tf, ns))


def test_net_sampling_rejects_large_timestamp_before_mutation():
    engine = IndicatorEngine()
    before = engine.__getstate__()
    for i in range(24):
        event = row(2**53 + 32 + 3600000 * i - (1 if i else 0), i)
        with pytest.raises(ValueError, match='precision'):
            engine.net_positions_on_data(event)
        assert engine.__getstate__() == before


@pytest.mark.parametrize('timestamp', [2**53 + 32, float(2**53 + 32), str(2**53 + 32)])
def test_pending_large_timestamp_rejected_before_seed_mutation(timestamp):
    engine = IndicatorEngine()
    before = engine.__getstate__()
    with pytest.raises(ValueError, match='precision'):
        engine.net_positions_seed([row(START), row(timestamp)])
    assert engine.__getstate__() == before


def test_cached_divergence_mutation_republished_and_checkpointed(monkeypatch, tmp_path):
    actor, registry, engine = pair(monkeypatch, tmp_path)
    event = row(START)
    compare_call(registry, lambda: actor.inject_net_live(event), lambda: engine.net_positions_on_data(event))
    python_div = registry.get('net_divergence')
    native_div = engine.net_positions_state()['net_divergence']
    python_div['signal'] = 'changed'
    native_div['signal'] = 'changed'
    trade(actor, registry, engine, (START + 500) * 1_000_000)
    assert engine.net_positions_state()['net_divergence'] is native_div
    with pytest.raises(ValueError, match='^invalid net_positions state$'):
        pickle.loads(pickle.dumps(engine))
    event = row(START + 1000, 1.2)
    compare_call(registry, lambda: actor.inject_net_live(event), lambda: engine.net_positions_on_data(event))
    assert engine.net_positions_state()['net_divergence']['signal'] != 'changed'


def test_cursor_order_throttle_and_bar_drain(monkeypatch, tmp_path):
    rows = [row(START - 1), row(START, 1.0), row(START + 1, 1.1),
            row(START + 500, 1.2), row(START + 3600000, 1.3)]
    actor, registry, engine = pair(monkeypatch, tmp_path, rows)
    for i, offset in enumerate((0, 1, 249, 499, 500, 501, 999, 1000)):
        trade(actor, registry, engine, (START + offset) * 1_000_000, 100 + i)
    for tf in ('5m', '15m', '1h', '4h', '1D'):
        close(actor, registry, engine, tf, (START + 3600000) * 1_000_000)
    assert_writes_equal([('state', engine.net_positions_state())],
                        [('state', actor._get_current_indicators())])


def test_live_poll_history_and_checkpoint(monkeypatch, tmp_path):
    actor, registry, engine = pair(monkeypatch, tmp_path)
    for i in range(180):
        event = row(START + i * 3600000, 0.8 + (i % 31) / 100, 100 + i)
        compare_call(registry, lambda: actor.inject_net_live(event),
                     lambda: engine.net_positions_on_data(event))
        if i == 70:
            engine = pickle.loads(pickle.dumps(engine))
    assert_writes_equal([('state', engine.net_positions_state())],
                        [('state', actor._get_current_indicators())])
    trade(actor, registry, engine, (START + 181 * 3600000) * 1_000_000)


@pytest.mark.parametrize('tf', ['5m', '15m', '1h', '4h', '1D'])
def test_empty_bars_and_missing_data(monkeypatch, tmp_path, tf):
    actor, registry, engine = pair(monkeypatch, tmp_path)
    close(actor, registry, engine, tf, START * 1_000_000)
    trade(actor, registry, engine, START * 1_000_000)
    assert_writes_equal([('state', engine.net_positions_state())],
                        [('state', actor._get_current_indicators())])


@pytest.mark.parametrize('price,size', [(float('nan'), 1.0), (float('inf'), 1.0),
    (-float('inf'), 1.0), (100.0, float('nan')), (100.0, float('inf')),
    (100.0, -float('inf')), (100.0, 0.0), (-0.0, -0.0)])
def test_edge_trades(monkeypatch, tmp_path, price, size):
    actor, registry, engine = pair(monkeypatch, tmp_path, [row(START)])
    trade(actor, registry, engine, START * 1_000_000, price, size)
    close(actor, registry, engine, '1h', (START + 3600000) * 1_000_000)


def test_zero_timestamp(monkeypatch, tmp_path):
    actor, registry, engine = pair(monkeypatch, tmp_path)
    trade(actor, registry, engine, 0, -0.0, 0.0)


@pytest.mark.parametrize('offset', [-1000, -501, -500, -128, -1, 1, 999])
def test_ns_near_midnight_and_resume(monkeypatch, tmp_path, offset):
    boundary = int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp()) * 1_000_000_000
    actor, registry, engine = pair(monkeypatch, tmp_path, [row(boundary // 1_000_000)])
    trade(actor, registry, engine, boundary + offset, 101.0)
    engine = pickle.loads(pickle.dumps(engine))
    close(actor, registry, engine, '1h', boundary + offset)
    trade(actor, registry, engine, boundary + 500_000_000, 102.0)


@pytest.mark.parametrize('use_bar', [False, True])
def test_recorded_rows_are_passive_and_fail_only_on_drain(monkeypatch, tmp_path, use_bar):
    good = row(START, 1.1, price='discarded invalid price')
    malformed = row(START + 1000, 1.2)
    malformed['longAccount'] = 'bad future value'
    actor, registry, engine = pair(monkeypatch, tmp_path, [good, malformed])
    trade(actor, registry, engine, START * 1_000_000, 110.0)
    assert_writes_equal([('state', engine.net_positions_state())], [('state', actor._get_current_indicators())])
    engine = pickle.loads(pickle.dumps(engine))
    trade(actor, registry, engine, (START + 999) * 1_000_000, 111.0)
    before = engine.net_positions_state()
    registry.events.clear()
    if use_bar:
        value = bar(START + 1000, '1h')
        py_call = lambda: actor.on_bar(value)
        native_call = lambda: engine.net_positions_on_bar('1h', value.ts_event)
    else:
        value = tick(START + 1000, 112.0)
        py_call = lambda: actor.on_trade_tick(value)
        native_call = lambda: engine.net_positions_on_trade(value.ts_event, 112.0, 1.0)
    with pytest.raises(ValueError) as expected:
        py_call()
    with pytest.raises(ValueError) as actual:
        native_call()
    assert str(actual.value) == str(expected.value) == "could not convert string to float: 'bad future value'"
    assert registry.events == []
    assert_writes_equal([('state', engine.net_positions_state())], [('state', before)])
    assert_writes_equal([('state', engine.net_positions_state())], [('state', actor._get_current_indicators())])


def test_host_recorded_row_error_after_prior_row_same_tick(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    rows = [row(START, 1.1, price='ignored'), row(START, 1.2)]
    rows[1]['shortAccount'] = 'bad future value'
    monkeypatch.setattr(NetPositionsActor, '_load_recorded_events',
                        lambda self: setattr(self, '_events', [dict(r) for r in rows]))
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = NetPositionsActor(left, data_dir=tmp_path, replay_start_ms=START)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='net_positions', replay_start_ms=START)
    value = tick(START, 123.0)
    for _ in range(2):
        with pytest.raises(ValueError) as expected:
            actor.on_trade_tick(value)
        with pytest.raises(ValueError) as actual:
            host.on_trade_tick(value)
        assert str(actual.value) == str(expected.value) == "could not convert string to float: 'bad future value'"
        assert_writes_equal(right.events, left.events)
        assert_writes_equal([('state', host._get_current_indicators())], [('state', actor._get_current_indicators())])
    assert left.events == []


def test_recorded_conversion_can_reenter_engine(monkeypatch, tmp_path):
    actor, registry, engine = pair(monkeypatch, tmp_path)

    class ReentrantFloat:
        def __float__(self):
            engine.net_positions_state()
            return 0.55

    event = row(START)
    event['longAccount'] = ReentrantFloat()
    actor._events = [event]
    engine.net_positions_seed([event])
    trade(actor, registry, engine, START * 1_000_000)


def test_live_numeric_strings(monkeypatch, tmp_path):
    actor, registry, engine = pair(monkeypatch, tmp_path)
    event = row(START)
    event.update(longAccount='0.55', shortAccount='0.45', longShortRatio='1.0', price='100.0', timestamp=str(START))
    compare_call(registry, lambda: actor.inject_net_live(event),
                 lambda: engine.net_positions_on_data(event))


def test_live_input_conversion_can_reenter_engine(monkeypatch, tmp_path):
    actor, registry, engine = pair(monkeypatch, tmp_path)

    class ReentrantFloat:
        def __float__(self):
            engine.net_positions_state()
            return 0.55

    event = row(START)
    event['longAccount'] = ReentrantFloat()
    compare_call(registry, lambda: actor.inject_net_live(event),
                 lambda: engine.net_positions_on_data(event))


@pytest.mark.parametrize('bad_kind', ['old_shape', 'labels', 'pending'])
def test_restore_rejects_bad_net_state_atomically(bad_kind):
    engine = IndicatorEngine()
    engine.net_positions_on_data(row(START))
    before = engine.__getstate__()
    slots = list(pickle.loads(before))
    net = list(slots[23])
    if bad_kind == 'old_shape':
        net.pop()
    elif bad_kind == 'labels':
        result = list(net[5])
        result[3] = 'sideways'
        net[5] = tuple(result)
    else:
        net[9] = [1, 'x', None]
        net[10] = 0
    slots[23] = tuple(net)
    with pytest.raises(ValueError, match='^invalid net_positions state$'):
        engine.__setstate__(pickle.dumps(tuple(slots)))
    assert engine.__getstate__() == before


@pytest.mark.parametrize('timestamp', [True, None])
def test_judge_host_rejects_bad_recorded_timestamp_before_seed(monkeypatch, tmp_path, timestamp):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    engine = IndicatorEngine()
    before = engine.__getstate__()
    monkeypatch.setattr(NetPositionsActor, '_load_recorded_events',
                        lambda self: setattr(self, '_events', [row(timestamp)]))
    with pytest.raises(TypeError):
        NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='net_positions', engine=engine)
    assert engine.__getstate__() == before


@pytest.mark.parametrize('bad_cache', [
    {'x': 1},
    {'net_trend_1h': 'sideways'},
    {'net_divergence': {'type': 'X', 'signal': 'Y'}},
])
def test_judge_cached_net_restore_rejects_atomically(bad_cache):
    engine = IndicatorEngine()
    engine.net_positions_on_data(row(START))
    before = engine.__getstate__()
    slots = list(pickle.loads(before))
    net = list(slots[23])
    if 'x' in bad_cache:
        net[11] = bad_cache
    else:
        net[11].update(bad_cache)
    slots[23] = tuple(net)
    with pytest.raises(ValueError, match='^invalid net_positions state$'):
        engine.__setstate__(pickle.dumps(tuple(slots)))
    assert engine.__getstate__() == before


def test_malformed_checkpoint_by_slot_name():
    engine = IndicatorEngine()
    engine.net_positions_seed([])
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('net_positions')] = ()
    with pytest.raises(ValueError, match='invalid net_positions state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


def test_host_seed_events_matches_python_without_touching_liquidation(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    monkeypatch.setattr(NetPositionsActor, '_load_recorded_events', lambda self: None)
    left, right = RecordingRegistry(), RecordingRegistry()
    engine = IndicatorEngine()
    actor = NetPositionsActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='net_positions', engine=engine)
    liquidation_before = engine.liquidation_state()
    events = [row(START, 1.1), row(START + 3600000, 1.2)]
    actor.seed_events(events)
    host.seed_events(events)
    assert_writes_equal(right.events, left.events)
    assert all(not key.startswith('liq_') for key, _ in right.events)
    assert_writes_equal([('liquidation', engine.liquidation_state())], [('liquidation', liquidation_before)])
    value = tick(START + 7200000, 120.0)
    actor.on_trade_tick(value)
    host.on_trade_tick(value)
    assert_writes_equal(right.events, left.events)


@pytest.mark.parametrize('empty', [[], (), None])
def test_empty_seed_fails_closed_without_mutation(monkeypatch, tmp_path, empty):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    monkeypatch.setattr(NetPositionsActor, '_load_recorded_events', lambda self: None)
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = NetPositionsActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='net_positions')
    actor.seed_events([row(START)])
    host.seed_events([row(START)])
    before_state = host._engine.__getstate__()
    before_writes = list(right.events)
    actor.seed_events(empty)
    with pytest.raises(NotImplementedError, match='empty net positions seed'):
        host.seed_events(empty)
    assert host._engine.__getstate__() == before_state
    assert right.events == before_writes
    assert all(value is None for value in actor._get_current_indicators().values())


@pytest.mark.parametrize('events', [
    [row(float(START), 1)],
    (row(str(START), 1.2),),
    [{'timestamp': START}],
    [dict(timestamp=True, longAccount=1, shortAccount=0.25, longShortRatio='1.5', price=100)],
])
def test_seed_accepted_shapes_match_python(monkeypatch, tmp_path, events):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    monkeypatch.setattr(NetPositionsActor, '_load_recorded_events', lambda self: None)
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = NetPositionsActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='net_positions')
    actor.seed_events(events)
    host.seed_events(events)
    assert_writes_equal(right.events, left.events)


def test_seed_method_visibility_matches_reference(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    from backend_nautilus.indicators.orderflow.changepoint_actor import ChangepointActor
    from backend_nautilus.indicators.orderflow.liquidations_actor import LiquidationActor
    monkeypatch.setattr(NetPositionsActor, '_load_recorded_events', lambda self: None)
    for slot, cls in [('net_positions', NetPositionsActor), ('liquidation', LiquidationActor),
                      ('changepoint', ChangepointActor)]:
        host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot=slot)
        assert hasattr(host, 'seed_events') == hasattr(cls, 'seed_events')


def test_host_full_start_pre_restore_and_resume(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    rows = [row(START - 1), row(START, 1.1), row(START + 500, 1.2)]
    def load(self):
        self._events = [dict(r) for r in rows if r['timestamp'] >= START]
    monkeypatch.setattr(NetPositionsActor, '_load_recorded_events', load)
    calls = []
    for cls in (NetPositionsActor, NativeEngineActor):
        monkeypatch.setattr(cls, 'subscribe_trade_ticks', lambda self, instrument: calls.append('trade'))
        monkeypatch.setattr(cls, 'subscribe_bars', lambda self, bt: calls.append('bar'))
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = NetPositionsActor(left, data_dir=tmp_path, replay_start_ms=START)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='net_positions', replay_start_ms=START)
    actor.on_start()
    host.on_start()
    assert calls == ['trade', 'bar', 'trade', 'bar']
    assert len(left.events) == 8
    assert_writes_equal(right.events, left.events)
    for offset in (0, 1, 500):
        value = tick(START + offset, 100.0 + offset)
        actor.on_trade_tick(value)
        host.on_trade_tick(value)
        assert_writes_equal(right.events, left.events)
    checkpoint = pickle.dumps(host._engine)
    # A resumed host performs on_start before restoring checkpoint (L7).
    resumed_registry = RecordingRegistry()
    resumed = NativeEngineActor(resumed_registry, data_dir=tmp_path, slot='net_positions', replay_start_ms=START)
    resumed.on_start()
    assert_writes_equal(resumed_registry.events, left.events[:8])
    resumed._engine = pickle.loads(checkpoint)
    left.events.clear()
    resumed_registry.events.clear()
    for value in (bar(START + 3600000, '1h'), tick(START + 3600500, 120.0)):
        if hasattr(value, 'bar_type'):
            actor.on_bar(value)
            resumed.on_bar(value)
        else:
            actor.on_trade_tick(value)
            resumed.on_trade_tick(value)
    assert_writes_equal(resumed_registry.events, left.events)
