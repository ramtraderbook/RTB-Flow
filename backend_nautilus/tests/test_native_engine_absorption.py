"""Absorption parity contract before the native slot exists.

absorption_seed(tf, klines, replay_start_ms) applies seed_history's bounded,
ordered close-time filter and per-TF idempotence. absorption_on_trade(ts_ms,
price, size, is_buyer_maker) returns ordered writes. absorption_on_bar(tf,
ts_event_ns, ts_init_ns) returns ordered writes followed by
('__data__', AbsorptionSnapshot constructor kwargs). absorption_state() maps
TFs to get_all_indicators. The Python actor reads no other registry keys,
consumes no Data objects, and has no calendar timers.
"""
import pickle
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.orderflow.absorption import TIMEFRAMES
from backend_nautilus.indicators.orderflow.absorption_actor import AbsorptionActor, AbsorptionSnapshot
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
    actor = AbsorptionActor(registry, replay_start_ms=START)
    actor.publish_data = lambda *_: None
    return actor, registry, IndicatorEngine()


def trade(actor, registry, engine, ts, price=95000., size=1., seller=False, ns=None):
    value = tick(ts, price)
    value.size = size
    value.aggressor_side = AggressorSide.SELLER if seller else AggressorSide.BUYER
    if ns is not None:
        value.ts_event = ns
    registry.events.clear()
    actor.on_trade_tick(value)
    assert_writes_equal(engine.absorption_on_trade(value.ts_event // 1_000_000, price, size, seller), registry.events)


def close(actor, registry, engine, ts, tf):
    value = bar(ts, tf)
    captured = []

    class CaptureSnapshot(AbsorptionSnapshot):
        def __new__(cls, **kwargs):
            captured.append(kwargs.copy())
            return super().__new__(cls, **kwargs)

    registry.events.clear()
    actor.publish_data = lambda *_: registry.events.append(('__data__', captured[-1]))
    with patch('backend_nautilus.indicators.orderflow.absorption_actor.AbsorptionSnapshot', CaptureSnapshot):
        actor.on_bar(value)
    assert_writes_equal(engine.absorption_on_bar(tf, value.ts_event, value.ts_init), registry.events)


def seed_rows(tf):
    period = TIMEFRAMES[tf] * 1000
    return [dict(open_time_ms=START - (7 - i) * period, volume=10. + i,
                 taker_buy_base_vol=6. + i, open=100., close=100.1)
            for i in range(7)] + [dict(open_time_ms=START, volume=100.,
                                      taker_buy_base_vol=100., open=100., close=101.)]


def test_trade_order_and_throttle_after_seed():
    actor, registry, engine = pair()
    for tf in TIMEFRAMES:
        rows = seed_rows(tf)
        actor.seed_history(tf, rows, START)
        engine.absorption_seed(tf, rows, START)
    for i, offset in enumerate((0, 1, 999, 1000, 1001, 1999, 2000)):
        trade(actor, registry, engine, START + offset, 100. + i * .001, 2. + i, bool(i % 2))
        assert len(registry.events) == (10 if offset in (0, 1000, 2000) else 0)


@pytest.mark.parametrize('tf', list(TIMEFRAMES))
def test_bars_and_empty_bars(tf):
    actor, registry, engine = pair()
    period = TIMEFRAMES[tf] * 1000
    close(actor, registry, engine, START, tf)
    for i in range(25):
        trade(actor, registry, engine, START + i * period + 1, 100. + i % 2 * .01, i + 1., bool(i % 3))
        close(actor, registry, engine, START + (i + 1) * period, tf)
    assert_writes_equal([(tf, engine.absorption_state()[tf])], [(tf, actor._calc.get_all_indicators(tf))])
    assert registry.events[-1][1]['tf'] == tf
    close(actor, registry, engine, START + 26 * period, tf)


def test_full_on_start_seed_and_idempotence(monkeypatch):
    actor, registry, engine = pair()
    calls = []
    monkeypatch.setattr(AbsorptionActor, 'subscribe_trade_ticks', lambda self, instrument: calls.append('trade'))
    monkeypatch.setattr(AbsorptionActor, 'subscribe_bars', lambda self, bt: calls.append('bar'))
    def aggregate(_data_dir, start, interval, **kwargs):
        tf = next(tf for tf, seconds in TIMEFRAMES.items() if seconds * 1000 == interval)
        return [dict(timestamp=r['open_time_ms'], volume=r['volume'], taker_buy_volume=r['taker_buy_base_vol'],
                     open=r['open'], close=r['close']) for r in seed_rows(tf)]
    monkeypatch.setattr('backend_nautilus.data.klines.aggregate_klines', aggregate)
    actor.on_start()
    assert calls == ['trade'] + ['bar'] * 5
    for tf, seconds in TIMEFRAMES.items():
        rows = seed_rows(tf)
        engine.absorption_seed(tf, rows, START)
        actor.seed_history(tf, rows, START)
        engine.absorption_seed(tf, rows, START)
        close(actor, registry, engine, START + seconds * 1000, tf)


def test_checkpoint_mid_window():
    actor, registry, engine = pair()
    for tf in TIMEFRAMES:
        rows = seed_rows(tf)
        actor.seed_history(tf, rows, START)
        engine.absorption_seed(tf, rows, START)
    for i in range(5):
        trade(actor, registry, engine, START + i * 250, 100. + i * .01, i + 1.)
    close(actor, registry, engine, START + 1100, '5m')
    engine = pickle.loads(pickle.dumps(engine))
    for i in range(5):
        trade(actor, registry, engine, START + 1200 + i * 250, 100., i + 1., True)
    for tf, seconds in TIMEFRAMES.items():
        close(actor, registry, engine, START + seconds * 1000, tf)


def test_malformed_checkpoint():
    engine = IndicatorEngine()
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('absorption')] = ()
    with pytest.raises(ValueError, match='invalid absorption state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


@pytest.mark.parametrize('ts,price,size', [
    (0, 100., 1.), (START + 1, float('nan'), 1.),
    (START + 1, float('inf'), 1.), (START + 1, -float('inf'), 1.),
    (START + 1, 100., float('nan')), (START + 1, 100., float('inf')),
    (START + 1, 100., -float('inf')), (START + 1, 100., 0.),
    (START + 1, -0.0, -0.0),
])
def test_edge_trade(ts, price, size):
    actor, registry, engine = pair()
    value = tick(ts, price)
    value.size = size
    def outcome(call):
        try:
            return ('ok', call())
        except Exception as exc:
            return ('error', type(exc), str(exc))
    expected = outcome(lambda: actor.on_trade_tick(value))
    actual = outcome(lambda: engine.absorption_on_trade(ts, price, size, False))
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)
        close(actor, registry, engine, ts + 300000, '5m')


@pytest.mark.parametrize('offset', [-1000, -501, -500, -128, -1, 1, 999999])
def test_submillisecond_midnight(offset):
    actor, registry, engine = pair()
    boundary = int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp()) * 1_000_000_000
    for ns in (boundary - 2_000_000_000, boundary + offset, boundary + 1_000_000_000):
        trade(actor, registry, engine, ns // 1_000_000, 100., 2., ns=ns)
    close(actor, registry, engine, boundary // 1_000_000 + 300000, '5m')


def test_host_lifecycle_seed_publication_and_resume(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = AbsorptionActor(left, data_dir=tmp_path, replay_start_ms=START)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='absorption', replay_start_ms=START)
    calls, snapshots = [], []
    for cls in (AbsorptionActor, NativeEngineActor):
        monkeypatch.setattr(cls, 'subscribe_trade_ticks', lambda self, instrument: calls.append('trade'))
        monkeypatch.setattr(cls, 'subscribe_bars', lambda self, bt: calls.append('bar'))
    def aggregate(_data_dir, start, interval, **kwargs):
        tf = next(tf for tf, seconds in TIMEFRAMES.items() if seconds * 1000 == interval)
        return [dict(timestamp=r['open_time_ms'], volume=r['volume'], taker_buy_volume=r['taker_buy_base_vol'],
                     open=r['open'], close=r['close']) for r in seed_rows(tf)]
    monkeypatch.setattr('backend_nautilus.data.klines.aggregate_klines', aggregate)
    captured = []
    class CaptureSnapshot(AbsorptionSnapshot):
        def __new__(cls, **kwargs):
            captured.append(kwargs.copy())
            return super().__new__(cls, **kwargs)
    monkeypatch.setattr('backend_nautilus.indicators.orderflow.absorption_actor.AbsorptionSnapshot', CaptureSnapshot)
    monkeypatch.setattr('backend_nautilus.indicators.native_engine_actor.AbsorptionSnapshot', CaptureSnapshot, raising=False)
    actor.publish_data = lambda dt, snap: snapshots.append(('python', dt, captured[-1], list(left.events)))
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda self, dt, snap: snapshots.append(('native', dt, captured[-1], list(right.events))))
    actor.on_start(); host.on_start()
    assert calls == (['trade'] + ['bar'] * 5) * 2
    for i in range(6):
        value = tick(START + i * 250, 100. + i * .01)
        actor.on_trade_tick(value); host.on_trade_tick(value)
    host._engine = pickle.loads(pickle.dumps(host._engine))
    for tf, seconds in TIMEFRAMES.items():
        value = bar(START + seconds * 1000, tf)
        actor.on_bar(value); host.on_bar(value)
    assert_writes_equal(right.events, left.events)
    assert len(snapshots) == 10
    for expected, actual in zip(snapshots[::2], snapshots[1::2]):
        assert expected[0] == 'python' and actual[0] == 'native'
        assert expected[1] == actual[1]
        assert_writes_equal([('data', actual[2]), ('before', actual[3])],
                            [('data', expected[2]), ('before', expected[3])])


@pytest.mark.parametrize('open_time', [2**63 - 1, 10**19, 1e308, 10**400])
def test_seed_future_huge_timestamps_match_python(open_time, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = AbsorptionActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='absorption')
    rows = [{'open_time_ms': open_time}] * 5
    actor.seed_history('5m', rows, 300000)
    host.seed_history('5m', rows, 300000)
    value = tick(1000, 100.)
    actor.on_trade_tick(value); host.on_trade_tick(value)
    assert_writes_equal(right.events, left.events)
    assert right.events == []


@pytest.mark.parametrize('rows', [[], [{}], [{'volume': 'bad'}], [{'open_time_ms': 'bad'}], [{'open_time_ms': 10**400}]])
def test_unknown_timeframe_seed_error_precedence(rows, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    actor = AbsorptionActor(RecordingRegistry(), data_dir=tmp_path)
    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='absorption')
    def outcome(obj):
        try:
            obj.seed_history('7m', rows, 300000)
            return ('ok',)
        except Exception as exc:
            return (type(exc), str(exc))
    assert outcome(host) == outcome(actor)
    assert outcome(host) == outcome(actor)


def test_unknown_seed_empty_is_idempotent_after_checkpoint():
    engine = IndicatorEngine()
    engine.absorption_seed('7m', [], 300000)
    engine = pickle.loads(pickle.dumps(engine))
    engine.absorption_seed('7m', [{}], 300000)


def test_checkpoint_rejects_canonical_unknown_timeframe_and_valid_restore_seeds():
    engine = IndicatorEngine()
    state = list(pickle.loads(engine.__getstate__()))
    index = engine.checkpoint_slot_names().index('absorption')
    absorption = list(state[index])
    absorption[4] = ['5m']
    state[index] = tuple(absorption)
    with pytest.raises(ValueError, match='invalid absorption state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))

    actor, registry, engine = pair()
    engine = pickle.loads(pickle.dumps(engine))
    rows = [{}] * 5
    actor.seed_history('5m', rows, 300000)
    engine.absorption_seed('5m', rows, 300000)
    trade(actor, registry, engine, 1000, 100., 1.)
    assert len(registry.events) == 2


def test_legacy_absorption_checkpoint_shape_restores():
    engine = IndicatorEngine()
    state = list(pickle.loads(engine.__getstate__()))
    index = engine.checkpoint_slot_names().index('absorption')
    state[index] = state[index][:4]
    engine.__setstate__(pickle.dumps(tuple(state)))
    assert engine.absorption_state()['5m']['absorption_buy_5m'] is False


def test_native_close_tick_is_processed_by_host(tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = AbsorptionActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='absorption')
    actor.publish_data = lambda *_: None
    host.publish_data = lambda *_: None
    for i in range(5):
        value = bar(i * 300000, '5m')
        actor.on_bar(value); host.on_bar(value)
    left.events.clear(); right.events.clear()
    value = tick(1000, 100.)
    value.size = 2.
    value.trade_id = 'NATIVE-CLOSE-1000000000'
    actor.on_trade_tick(value); host.on_trade_tick(value)
    assert left.events
    assert_writes_equal(right.events, left.events)
    assert_writes_equal([('state', host._engine.absorption_state())], [('state', {tf: actor._calc.get_all_indicators(tf) for tf in TIMEFRAMES})])
