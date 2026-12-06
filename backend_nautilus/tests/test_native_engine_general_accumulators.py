"""GeneralAccumulatorsActor parity contract before the native slot exists.

The host loads bounded klines and aggTrade counts through the Python actor's
seams. general_accumulators_seed(tf, volume_rows, count_rows) returns ordered
seed writes, including the trade seed when volume rows are absent. Trade
handler takes (ts_ns, price, size, seller) and returns writes; every tick is
counted even though it publishes nothing. Bar handler takes (tf, ts_event_ns,
ts_init_ns, volume), returning registry writes followed by two ('__data__',
(type_name, constructor_kwargs)) events, VolumeSnapshot then TradesSnapshot.
state() maps each TF to {'volume': volume.get_all_indicators(tf),
 'trades': trades._compute_indicators(tf, trades.get_current_count(tf))}.
There are no registry reads, timers, incoming Data, REST, OI or funding inputs.
"""
import pickle
from datetime import datetime, timezone

import pandas as pd
import pytest
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.base_accumulator_actor import TIMEFRAMES
from backend_nautilus.indicators.general.general_accumulators_actor import (
    GeneralAccumulatorsActor, TradesSnapshot, VolumeSnapshot,
)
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
    actor = GeneralAccumulatorsActor(registry, replay_start_ms=START)
    return actor, registry, IndicatorEngine()


def capture(actor, registry, monkeypatch):
    captured = []
    for cls in (VolumeSnapshot, TradesSnapshot):
        def make(base):
            class Capture(base):
                def __new__(cls, **kwargs):
                    captured.append((base.__name__, kwargs.copy()))
                    return super().__new__(cls, **kwargs)
            return Capture
        monkeypatch.setattr('backend_nautilus.indicators.general.general_accumulators_actor.' + cls.__name__, make(cls))
    actor.publish_data = lambda *_: registry.events.append(('__data__', captured.pop(0)))


def trade(actor, registry, engine, ts, price=100.0, size=1.0, seller=False):
    value = tick(ts // 1_000_000, price)
    value.ts_event = ts
    value.size = size
    value.aggressor_side = AggressorSide.SELLER if seller else AggressorSide.BUYER
    registry.events.clear()
    actor.on_trade_tick(value)
    assert_writes_equal(engine.general_accumulators_on_trade(ts, price, size, seller), registry.events)
    assert registry.events == []


def close(actor, registry, engine, tf, ts, volume):
    value = bar(ts // 1_000_000, tf)
    value.ts_event, value.ts_init, value.volume = ts, ts + 17, volume
    registry.events.clear()
    actor.on_bar(value)
    assert_writes_equal(engine.general_accumulators_on_bar(tf, ts, ts + 17, volume), registry.events)
    assert [event[1][0] for event in registry.events if event[0] == '__data__'] == ['VolumeSnapshot', 'TradesSnapshot']


@pytest.mark.parametrize('tf', list(TIMEFRAMES))
def test_trades_and_bars_all_timeframes(monkeypatch, tf):
    actor, registry, engine = pair()
    capture(actor, registry, monkeypatch)
    for i, offset in enumerate((0, 1, 249, 250, 251, 499, 500, 1000)):
        trade(actor, registry, engine, (START + offset) * 1_000_000, 100 + i, 0.25, bool(i % 2))
    for i in range(25):
        close(actor, registry, engine, tf, (START + (i + 1) * TIMEFRAMES[tf] * 1000) * 1_000_000, float(i % 7))


def test_p99_rejects_unrepresentable_seed_counts_atomically():
    engine = IndicatorEngine()
    before = engine.__getstate__()
    rows = [{'num_trades': 2**53 + 4}] * 30 + [{'num_trades': 2**53 + 3}]
    with pytest.raises(ValueError, match='precision'):
        engine.general_accumulators_seed('1D', [{'volume': 7.0}], rows)
    assert engine.__getstate__() == before


def test_bar_statistics_with_history(monkeypatch):
    actor, registry, engine = pair()
    capture(actor, registry, monkeypatch)
    for i in range(45):
        for j in range(i % 5):
            trade(actor, registry, engine, (START + i * 86400000 + j) * 1_000_000)
        close(actor, registry, engine, '1D', (START + (i + 1) * 86400000) * 1_000_000, float(i % 9 + 1))


def test_full_on_start_seed_and_idempotence(monkeypatch):
    actor, registry, engine = pair()
    capture(actor, registry, monkeypatch)
    calls = []
    for name in ('_setup_bar_types', '_subscribe_all'):
        monkeypatch.setattr(actor, name, lambda name=name: calls.append(name))
    df = pd.DataFrame({'open_time': [START - 60000, START], 'volume': [2.0, 999.0]})
    counts = {tf: [{'num_trades': 3}, {'num_trades': 7}] for tf in TIMEFRAMES}
    monkeypatch.setattr(actor, '_load_klines_df', lambda _: df)
    monkeypatch.setattr(actor, '_load_aggtrade_counts', lambda _: counts)
    monkeypatch.setattr(actor, '_resample_klines', lambda frame, *a, **kw: frame.to_dict('records'))
    actor.on_start()
    assert calls == ['_setup_bar_types', '_subscribe_all']
    expected = list(registry.events)
    actual = []
    for tf in TIMEFRAMES:
        actual.extend(engine.general_accumulators_seed(tf, [{'volume': 2.0}], counts[tf]))
    assert_writes_equal(actual, expected)
    actor.on_start()
    assert_writes_equal(registry.events, expected)
    for tf in TIMEFRAMES:
        close(actor, registry, engine, tf, (START + TIMEFRAMES[tf] * 1000) * 1_000_000, 5.0)


def test_missing_warmup_and_empty_bars(monkeypatch):
    actor, registry, engine = pair()
    capture(actor, registry, monkeypatch)
    monkeypatch.setattr(actor, '_setup_bar_types', lambda: None)
    monkeypatch.setattr(actor, '_subscribe_all', lambda: None)
    monkeypatch.setattr(actor, '_load_klines_df', lambda _: None)
    monkeypatch.setattr(actor, '_load_aggtrade_counts', lambda _: {tf: [] for tf in TIMEFRAMES})
    actor.on_start()
    actual = []
    for tf in TIMEFRAMES:
        actual.extend(engine.general_accumulators_seed(tf, [], []))
    assert_writes_equal(actual, registry.events)
    for tf in TIMEFRAMES:
        close(actor, registry, engine, tf, START * 1_000_000, 0.0)


def test_checkpoint_roundtrip_and_per_tf_counter_reset(monkeypatch):
    actor, registry, engine = pair()
    capture(actor, registry, monkeypatch)
    for i in range(8):
        trade(actor, registry, engine, (START + i) * 1_000_000)
    close(actor, registry, engine, '5m', (START + 300000) * 1_000_000, 3.0)
    engine = pickle.loads(pickle.dumps(engine))
    for tf in TIMEFRAMES:
        close(actor, registry, engine, tf, (START + 86400000) * 1_000_000, 1.0)


def test_trade_counts_checkpoint_and_uint64():
    engine = IndicatorEngine()
    slot = engine.checkpoint_slot_names().index('general_accumulators')
    for ts in (0, 2**64 - 1):
        assert engine.general_accumulators_on_trade(ts, float('nan'), float('inf'), True) == []
    restored = pickle.loads(pickle.dumps(engine))
    assert pickle.loads(restored.__getstate__())[slot][6] == [2] * len(TIMEFRAMES)


def test_count_overflow_seed_and_restore_are_atomic():
    engine = IndicatorEngine()
    before = engine.__getstate__()
    with pytest.raises(ValueError, match='general_accumulators count exceeds u64'):
        engine.general_accumulators_seed('5m', [{'volume': 5.0}], [{'num_trades': 2**64}])
    assert engine.__getstate__() == before
    state = list(pickle.loads(before))
    slot = engine.checkpoint_slot_names().index('general_accumulators')
    general = list(state[slot])
    general[6][0] = 2**64
    state[slot] = tuple(general)
    with pytest.raises(ValueError, match='general_accumulators count exceeds u64'):
        engine.__setstate__(pickle.dumps(tuple(state)))
    assert engine.__getstate__() == before


def test_malformed_checkpoint():
    engine = IndicatorEngine()
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('general_accumulators')] = ()
    with pytest.raises(ValueError, match='invalid general_accumulators state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


@pytest.mark.parametrize('ts,price,size', [(0, 100.0, 1.0), (START, float('nan'), 1.0), (START, float('inf'), 1.0), (START, -float('inf'), 1.0), (START, 100.0, float('nan')), (START, 100.0, float('inf')), (START, 100.0, -float('inf')), (START, 100.0, 0.0), (START, -0.0, -0.0)])
def test_edge_trade(monkeypatch, ts, price, size):
    actor, registry, engine = pair()
    capture(actor, registry, monkeypatch)
    trade(actor, registry, engine, ts * 1_000_000, price, size)
    close(actor, registry, engine, '5m', (ts + 300000) * 1_000_000, 0.0)


@pytest.mark.parametrize('volume', [float('nan'), float('inf'), -float('inf'), 0.0, -0.0])
def test_edge_bar_exception_or_writes(monkeypatch, volume):
    actor, registry, engine = pair()
    capture(actor, registry, monkeypatch)
    value = bar(START, '5m')
    value.volume = volume
    def outcome(call):
        try:
            return ('ok', call())
        except Exception as exc:
            return ('error', type(exc), str(exc))
    expected = outcome(lambda: actor.on_bar(value))
    actual = outcome(lambda: engine.general_accumulators_on_bar('5m', value.ts_event, value.ts_init, volume))
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)


@pytest.mark.parametrize('offset', [-1000, -501, -500, -128, -1, 1, 999])
def test_submicrosecond_midnight(monkeypatch, offset):
    actor, registry, engine = pair()
    capture(actor, registry, monkeypatch)
    midnight = int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp()) * 1_000_000_000
    trade(actor, registry, engine, midnight + offset)
    close(actor, registry, engine, '1D', midnight + offset, 1.0)


def test_state_after_mixed_tape(monkeypatch):
    actor, registry, engine = pair()
    capture(actor, registry, monkeypatch)
    for i in range(35):
        trade(actor, registry, engine, (START + i * 250) * 1_000_000, 100 + i, 0.25, bool(i % 2))
        if i % 3 == 0:
            tf = list(TIMEFRAMES)[i % len(TIMEFRAMES)]
            close(actor, registry, engine, tf, (START + 300000 + i) * 1_000_000, float(i + 1))
    expected = {tf: {'volume': actor._volume.get_all_indicators(tf),
                     'trades': actor._trades._compute_indicators(tf, actor._trades.get_current_count(tf))}
                for tf in TIMEFRAMES}
    assert_writes_equal([('state', engine.general_accumulators_state())], [('state', expected)])


def _capture_host_snapshots(monkeypatch):
    for base in (VolumeSnapshot, TradesSnapshot):
        def make_capture(base):
            class CaptureSnapshot(base):
                def __new__(cls, **kwargs):
                    instance = super().__new__(cls, **kwargs)
                    instance._captured_kwargs = kwargs.copy()
                    return instance
            CaptureSnapshot.__name__ = base.__name__
            return CaptureSnapshot
        capture_class = make_capture(base)
        monkeypatch.setattr('backend_nautilus.indicators.general.general_accumulators_actor.' + base.__name__, capture_class)
        monkeypatch.setattr('backend_nautilus.indicators.native_engine_actor.' + base.__name__, capture_class, raising=False)


def _publication(registry, data_type, snapshot):
    registry.events.append(('__data__', (type(snapshot).__name__, str(data_type), snapshot._captured_kwargs)))


def test_host_on_start_and_resume(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = GeneralAccumulatorsActor(left, data_dir=tmp_path, replay_start_ms=START)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='general_accumulators', replay_start_ms=START)
    monkeypatch.setattr(GeneralAccumulatorsActor, '_load_klines_df', lambda *_: None)
    monkeypatch.setattr(GeneralAccumulatorsActor, '_load_aggtrade_counts', lambda *_: {tf: [] for tf in TIMEFRAMES})
    for obj in (actor, host):
        monkeypatch.setattr(obj, '_setup_bar_types', lambda: None)
        monkeypatch.setattr(obj, '_subscribe_all', lambda: None)
    _capture_host_snapshots(monkeypatch)
    actor.publish_data = lambda dt, snap: _publication(left, dt, snap)
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda self, dt, snap: _publication(right, dt, snap))
    actor.on_start()
    host.on_start()
    assert_writes_equal(right.events, left.events)
    for i in range(3):
        value = tick(START + i, 100.0)
        actor.on_trade_tick(value)
        host.on_trade_tick(value)
        assert_writes_equal(right.events, left.events)
    host._engine = pickle.loads(pickle.dumps(host._engine))
    for tf in TIMEFRAMES:
        value = bar(START + TIMEFRAMES[tf] * 1000, tf)
        value.volume = 5.0
        start = len(left.events)
        actor.on_bar(value)
        host.on_bar(value)
        assert_writes_equal(right.events, left.events)
        segment = left.events[start:]
        positions = [i for i, event in enumerate(segment) if event[0] == '__data__']
        assert positions == [len(segment) - 2, len(segment) - 1]
        assert [segment[i][1][0] for i in positions] == ['VolumeSnapshot', 'TradesSnapshot']


def test_pre_restore_on_start_and_checkpoint_lifecycle(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from backend_nautilus.backtest.state_checkpoint import actor_names, capture_state, restore_state
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    # Patch class seams: checkpoint serializes actor instance dictionaries.
    _capture_host_snapshots(monkeypatch)
    df = pd.DataFrame({'open_time': [START - 60000], 'volume': [2.0]})
    counts = {tf: [{'num_trades': 3}] for tf in TIMEFRAMES}
    monkeypatch.setattr(GeneralAccumulatorsActor, '_load_klines_df', lambda *_: df)
    monkeypatch.setattr(GeneralAccumulatorsActor, '_load_aggtrade_counts', lambda *_: counts)
    monkeypatch.setattr(GeneralAccumulatorsActor, '_resample_klines', lambda self, frame, *a, **kw: frame.to_dict('records'))
    for cls in (GeneralAccumulatorsActor, NativeEngineActor):
        monkeypatch.setattr(cls, '_setup_bar_types', lambda self: None)
        monkeypatch.setattr(cls, '_subscribe_all', lambda self: None)
        monkeypatch.setattr(cls, 'publish_data', lambda self, dt, snap: _publication(self._registry, dt, snap))

    saved = []
    for cls, options in ((GeneralAccumulatorsActor, {}), (NativeEngineActor, {'slot': 'general_accumulators'})):
        registry = RecordingRegistry()
        original = cls(registry, data_dir=tmp_path, replay_start_ms=START, **options)
        original.on_start()
        original.on_trade_tick(tick(START + 1, 100.0))
        value = bar(START + 300000, '5m')
        value.volume = 4.0
        original.on_bar(value)
        original.on_trade_tick(tick(START + 300001, 101.0))
        snapshot = SimpleNamespace()
        checkpoint = capture_state([original], registry, snapshot)
        saved.append((cls, options, original, registry, checkpoint, actor_names([original])))

    resumed = []
    for cls, options, original, original_registry, checkpoint, names in saved:
        registry = RecordingRegistry()
        fresh = cls(registry, data_dir=tmp_path, replay_start_ms=START, **options)
        fresh.on_start()
        startup = list(registry.events)
        assert startup  # The seeded reference actually writes before restore.
        restore_state(checkpoint, [fresh], registry, SimpleNamespace(), expected_actor_names=names)
        assert_writes_equal(registry.events, startup)  # restore does not erase the observed stream
        assert_writes_equal(list(registry._store.items()), list(original_registry._store.items()))
        registry.events.clear()
        original_registry.events.clear()
        for tf in TIMEFRAMES:
            value = bar(START + TIMEFRAMES[tf] * 1000 + 300001, tf)
            value.volume = 5.0
            original.on_bar(value)
            fresh.on_bar(value)
        assert_writes_equal(registry.events, original_registry.events)
        resumed.append((startup, registry.events))
    assert_writes_equal(resumed[1], resumed[0])
    # L7's documented strict xfail concerns Funding, Liquidation and NetPositions,
    # not this actor; masking a mismatch here would hide an actual regression.
