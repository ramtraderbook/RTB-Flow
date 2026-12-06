"""CVD actor parity contract, before the native methods exist.

cvd_seed(tf, klines) receives the actor's mapped and horizon-filtered rows.
cvd_on_trade(ts_ms, price, size, is_buyer_maker) returns ordered writes.
cvd_on_bar(tf, ts_event_ns, ts_init_ns) returns the ordered writes followed
by ('__data__', constructor_kwargs) for the published CVDSnapshot. The actor
reads no OHLCV field on a bar; both timestamps are needed for the snapshot.
cvd_state() returns a dict of the calculator's per-TF indicator dictionaries.
The engine owns calendar advancement, including checkpoint-resumed resets.
"""
import pickle
from datetime import datetime, timezone

import pytest
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.orderflow.cvd import CVD_HISTORY_BARS, TIMEFRAMES
from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor, CVDSnapshot, _reset_horizon_start_ms
from backend_nautilus.indicators.orderflow.delta import DELTA_ACCUM_BARS_BY_TF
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

    def set_snapshot(self, tf, snapshot):
        # Reuse the production adapter's exact explosion and ordering.
        previous = self._store
        self._store = {}
        super().set_snapshot(tf, snapshot)
        writes = list(self._store.items())
        self._store = previous
        for key, value in writes:
            self.set(key, value)


def pair():
    registry = RecordingRegistry()
    actor = CVDActor(registry, replay_start_ms=START)
    actor.publish_data = lambda *_args: None
    return actor, registry, IndicatorEngine()


def trade(actor, registry, engine, ts, price=95000.0, size=1.0, seller=False):
    value = tick(ts, price)
    value.size = size
    value.aggressor_side = AggressorSide.SELLER if seller else AggressorSide.BUYER
    registry.events.clear()
    actor.on_trade_tick(value)
    assert_writes_equal(engine.cvd_on_trade(ts, price, size, seller), registry.events)


def close(actor, registry, engine, ts, tf):
    value = bar(ts, tf)
    from unittest.mock import patch
    captured = []
    class CaptureSnapshot(CVDSnapshot):
        def __new__(cls, **kwargs):
            captured.append(kwargs.copy())
            return super().__new__(cls, **kwargs)
    registry.events.clear()
    actor.publish_data = lambda *_args: registry.events.append(('__data__', captured[-1]))
    with patch('backend_nautilus.indicators.orderflow.cvd_actor.CVDSnapshot', CaptureSnapshot):
        actor.on_bar(value)
    assert_writes_equal(engine.cvd_on_bar(tf, value.ts_event, value.ts_init), registry.events)


@pytest.mark.parametrize('field', [0, 1, 3])
def test_rejects_malformed_cvd_checkpoint(field):
    engine = IndicatorEngine()
    state = list(pickle.loads(engine.__getstate__()))
    cvd = list(state[9])
    cvd[field] = cvd[field][:-1]
    state[9] = tuple(cvd)
    with pytest.raises(ValueError, match='invalid cvd state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


def test_trade_order_and_throttle_boundary():
    actor, registry, engine = pair()
    for i, offset in enumerate((0, 1, 249, 250, 251, 499, 500)):
        trade(actor, registry, engine, START + offset, 95000 + i, 0.125, bool(i % 2))
        assert registry.events == []  # CVD publishes on bars, not trades.


@pytest.mark.parametrize('tf', list(TIMEFRAMES))
def test_bars_cover_accumulation_horizon_and_snapshot(tf):
    assert CVD_HISTORY_BARS[tf] == DELTA_ACCUM_BARS_BY_TF[tf]
    actor, registry, engine = pair()
    period = TIMEFRAMES[tf] * 1000
    for i in range(CVD_HISTORY_BARS[tf] + 2):
        trade(actor, registry, engine, START + i * period + 1, 95000 + (i % 7), 0.25, bool(i % 3))
        close(actor, registry, engine, START + (i + 1) * period, tf)
    expected = actor._cvd_calc.get_all_indicators(tf)
    assert_writes_equal([(tf, engine.cvd_state()[tf])], [(tf, expected)])


@pytest.mark.parametrize('tf', list(TIMEFRAMES))
def test_seed_uses_actor_on_start_horizon_mapping(monkeypatch, tf):
    actor, registry, engine = pair()
    horizon = _reset_horizon_start_ms(tf, START)
    rows = [dict(open_time=horizon - 1, volume=8.0, taker_buy_volume=6.0, close=90.0),
            dict(open_time=horizon, volume=3.0, taker_buy_volume=2.0, close=100.0),
            dict(open_time=horizon + 1, volume=4.0, taker_buy_volume=1.0, close=101.0)]
    monkeypatch.setattr(actor, '_resample_klines', lambda *args, **kwargs: rows)
    actor._seed_tf_from_df(tf, object(), START)
    klines = [dict(timestamp=r['open_time'], volume=r['volume'],
                   taker_buy_base_vol=r['taker_buy_volume'], close=r['close'])
              for r in rows if r['open_time'] >= horizon]
    engine.cvd_seed(tf, klines)
    close(actor, registry, engine, START + TIMEFRAMES[tf] * 1000, tf)


def test_empty_bars_and_snapshot_constructor():
    actor, registry, engine = pair()
    for tf, seconds in TIMEFRAMES.items():
        close(actor, registry, engine, START + seconds * 1000, tf)
        assert registry.events[-1][0] == '__data__'
        assert registry.events[-1][1]['timeframe'] == tf


@pytest.mark.parametrize('date', ['2026-01-02', '2026-01-05', '2026-04-01'])
def test_checkpoint_resume_calendar_resets(date):
    boundary = int(datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp() * 1000)
    actor, registry, engine = pair()
    trade(actor, registry, engine, boundary - 1000, size=2)
    close(actor, registry, engine, boundary, '5m')
    engine = pickle.loads(pickle.dumps(engine))
    trade(actor, registry, engine, boundary + 1000, size=3, seller=True)
    for tf, seconds in TIMEFRAMES.items():
        close(actor, registry, engine, boundary + seconds * 1000, tf)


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
    actual = outcome(lambda: engine.cvd_on_trade(ts, price, size, False))
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)
        close(actor, registry, engine, ts + 300000, '5m')


@pytest.mark.parametrize('group, date, tf', [('daily', '2026-01-03', '5m'), ('weekly', '2026-01-05', '1h'), ('quarterly', '2026-04-01', '4h')])
def test_host_calendar_timer_matches_actor(monkeypatch, tmp_path, group, date, tf):
    from types import SimpleNamespace
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    left, right = RecordingRegistry(), RecordingRegistry()
    actor = CVDActor(left, data_dir=tmp_path, replay_start_ms=START)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='cvd', replay_start_ms=START)
    actor.publish_data = lambda *_args: None
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda *_args: None)
    for obj in (actor, host):
        monkeypatch.setattr(obj, f'_schedule_next_{group}_alert', lambda *_args: None, raising=False)
        boundary = int(datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp() * 1000)
        obj.on_trade_tick(tick(boundary - 1000, 95000.0))
        if obj is host:
            obj._engine = pickle.loads(pickle.dumps(obj._engine))
        getattr(obj, f'_on_{group}_reset_timer')(SimpleNamespace(ts_event=boundary * 1000000))
        obj.on_bar(bar(boundary + TIMEFRAMES[tf] * 1000, tf))
    assert_writes_equal(right.events, left.events)


def test_host_on_start_uses_python_seed_paths(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    left, right = RecordingRegistry(), RecordingRegistry()
    actor = CVDActor(left, data_dir=tmp_path, replay_start_ms=START)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='cvd', replay_start_ms=START)
    rows = [dict(open_time=START, volume=3.0, taker_buy_volume=2.0, close='100.0'),
            dict(open_time=START + 1, volume=4.0, taker_buy_volume=3.0, close='invalid')]
    monkeypatch.setattr(CVDActor, '_load_klines_bounded', lambda *_: object())
    monkeypatch.setattr(CVDActor, '_resample_klines', lambda *_args, **_kwargs: rows)
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda *_args: None)
    actor.publish_data = lambda *_args: None
    for obj in (actor, host):
        for name in ('_setup_bar_types', '_subscribe_all', '_schedule_resets'):
            monkeypatch.setattr(obj, name, lambda: None)
        obj.on_start()
        obj.on_bar(bar(START + 300000, '5m'))
    assert_writes_equal(right.events, left.events)


@pytest.mark.parametrize('offset', [-1, -128, -500, -501, -1000])
def test_host_submicrosecond_calendar_parity(monkeypatch, tmp_path, offset):
    from types import SimpleNamespace
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    left, right = RecordingRegistry(), RecordingRegistry()
    actor = CVDActor(left, data_dir=tmp_path, replay_start_ms=START)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='cvd', replay_start_ms=START)
    actor.publish_data = lambda *_: None
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda *_: None)
    boundary = int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp() * 1e9)
    for obj in (actor, host):
        monkeypatch.setattr(obj, '_schedule_next_daily_alert', lambda *_: None, raising=False)
        for ns, size in ((boundary - 2_000_000_000, 2), (boundary + offset, 3)):
            value = tick(ns // 1_000_000, 100.0)
            value.ts_event = ns
            value.size = size
            obj.on_trade_tick(value)
        obj._on_daily_reset_timer(SimpleNamespace(ts_event=boundary))
        obj.on_bar(bar(boundary // 1_000_000, '5m'))
    assert_writes_equal(right.events, left.events)


def test_host_reads_cross_actor_confluence_at_each_bar(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    expected_registry, actual_registry = RecordingRegistry(), RecordingRegistry()
    actor = CVDActor(expected_registry, data_dir=tmp_path, replay_start_ms=START)
    host = NativeEngineActor(actual_registry, data_dir=tmp_path, slot='cvd', replay_start_ms=START)
    actor.publish_data = lambda *_args: None
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda *_args: None)
    for i, directions in enumerate((('BULLISH', 'BULLISH'), ('BEARISH', 'BEARISH'), (None, 'BULLISH'))):
        for registry in (expected_registry, actual_registry):
            registry.set('cvd_divergence_15m', directions[0])
            registry.set('cvd_divergence_hidden_1h', directions[1])
            registry.events.clear()
        value = bar(START + (i + 1) * 300000, '5m')
        actor.on_bar(value)
        host.on_bar(value)
        assert expected_registry.get('cvd_divergence_bullish_confluence') == (i == 0)
        assert expected_registry.get('cvd_divergence_bearish_confluence') == (i == 1)
        assert_writes_equal(actual_registry.events, expected_registry.events)


def test_host_nan_confluence_publishes_complete_snapshot(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    left, right = RecordingRegistry(), RecordingRegistry()
    actor = CVDActor(left, data_dir=tmp_path, replay_start_ms=START)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='cvd', replay_start_ms=START)
    published = []
    actor.publish_data = lambda *_: published.append('python')
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda *_: published.append('native'))
    for registry in (left, right):
        registry.set('cvd_divergence_1h', float('nan'))
        registry.events.clear()
    value = bar(START + 300000, '5m')
    actor.on_bar(value)
    host.on_bar(value)
    assert_writes_equal(right.events, left.events)
    assert right.get('cvd_divergence_bullish_confluence') is False
    assert right.get('cvd_divergence_bearish_confluence') is False
    assert published == ['python', 'native']


def test_host_pre_epoch_bar_exception_parity(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = CVDActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='cvd')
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


def test_full_on_start_seed_lifecycle(monkeypatch):
    actor, registry, engine = pair()
    calls = []
    for name in ('_setup_bar_types', '_subscribe_all', '_schedule_resets'):
        monkeypatch.setattr(actor, name, lambda name=name: calls.append(name))
    monkeypatch.setattr(actor, '_load_klines_bounded', lambda now: object())
    rows = [dict(open_time=START - 60000, volume=4.0, taker_buy_volume=3.0, close=100.0)]
    monkeypatch.setattr(actor, '_resample_klines', lambda *args, **kwargs: rows)
    actor.on_start()
    assert calls == ['_setup_bar_types', '_subscribe_all', '_schedule_resets']
    for tf in TIMEFRAMES:
        klines = [dict(timestamp=r['open_time'], volume=r['volume'],
                       taker_buy_base_vol=r['taker_buy_volume'], close=r['close'])
                  for r in rows if r['open_time'] >= _reset_horizon_start_ms(tf, START)]
        engine.cvd_seed(tf, klines)
        close(actor, registry, engine, START + TIMEFRAMES[tf] * 1000, tf)
