"""Ordered Footprint actor parity on boundary and recovery tapes."""
import pickle

import pytest
from backend_nautilus.tests.native_parity_helpers import assert_writes_equal
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.orderflow.footprint import FootprintCalculator
from backend_nautilus.native.engine_native import IndicatorEngine
from backend_nautilus.tests.test_footprint_live_boundary import Actor, START, bar, tick

P = 300_000


@pytest.mark.parametrize('stamp,size', [(0, 1.0), (START + 1, 0.0)])
def test_unseeded_first_trade_opens_periods_before_validation(stamp, size, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    reference = Actor(FootprintCalculator)
    reference._calc = FootprintCalculator()
    reference._replay_start_ms = 0
    reference._registry = RecordingRegistry()
    registry = RecordingRegistry()
    native = NativeEngineActor(registry, data_dir=tmp_path, slot='footprint')
    value = tick(stamp)
    value.size = size
    reference.on_trade_tick(value)
    native.on_trade_tick(value)
    assert_writes_equal(registry.writes, reference._registry.writes)
    assert len(registry.writes) == 86
    if stamp:
        assert dict(registry.writes)['footprint_live_end_ts_1h'] == START + 3_600_000


def test_unseeded_bar_before_first_trade_matches_actor(tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    reference = Actor(FootprintCalculator)
    reference._calc = FootprintCalculator()
    reference._replay_start_ms = 0
    reference._registry = RecordingRegistry()
    registry = RecordingRegistry()
    native = NativeEngineActor(registry, data_dir=tmp_path, slot='footprint')
    for value in (bar(START + P), tick(START + P + 1)):
        method = 'on_trade_tick' if hasattr(value, 'trade_id') else 'on_bar'
        getattr(reference, method)(value)
        getattr(native, method)(value)
    assert_writes_equal(registry.writes, reference._registry.writes)
    assert dict(registry.writes)['footprint_live_profile_1h'] == []


def test_unseeded_empty_bars_open_and_publish(tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    class CaptureNative(NativeEngineActor):
        def publish_data(self, data_type, data):
            self.published.append(data)
    reference = Actor(FootprintCalculator)
    reference._calc = FootprintCalculator()
    reference._replay_start_ms = 0
    reference._registry = RecordingRegistry()
    snapshots = []
    reference.publish_data = lambda data_type, data: snapshots.append(data)
    registry = RecordingRegistry()
    native = CaptureNative(registry, data_dir=tmp_path, slot='footprint')
    native.published = []
    for offset in (P, 2 * P):
        value = bar(START + offset)
        reference.on_bar(value)
        native.on_bar(value)
        assert_writes_equal(registry.writes, reference._registry.writes)
        assert len(native.published) == len(snapshots)
    assert len(registry.writes) == 43
    assert len(snapshots) == 1


@pytest.mark.parametrize('vpoc,close,key,expected', [
    (100010.0, 95247.6, 'naked_vpoc_count_5m', 0),
    (100030.0, 97116.5, 'naked_vpoc_nearest_above_5m', None),
])
def test_naked_distance_threshold_uses_unrounded_value(vpoc, close, key, expected):
    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = IndicatorEngine()
    native.footprint_seed(START)
    value = tick(START + 1, vpoc)
    reference.on_trade_tick(value)
    native.footprint_on_trade(value.ts_event, vpoc, 1.0, False)
    reference._registry.writes.clear()
    closing = bar(START + P)
    closing.close = close
    reference.on_bar(closing)
    writes = native.footprint_on_bar('5m', closing.ts_event, close)
    assert_writes_equal(writes, reference._registry.writes)
    assert dict(writes)[key] == expected


def test_populated_seed_snapshot_matches_reference(monkeypatch, tmp_path):
    from backend_nautilus.indicators.orderflow import footprint_actor as source
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    start = START + 60_000
    monkeypatch.setattr(source, 'seed_footprint_naked', lambda *args, **kwargs: {})
    monkeypatch.setattr(source.FootprintActor, '_load_klines_1m_in_range', lambda *args: [
        {'low': 94990.0, 'high': 95010.0, 'volume': 3.0, 'taker_buy_base_vol': 2.0}])
    left, right = RecordingRegistry(), RecordingRegistry()
    reference = source.FootprintActor(left, data_dir=tmp_path, replay_start_ms=start)
    reference._open_all_periods(start)
    reference._seed_live_bars()
    assert any(bar.fp for bar in reference._calc._active.values() if bar is not None)
    host = NativeEngineActor(right, data_dir=tmp_path, replay_start_ms=start, slot='footprint')
    host._seed_footprint()
    reference.on_trade_tick(tick(start + 1))
    host.on_trade_tick(tick(start + 1))
    assert_writes_equal(right.writes, left.writes)


def test_footprint_seed_rejects_nonbuiltin_level_before_engine_mutation(monkeypatch, tmp_path):
    from backend_nautilus.indicators.orderflow import footprint_actor as source
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, replay_start_ms=START + 1, slot='footprint')
    calls = []
    class Hook(float):
        def __int__(self):
            calls.append('int')
            return super().__int__()
    def seed(actor):
        actor._calc._active['5m'].fp[Hook(95000)] = {'buy_vol': 1.0, 'sell_vol': 0.0, 'trade_count': 1}
    monkeypatch.setattr(source.FootprintActor, '_seed_live_bars', seed)
    before = host._engine.__getstate__()
    with pytest.raises(TypeError):
        host._seed_footprint()
    assert not calls
    assert host._engine.__getstate__() == before
    assert host._registry.writes == []


class RecordingRegistry:
    def __init__(self):
        self.writes = []

    def set(self, key, value):
        self.writes.append((key, value))


@pytest.mark.parametrize('events', [
    [('t', 1), ('b', P, '5m'), ('t', P + 1), ('b', 3*P, '15m'), ('b', 12*P, '1h')],
    # Copies pending for both 5m and 15m; missing long bar expires at next 5m close.
    [('t', 3*P + 1), ('b', P, '5m'), ('b', 2*P, '5m'), ('b', 3*P, '5m'), ('b', 4*P, '5m')],
    # First occupied period after a leading gap.
    [('t', 2*P + 1), ('b', 3*P, '5m')],
    # A stale bar must not rewind the active period or overwrite the VPOC.
    [('t', 1), ('b', P, '5m'), ('t', P + 1), ('b', 2*P, '5m'), ('b', P, '5m')],
    # Recover deferred trades and republish at the last live publication time.
    [('t', 3*P + 1000), ('t', 3*P + 2000), ('b', P, '5m'), ('b', 2*P, '5m'), ('b', 3*P, '5m'), ('b', 3*P, '15m')],
])
def test_ordered_actor_writes_and_checkpoint(events):
    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = IndicatorEngine()
    native.footprint_seed(START)
    for i, event in enumerate(events):
        reference._registry.writes.clear()
        if event[0] == 't':
            value = tick(START + event[1], 95000 + 10 * i)
            reference.on_trade_tick(value)
            writes = native.footprint_on_trade(value.ts_event, float(value.price), float(value.size),
                                                value.aggressor_side == AggressorSide.SELLER)
        else:
            value = bar(START + event[1], event[2])
            reference.on_bar(value)
            writes = native.footprint_on_bar(event[2], value.ts_event, float(value.close))
        assert_writes_equal(writes, reference._registry.writes)
        if i == 1:
            native = pickle.loads(pickle.dumps(native))


def test_zero_timestamp_writes_match_actor():
    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = IndicatorEngine()
    native.footprint_seed(START)
    value = tick(0)
    reference.on_trade_tick(value)
    assert_writes_equal(native.footprint_on_trade(0, float(value.price), float(value.size), False), reference._registry.writes)


def test_publication_throttle_matches_actor():
    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = IndicatorEngine()
    native.footprint_seed(START)
    for offset in (1, 500, 1001, 1002, 2001):
        value = tick(START + offset)
        reference._registry.writes.clear()
        reference.on_trade_tick(value)
        assert_writes_equal(native.footprint_on_trade(value.ts_event, float(value.price), float(value.size), False), reference._registry.writes)


def test_live_rounding_matches_cpython():
    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = IndicatorEngine()
    native.footprint_seed(START)
    value = tick(START + 1234)
    value.size = 0.1234565
    reference.on_trade_tick(value)
    assert_writes_equal(native.footprint_on_trade(value.ts_event, float(value.price), float(value.size), False), reference._registry.writes)


def test_host_seed_matches_python_actor(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    from backend_nautilus.indicators.orderflow import footprint_actor as source
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    monkeypatch.setattr(source, 'load_klines_1m_df', lambda *args, **kwargs: None)
    def seed_naked(tracker, *args, **kwargs):
        tracker.add_vpoc('1h', 94000.0, 5.0, datetime.fromtimestamp(START / 1000, tz=timezone.utc))
        return {}
    monkeypatch.setattr(source, 'seed_footprint_naked', seed_naked)
    monkeypatch.setattr(source.FootprintActor, '_load_klines_1m_in_range', lambda *args: [
        {'low': 94990.0, 'high': 95010.0, 'volume': 3.0, 'taker_buy_base_vol': 2.0}])
    start = START + 60_000
    ref_registry, native_registry = RecordingRegistry(), RecordingRegistry()
    reference = source.FootprintActor(ref_registry, data_dir=tmp_path, replay_start_ms=start)
    reference._open_all_periods(start)
    reference._seed_live_bars()
    native = NativeEngineActor(native_registry, data_dir=tmp_path, replay_start_ms=start, slot='footprint')
    native._seed_footprint()
    value = tick(start + 1)
    reference.on_trade_tick(value)
    native.on_trade_tick(value)
    assert_writes_equal(native_registry.writes, ref_registry.writes)
    monkeypatch.setattr(source.FootprintActor, 'publish_data', lambda *args: None)
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda *args: None)
    value = bar(START + P)
    ref_registry.writes.clear(); native_registry.writes.clear()
    reference.on_bar(value); native.on_bar(value)
    assert_writes_equal(native_registry.writes, ref_registry.writes)


def test_dispatch_preserves_level_rejection_reads(monkeypatch, tmp_path):
    from backend_nautilus.backtest.engine_runner import _make_footprint_actor, _canonical_actor_name
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.indicators.orderflow.footprint_actor import FootprintActor
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    monkeypatch.setattr(FootprintActor, 'publish_data', lambda *args: None)
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda *args: None)
    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    off_registry = RegistryAdapter()
    off = _make_footprint_actor(off_registry, tmp_path, START)
    off._open_all_periods(START)
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'footprint')
    on_registry = RegistryAdapter()
    on = _make_footprint_actor(on_registry, tmp_path, START)
    assert _canonical_actor_name(on) == 'FootprintActor'
    on._engine.footprint_seed(START)
    from backend_nautilus.indicators.orderflow.level_rejection_actor import LevelRejectionActor
    off_lr = LevelRejectionActor(off_registry, data_dir=tmp_path)
    on_lr = LevelRejectionActor(on_registry, data_dir=tmp_path)
    off_lr._setup_bar_types(); on_lr._setup_bar_types()
    for value in (tick(START+1), bar(START+P, '5m'), tick(START+P+1), bar(START+3*P, '15m'), bar(START+12*P, '1h')):
        method = 'on_trade_tick' if hasattr(value, 'trade_id') else 'on_bar'
        getattr(off, method)(value)
        getattr(on, method)(value)
        getattr(off_lr, method)(value)
        getattr(on_lr, method)(value)
        for key in ('level_rejection_long', 'level_rejection_short', 'level_rejection_level', 'level_rejection_type', 'level_rejection_watching', 'level_rejection_watch_type'):
            assert on_registry.get(key) == off_registry.get(key)
        for tf in ('1h', '4h'):
            for field in ('vpoc', 'vah', 'val'):
                key = f'footprint_{field}_{tf}'
                assert on_registry.get(key) == off_registry.get(key)
    assert on_registry.get('footprint_vpoc_1h') == 95000.0


def test_host_publishes_same_footprint_snapshot(monkeypatch, tmp_path):
    from backend_nautilus.indicators import native_engine_actor as host
    from backend_nautilus.indicators.orderflow import footprint_actor as source
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    original = source.FootprintSnapshot
    captured = []
    class CaptureSnapshot(original):
        def __new__(cls, **kwargs):
            captured.append(kwargs.copy())
            return super().__new__(cls, **kwargs)
    monkeypatch.setattr(source, 'FootprintSnapshot', CaptureSnapshot)
    monkeypatch.setattr(host, 'FootprintSnapshot', CaptureSnapshot)

    class CaptureNative(NativeEngineActor):
        def publish_data(self, data_type, data):
            self.published.append((data_type, data))

    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    reference.published = []
    reference.publish_data = lambda data_type, data: reference.published.append((data_type, data))
    registry = RecordingRegistry()
    native = CaptureNative(registry=registry, data_dir=tmp_path, replay_start_ms=START, slot='footprint')
    native.published = []
    native._engine.footprint_seed(START)
    value = tick(START + 1)
    reference.on_trade_tick(value)
    native.on_trade_tick(value)
    value = bar(START + P)
    reference.on_bar(value)
    native.on_bar(value)
    assert_writes_equal(registry.writes, reference._registry.writes)
    assert len(reference.published) == len(native.published) == 1
    assert len(captured) == 2 and captured[0] == captured[1]
    assert captured[0]['ts_event'] == value.ts_event and captured[0]['ts_init'] == value.ts_init
    expected_type, expected = reference.published[0]
    actual_type, actual = native.published[0]
    assert actual_type == expected_type
    assert type(actual) is type(expected)
    assert (actual.instrument_id, actual.tf, actual.indicators) == (expected.instrument_id, expected.tf, expected.indicators)
    for item in (actual, expected):
        for attribute in ('ts_event', 'ts_init'):
            with pytest.raises(NotImplementedError):
                getattr(item, attribute)


def test_footprint_rejects_i128_roundtrip_overflow_before_mutation():
    engine = IndicatorEngine()
    before = engine.__getstate__()
    with pytest.raises(ValueError, match='precision'):
        engine.footprint_seed(2**127 - 200000000)
    assert engine.__getstate__() == before


def test_footprint_seed_rejects_nonbuiltin_timestamp_before_mutation():
    engine = IndicatorEngine()
    calls = []
    class Hook:
        def __index__(self):
            calls.append('index')
            return START
    before = engine.__getstate__()
    with pytest.raises(TypeError):
        engine.footprint_seed(Hook())
    assert calls == []
    assert engine.__getstate__() == before


def test_build_profile_rejects_nonbuiltin_nested_dict_without_mutation():
    engine = IndicatorEngine()
    class Row(dict):
        pass
    before = engine.__getstate__()
    with pytest.raises(TypeError):
        engine.footprint_build_profile({95000.0: Row(buy_vol=1.0, sell_vol=0.0, trade_count=1)})
    assert engine.__getstate__() == before


def test_zero_volume_profile_fallback_matches_calculator():
    fp = {95000.0: {'buy_vol': 0.0, 'sell_vol': 0.0, 'trade_count': 0},
          95010.0: {'buy_vol': 0.0, 'sell_vol': 0.0, 'trade_count': 0}}
    assert IndicatorEngine().footprint_build_profile(fp) == FootprintCalculator()._build_profile(fp)


def test_nonfinite_quantity_profile_matches_actor():
    import math
    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = IndicatorEngine()
    native.footprint_seed(START)
    value = tick(START + 1)
    value.size = float('inf')
    reference.on_trade_tick(value)
    actual = dict(native.footprint_on_trade(value.ts_event, float(value.price), value.size, False))
    expected = dict(reference._registry.writes)
    a, e = actual['footprint_live_profile_1h'][0], expected['footprint_live_profile_1h'][0]
    assert a.keys() == e.keys()
    for key in a:
        assert a[key] == e[key] or (isinstance(a[key], float) and math.isnan(a[key]) and math.isnan(e[key]))
    assert math.isinf(actual['footprint_live_total_vol_1h'])


def test_pending_copies_survive_midperiod_checkpoint():
    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = IndicatorEngine()
    native.footprint_seed(START)
    for value in (tick(START + 1), tick(START + 3*P + 1)):
        reference._registry.writes.clear()
        reference.on_trade_tick(value)
        assert_writes_equal(native.footprint_on_trade(value.ts_event, float(value.price), float(value.size), False), reference._registry.writes)
    native = pickle.loads(pickle.dumps(native))
    for offset in (P, 2*P, 3*P, 4*P):
        value = bar(START + offset)
        reference._registry.writes.clear()
        reference.on_bar(value)
        assert_writes_equal(native.footprint_on_bar('5m', value.ts_event, float(value.close)), reference._registry.writes)


def test_naked_vpoc_visit_and_aging_matches_actor():
    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = IndicatorEngine()
    native.footprint_seed(START)
    for offset, price in [(1, 95000), (P+1, 96000)] + [(P+2+i, 95000) for i in range(9)]:
        value = tick(START + offset, price)
        reference._registry.writes.clear()
        reference.on_trade_tick(value)
        assert_writes_equal(native.footprint_on_trade(value.ts_event, float(value.price), float(value.size), False), reference._registry.writes)
        if offset == 1:
            value = bar(START + P)
            reference._registry.writes.clear()
            reference.on_bar(value)
            assert_writes_equal(native.footprint_on_bar('5m', value.ts_event, float(value.close)), reference._registry.writes)
    value = bar(START + 2*P)
    reference._registry.writes.clear()
    reference.on_bar(value)
    assert_writes_equal(native.footprint_on_bar('5m', value.ts_event, float(value.close)), reference._registry.writes)


def test_nan_quantity_is_ingested_like_actor():
    import math
    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = IndicatorEngine()
    native.footprint_seed(START)
    value = tick(START + 1)
    value.size = float('nan')
    reference.on_trade_tick(value)
    expected = dict(reference._registry.writes)
    actual = dict(native.footprint_on_trade(value.ts_event, float(value.price), value.size, False))
    assert expected['footprint_live_trade_count_1h'] == actual['footprint_live_trade_count_1h'] == 1
    for result in (expected, actual):
        entry = result['footprint_live_profile_1h'][0]
        assert math.isnan(entry['buy_vol']) and math.isnan(entry['total_vol'])
        assert entry['trade_count'] == 1


def test_infinite_price_raises_overflow_like_actor():
    reference = Actor(FootprintCalculator)
    native = IndicatorEngine()
    native.footprint_seed(START)
    value = tick(START + 1, float('inf'))
    with pytest.raises(OverflowError):
        reference.on_trade_tick(value)
    with pytest.raises(OverflowError):
        native.footprint_on_trade(value.ts_event, float('inf'), 1.0, False)


@pytest.mark.parametrize('close', [0.0, float('nan')])
def test_naked_close_without_direction(close):
    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = IndicatorEngine()
    native.footprint_seed(START)
    value = tick(START + 1, 94000.0)
    reference.on_trade_tick(value)
    native.footprint_on_trade(value.ts_event, 94000.0, 1.0, False)
    reference._registry.writes.clear()
    closing = bar(START + P)
    closing.close = close
    reference.on_bar(closing)
    actual = dict(native.footprint_on_bar('5m', closing.ts_event, close))
    expected = dict(reference._registry.writes)
    assert expected['naked_vpoc_count_5m'] == actual['naked_vpoc_count_5m'] == 1
    assert expected['naked_vpoc_nearest_below_5m'] is None
    assert actual['naked_vpoc_nearest_below_5m'] is None


def test_visited_naked_vpoc_history_is_bounded():
    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = IndicatorEngine()
    native.footprint_seed(START)
    for period in range(70):
        for n in range(10):
            value = tick(START + period * P + n + 1, 94000.0)
            reference.on_trade_tick(value)
            native.footprint_on_trade(value.ts_event, 94000.0, 1.0, False)
        closing = bar(START + (period + 1) * P)
        reference.on_bar(closing)
        native.footprint_on_bar('5m', closing.ts_event, float(closing.close))
    expected = reference._calc.naked_vpoc_tracker._vpocs['5m']
    assert len(expected) == 11
    assert native.footprint_naked_len('5m') == len(expected)


@pytest.mark.parametrize('field', [0, 1, 6, 7, 8])
@pytest.mark.parametrize('length', [4, 6])
def test_rejects_malformed_footprint_checkpoint(field, length):
    engine = IndicatorEngine()
    engine.footprint_seed(START)
    state = list(pickle.loads(engine.__getstate__()))
    footprint = list(state[7])
    values = list(footprint[field])
    footprint[field] = (values + values)[:length]
    state[7] = tuple(footprint)
    with pytest.raises(ValueError):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


def test_nan_price_raises_like_actor():
    reference = Actor(FootprintCalculator)
    native = IndicatorEngine()
    native.footprint_seed(START)
    value = tick(START + 1, float('nan'))
    with pytest.raises(ValueError):
        reference.on_trade_tick(value)
    with pytest.raises(ValueError):
        native.footprint_on_trade(value.ts_event, float('nan'), 1.0, False)


def test_pending_cap_log_records_match_reference(tmp_path, caplog):
    import logging
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, replay_start_ms=START, slot='footprint')
    native._engine.footprint_seed(START)
    value = tick(START + 2 * 86_400_000)
    records = []
    with caplog.at_level(logging.WARNING, logger='backend_nautilus.indicators.orderflow.footprint'):
        for actor in (reference, native):
            caplog.clear()
            for _ in range(10_002):
                actor.on_trade_tick(value)
            records.append([(r.name, r.levelno, r.getMessage()) for r in caplog.records])
    assert len(records[0]) == 11
    assert records[0] == records[1]


@pytest.mark.parametrize('checkpoint', [False, True])
def test_pending_cap_log_order_after_timeframe_queue_reopens(tmp_path, caplog, checkpoint):
    import logging
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    class CaptureNative(NativeEngineActor):
        def publish_data(self, data_type, data):
            pass

    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    native = CaptureNative(RecordingRegistry(), data_dir=tmp_path, replay_start_ms=START, slot='footprint')
    native._engine.footprint_seed(START)
    records = []
    with caplog.at_level(logging.WARNING, logger='backend_nautilus.indicators.orderflow.footprint'):
        for actor in (reference, native):
            actor.on_trade_tick(tick(START + 3 * P + 1))
            for offset in (P, 2 * P, 3 * P):
                actor.on_bar(bar(START + offset))
            actor.on_trade_tick(tick(START + 4 * P + 1))
            if checkpoint:
                if actor is reference:
                    import io
                    from backend_nautilus.backtest import state_checkpoint as ckpt
                    buf = io.BytesIO()
                    ckpt._Pickler(buf, registry=actor._registry, actors=[], snapper=object()).dump(actor._calc)
                    buf.seek(0)
                    actor._calc = ckpt._Unpickler(buf, registry=actor._registry, actors=[], snapper=None).load()
                else:
                    actor._engine = pickle.loads(pickle.dumps(actor._engine))
            caplog.clear()
            for _ in range(25_001):
                actor.on_trade_tick(tick(START + 4 * P + 1))
            records.append([(r.levelno, r.getMessage()) for r in caplog.records])
    assert len(records[0]) >= 3
    assert records[0] == records[1]


@pytest.mark.parametrize('raises', [False, True])
def test_snapshot_subscriber_observes_same_transition_state(tmp_path, raises):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    observed = [[], []]

    def reference_state():
        active = reference._calc._active['5m']
        return reference._calc._pending_count, active.period_start_ms if active else None

    def native_state():
        state = native._engine.footprint_state()
        active = state[0][0]
        return state[2], active[0] if active else None

    def subscriber(index, state):
        def publish(data_type, data):
            observed[index].append(state())
            if raises:
                raise RuntimeError('subscriber failure')
        return publish

    reference.publish_data = subscriber(0, reference_state)
    # Nautilus Actor methods are overridden on a subclass rather than an instance.
    class CaptureNative(NativeEngineActor):
        def publish_data(self, data_type, data):
            subscriber(1, native_state)(data_type, data)
    native = CaptureNative(RecordingRegistry(), data_dir=tmp_path, replay_start_ms=START, slot='footprint')
    native._engine.footprint_seed(START)
    for value in (tick(START + 1), tick(START + P + 1001)):
        reference.on_trade_tick(value)
        native.on_trade_tick(value)
    for actor in (reference, native):
        if raises:
            with pytest.raises(RuntimeError, match='subscriber failure'):
                actor.on_bar(bar(START + P))
        else:
            actor.on_bar(bar(START + P))
    assert observed[0] == observed[1] == [(1, None)]
    assert reference_state() == native_state()


def test_long_empty_gap_keeps_host_state_bounded_and_matches_python(tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    class CaptureNative(NativeEngineActor):
        def publish_data(self, data_type, data):
            self.published += 1

    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    published = []
    reference.publish_data = lambda data_type, data: published.append(data.tf)
    registry = RecordingRegistry()
    native = CaptureNative(registry, data_dir=tmp_path, replay_start_ms=START, slot='footprint')
    native.published = 0
    native._engine.footprint_seed(START)
    for actor in (reference, native):
        actor.on_trade_tick(tick(START + 1))
    assert_writes_equal(registry.writes, reference._registry.writes)
    for n in range(1, 2001):
        for tf, duration in (('5m', P), ('15m', 3*P), ('1h', 12*P), ('4h', 48*P), ('1D', 288*P)):
            end = START + n * P
            if end % duration:
                continue
            value = bar(end, tf)
            value.ts_init = value.ts_event - 1
            registry.writes.clear()
            reference._registry.writes.clear()
            reference.on_bar(value)
            native.on_bar(value)
            assert_writes_equal(registry.writes, reference._registry.writes)
            state = native._engine.footprint_state()
            assert state[2] == reference._calc._pending_count == 0
            assert len(state[9]) == 0
            assert [b is None for b in state[0]] == [reference._calc._active[t] is None for t in ('5m', '15m', '1h', '4h', '1D')]
            assert [len(v) for v in state[7]] == [len(reference._calc.naked_vpoc_tracker._vpocs[t]) for t in ('5m', '15m', '1h', '4h', '1D')]
    assert native.published == len(published)
    assert len(native._engine.__getstate__()) < 100_000
    registry.writes.clear()
    reference._registry.writes.clear()
    for actor in (reference, native):
        actor.on_trade_tick(tick(START + 2000*P + 1))
    assert_writes_equal(registry.writes, reference._registry.writes)


def test_snapshot_observes_registry_before_recovered_writes(tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    class CaptureNative(NativeEngineActor):
        def publish_data(self, data_type, data):
            self.snapshot_writes = list(self._registry.writes)

    reference = Actor(FootprintCalculator)
    reference._registry = RecordingRegistry()
    observed = []
    reference.publish_data = lambda data_type, data: observed.append(list(reference._registry.writes))
    registry = RecordingRegistry()
    native = CaptureNative(registry=registry, data_dir=tmp_path, replay_start_ms=START, slot="footprint")
    native._engine.footprint_seed(START)
    for value in (tick(START + 1), tick(START + P + 1001)):
        reference.on_trade_tick(value)
        native.on_trade_tick(value)
    reference._registry.writes.clear()
    registry.writes.clear()
    value = bar(START + P, "5m")
    reference.on_bar(value)
    native.on_bar(value)
    assert len(observed) == 1
    assert len(observed[0]) == 43
    assert len(registry.writes) == 50
    assert_writes_equal(native.snapshot_writes, observed[0])
    assert_writes_equal(registry.writes, reference._registry.writes)
