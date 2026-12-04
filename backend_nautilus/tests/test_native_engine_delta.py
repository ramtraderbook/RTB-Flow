"""Delta actor parity contract, before the native methods exist.

 delta_seed(tf, klines) receives the mapped rows from the actor's on_start.
 delta_on_trade(ts_ms, price, size, is_buyer_maker) returns ordered writes;
 there is no trade throttle and the actor reads no registry values.
 delta_on_bar(tf, ts_event_ns, ts_init_ns) returns ordered writes, followed by
 ('__data__', constructor_kwargs) at the DeltaSnapshot publication position.
 Bars read no OHLCV or registry values. delta_state() returns per-TF indicator
 dictionaries. The engine/host must reproduce the actor's UTC daily timer and
 trade/bar day-crossing fallback, including after checkpoint restore.
"""
import pickle
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.orderflow.delta import DELTA_ACCUM_BARS_BY_TF, TIMEFRAMES
from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor, DeltaSnapshot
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
    actor = DeltaActor(registry, replay_start_ms=START)
    actor.publish_data = lambda *_: None
    return actor, registry, IndicatorEngine()


def trade(actor, registry, engine, ts, price=95000.0, size=1.0, seller=False):
    value = tick(ts, price)
    value.size = size
    value.aggressor_side = AggressorSide.SELLER if seller else AggressorSide.BUYER
    registry.events.clear()
    actor.on_trade_tick(value)
    assert_writes_equal(engine.delta_on_trade(ts, price, size, seller), registry.events)


def close(actor, registry, engine, ts, tf):
    value = bar(ts, tf)
    captured = []

    class CaptureSnapshot(DeltaSnapshot):
        def __new__(cls, **kwargs):
            captured.append(kwargs.copy())
            return super().__new__(cls, **kwargs)

    registry.events.clear()
    actor.publish_data = lambda *_: registry.events.append(('__data__', captured[-1]))
    with patch('backend_nautilus.indicators.orderflow.delta_actor.DeltaSnapshot', CaptureSnapshot):
        actor.on_bar(value)
    assert_writes_equal(engine.delta_on_bar(tf, value.ts_event, value.ts_init), registry.events)


def test_trade_order_without_throttle():
    actor, registry, engine = pair()
    for i, offset in enumerate((0, 1, 249, 250, 251, 499, 500)):
        trade(actor, registry, engine, START + offset, 95000 + i, 0.125, bool(i % 2))
        assert [key for key, _ in registry.events] == [f'delta_current_{tf}' for tf in TIMEFRAMES]


@pytest.mark.parametrize('tf', list(TIMEFRAMES))
def test_horizon_and_snapshot(tf):
    actor, registry, engine = pair()
    period = TIMEFRAMES[tf] * 1000
    for i in range(DELTA_ACCUM_BARS_BY_TF[tf] + 12):
        trade(actor, registry, engine, START + i * period + 1, size=0.25 + i % 3, seller=bool(i % 2))
        close(actor, registry, engine, START + (i + 1) * period, tf)
    assert_writes_equal([(tf, engine.delta_state()[tf])], [(tf, actor._delta_calc.get_all_indicators(tf))])
    assert registry.events[-1][1]['timeframe'] == tf


def test_full_on_start_seed_lifecycle(monkeypatch):
    actor, registry, engine = pair()
    calls = []
    for name in ('_setup_bar_types', '_subscribe_all', '_schedule_daily_reset'):
        monkeypatch.setattr(actor, name, lambda name=name: calls.append(name))
    monkeypatch.setattr(actor, '_load_klines_df', lambda now: object())
    rows = [dict(open_time=START - 60000, volume=4.0, taker_buy_volume=3.0),
            dict(open_time=START - 120000, volume=2.0, taker_buy_volume=0.5)]
    monkeypatch.setattr(actor, '_resample_klines', lambda *args, **kwargs: rows)
    actor.on_start()
    assert calls == ['_setup_bar_types', '_subscribe_all', '_schedule_daily_reset']
    assert all(actor._is_warmed_up.values())
    for tf, seconds in TIMEFRAMES.items():
        engine.delta_seed(tf, [dict(timestamp=r['open_time'], volume=r['volume'],
                                    taker_buy_base_vol=r['taker_buy_volume']) for r in rows])
        close(actor, registry, engine, START + seconds * 1000, tf)


def test_empty_bars():
    actor, registry, engine = pair()
    for tf, seconds in TIMEFRAMES.items():
        close(actor, registry, engine, START + seconds * 1000, tf)
        assert registry.get(f'delta_dominance_{tf}') == 'NEUTRAL'


@pytest.mark.parametrize('date', ['2026-01-03', '2026-01-05', '2026-04-01'])
def test_checkpoint_resume_day_crossing(date):
    boundary = int(datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp() * 1000)
    actor, registry, engine = pair()
    trade(actor, registry, engine, boundary - 1000, size=2)
    close(actor, registry, engine, boundary, '5m')
    trade(actor, registry, engine, boundary - 1, size=1)
    engine = pickle.loads(pickle.dumps(engine))
    trade(actor, registry, engine, boundary + 1000, size=3, seller=True)
    for tf, seconds in TIMEFRAMES.items():
        close(actor, registry, engine, boundary + seconds * 1000, tf)


def test_rejects_malformed_delta_checkpoint():
    engine = IndicatorEngine()
    engine.delta_seed('5m', [])
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('delta')] = ()
    with pytest.raises(ValueError, match='invalid delta state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


@pytest.mark.parametrize('ts,price,size', [
    (0, 95000.0, 1.0), (START + 1, float('nan'), 1.0),
    (START + 1, float('inf'), 1.0), (START + 1, -float('inf'), 1.0),
    (START + 1, 95000.0, float('nan')), (START + 1, 95000.0, float('inf')),
    (START + 1, 95000.0, -float('inf')), (START + 1, 95000.0, 0.0),
])
def test_edge_trade_and_bar(ts, price, size):
    actor, registry, engine = pair()
    value = tick(ts, price)
    value.size = size

    def outcome(call):
        try:
            return ('ok', call())
        except Exception as exc:
            return ('error', type(exc), str(exc))

    expected = outcome(lambda: actor.on_trade_tick(value))
    actual = outcome(lambda: engine.delta_on_trade(ts, price, size, False))
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)
        close(actor, registry, engine, ts + 300000, '5m')


def test_host_seed_and_snapshot_flow_ema(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    from backend_nautilus.indicators.orderflow.flow_ema_actor import FlowEmaActor
    from nautilus_trader.model.identifiers import InstrumentId

    registry = RecordingRegistry()
    host = NativeEngineActor(registry, data_dir=tmp_path, slot='delta', replay_start_ms=START)
    calls = []
    rows = [dict(open_time=START - 60000, volume=4.0, taker_buy_volume=3.0)]
    monkeypatch.setattr(DeltaActor, '_load_klines_df', lambda self, now: object())
    monkeypatch.setattr(DeltaActor, '_resample_klines', lambda self, *args, **kwargs: rows)
    for name in ('_setup_bar_types', '_subscribe_all', '_schedule_daily_reset'):
        monkeypatch.setattr(host, name, lambda name=name: calls.append(name))
    flow = FlowEmaActor(registry, InstrumentId.from_str('BTCUSDT-PERP.BINANCE'))
    snapshots = []
    def publish(data_type, snapshot):
        snapshots.append((data_type, snapshot, list(registry.events)))
        flow.on_data(snapshot)
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda self, dt, snap: publish(dt, snap))
    host.on_start()
    assert calls == ['_setup_bar_types', '_subscribe_all', '_schedule_daily_reset']
    assert all(host._is_warmed_up.values())
    host.on_trade_tick(tick(START + 1, 95000.0))
    host.on_bar(bar(START + 300000, '5m'))
    assert len(snapshots) == 1
    _, snapshot, before = snapshots[0]
    assert isinstance(snapshot, DeltaSnapshot)
    assert snapshot.timeframe == '5m'
    assert len(snapshot.indicators['delta_history_5m']) == 2
    assert before[-1][0] == 'delta_accum_zscore_5m'
    assert registry.get('flow_ema_5m') == snapshot.indicators['delta_5m']


@pytest.mark.parametrize('offset', [-1, -128, -500, -501, -1000])
def test_host_submicrosecond_calendar_parity(monkeypatch, tmp_path, offset):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    left, right = RecordingRegistry(), RecordingRegistry()
    actor = DeltaActor(left, data_dir=tmp_path, replay_start_ms=START)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='delta', replay_start_ms=START)
    actor.publish_data = lambda *_: None
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda *_: None)
    boundary = int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp() * 1e9)
    for obj in (actor, host):
        monkeypatch.setattr(obj, '_schedule_delta_alert', lambda *_: None, raising=False)
        for ns, size in ((boundary - 2_000_000_000, 2), (boundary + offset, 3)):
            value = tick(ns // 1_000_000, 100.0)
            value.ts_event = ns
            value.size = size
            obj.on_trade_tick(value)
        obj.on_bar(bar(boundary // 1_000_000, '5m'))
        obj._on_daily_reset(SimpleNamespace(ts_event=boundary))
        obj.on_bar(bar(boundary // 1_000_000 + 300000, '5m'))
    assert_writes_equal(right.events, left.events)


def test_host_pre_epoch_bar_exception_parity(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = DeltaActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='delta')
    actor.publish_data = lambda *_: None
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda *_: None)
    value = bar(300000, '1D')
    with pytest.raises(OSError) as expected:
        actor.on_bar(value)
    before = host._engine.__getstate__()
    with pytest.raises(type(expected.value)) as actual:
        host.on_bar(value)
    assert str(actual.value) == str(expected.value)
    assert host._engine.__getstate__() == before
    assert right.events == left.events == []


def test_host_daily_timer_after_resume(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    left, right = RecordingRegistry(), RecordingRegistry()
    actor = DeltaActor(left, data_dir=tmp_path, replay_start_ms=START)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='delta', replay_start_ms=START)
    actor.publish_data = lambda *_: None
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda *_: None)
    boundary = int(datetime(2026, 1, 3, tzinfo=timezone.utc).timestamp() * 1000)
    for obj in (actor, host):
        monkeypatch.setattr(obj, '_schedule_delta_alert', lambda *_: None, raising=False)
        obj.on_trade_tick(tick(boundary - 1000, 95000.0))
        obj.on_bar(bar(boundary, '5m'))
        if obj is host:
            obj._engine = pickle.loads(pickle.dumps(obj._engine))
        obj._on_daily_reset(SimpleNamespace(ts_event=boundary * 1000000))
        obj.on_trade_tick(tick(boundary + 1000, 95000.0))
        obj.on_bar(bar(boundary + 300000, '5m'))
    assert_writes_equal(right.events, left.events)
