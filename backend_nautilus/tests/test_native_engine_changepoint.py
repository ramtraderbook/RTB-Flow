"""Changepoint native parity contract (slot not implemented yet).

changepoint_seed() marks all timeframes warm without reading klines or emitting
writes; changepoint_on_trade(ts_ns, price, size) returns no writes.
changepoint_on_bar(tf, ts_ns, delta) consumes the value read from delta_<tf>
*before* borrowing the engine, updates on every bar even when publication is
throttled, and returns ordered writes. changepoint_state() is checkpointable.
The host subscribes to trades and all five bars, does not schedule a timer,
publish Data, load files or consume live inputs. Missing/non-finite delta is
converted to zero by the actor; no Python callback occurs under engine borrow.
"""
import math
import pickle
import struct
from datetime import datetime, timezone

import pytest
from nautilus_trader.model.data import Bar
from nautilus_trader.model.objects import Price, Quantity

from backend_nautilus.indicators.orderflow.changepoint_actor import ChangepointActor
from backend_nautilus.indicators.orderflow.changepoint import CHANGEPOINT_MAX_RUN_LENGTH
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor, _changepoint_delta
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


def outcome(fn):
    try:
        return ('ok', fn())
    except Exception as exc:
        return ('error', type(exc), str(exc))


def compare(registry, python_call, native_call):
    registry.events.clear()
    expected = outcome(python_call)
    actual = outcome(native_call)
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)


@pytest.fixture
def pair(monkeypatch):
    registry = RecordingRegistry()
    actor = ChangepointActor(registry)
    engine = IndicatorEngine()
    monkeypatch.setattr(ChangepointActor, 'subscribe_trade_ticks', lambda *_: None)
    monkeypatch.setattr(ChangepointActor, 'subscribe_bars', lambda *_: None)
    actor.on_start()
    assert all(actor._is_warmed_up.values())
    assert_writes_equal(engine.changepoint_seed(), registry.events)
    return actor, registry, engine


def trade(pair, ns, price=100.0, size=1.0):
    actor, registry, engine = pair
    value = tick(ns // 1_000_000, price)
    value.ts_event = ns
    value.size = size
    compare(registry, lambda: actor.on_trade_tick(value),
            lambda: engine.changepoint_on_trade(ns, price, size))


def close(pair, tf, ns, delta=None, empty=False):
    actor, registry, engine = pair
    value = bar(ns // 1_000_000, tf)
    value.ts_event = ns
    if empty:
        p = Price.from_str('100')
        value = Bar(value.bar_type, p, p, p, p, Quantity.from_str('0'), ns, ns)
    registry.set('delta_' + tf, delta)
    compare(registry, lambda: actor.on_bar(value),
            lambda: engine.changepoint_on_bar(tf, ns, _changepoint_delta(delta)))


def test_ordered_bars_throttle_updates_and_trades(pair):
    for i in range(35):
        for tf in TFS:
            close(pair, tf, (START + i * 250) * 1_000_000, (-1.0)**i * i)
            trade(pair, (START + i * 250) * 1_000_000)
    # Subsequent publication detects posterior updates hidden by throttle.
    for tf in TFS:
        close(pair, tf, (START + 20_000) * 1_000_000, 42.0)


@pytest.mark.parametrize('tf', TFS)
def test_empty_and_missing_delta_bars(pair, tf):
    for i in range(25):
        close(pair, tf, (START + i * 1000) * 1_000_000, None, empty=True)


@pytest.mark.parametrize('delta', [None, 'bad', '1.25', float('nan'), float('inf'),
                                    -float('inf'), -0.0, 0.0, 1e100])
def test_degraded_delta(pair, delta):
    for i in range(8):
        close(pair, '5m', (START + i * 1000) * 1_000_000, delta)


@pytest.mark.parametrize('ns,price,size', [(0, 100.0, 1.0), (2**64-1, 100.0, 1.0),
    (START*1_000_000, float('nan'), 1.0), (START*1_000_000, float('inf'), 1.0),
    (START*1_000_000, -float('inf'), 1.0), (START*1_000_000, 100.0, float('nan')),
    (START*1_000_000, 100.0, float('inf')), (START*1_000_000, 100.0, -float('inf')),
    (START*1_000_000, -0.0, -0.0)])
def test_trade_edges(pair, ns, price, size):
    trade(pair, ns, price, size)


@pytest.mark.parametrize('offset', [-1000, -501, -500, -128, -1, 1, 999])
def test_midnight_ns(pair, offset):
    midnight = int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp()) * 1_000_000_000
    for tf in TFS:
        close(pair, tf, midnight + offset, 1.0)
        close(pair, tf, midnight + offset + 1_000_000_000, -1.0)


@pytest.mark.parametrize('ns', [0, 1, 2**64-1])
def test_bar_timestamp_boundaries(pair, ns):
    for tf in TFS:
        close(pair, tf, ns, -0.0)


def test_checkpoint_roundtrip(pair):
    for i in range(20):
        close(pair, '5m', (START + i * 1000) * 1_000_000, i)
    actor, registry, engine = pair
    before = engine.changepoint_state()
    engine = pickle.loads(pickle.dumps(engine))
    assert_writes_equal([('state', engine.changepoint_state())], [('state', before)])
    resumed = actor, registry, engine
    for i in range(20, 40):
        close(resumed, '5m', (START + i * 1000) * 1_000_000, i)


def test_long_posterior_fold_and_checkpoint(pair):
    actor, registry, engine = pair
    tf = '5m'
    limit = CHANGEPOINT_MAX_RUN_LENGTH
    resumed = negative = None
    folds = []

    def exact(actual, expected, observation, lane):
        assert len(actual) == len(expected), (observation, lane, actual, expected)
        for index, (got, want) in enumerate(zip(actual, expected)):
            assert got[0] == want[0], (observation, lane, index, got, want)
            a, b = got[1], want[1]
            same = type(a) is type(b) and (
                struct.pack('!d', a) == struct.pack('!d', b)
                if type(a) is float else a == b
            )
            assert same, (observation, lane, index, got[0], a, b)

    # 100 ms bars deliberately update the posterior between publications;
    # switch to 1 s immediately before the first fold to publish each boundary.
    for i in range(1, limit + 5):
        ns = (START + (i * 100 if i <= limit - 1 else
                       (limit - 1) * 100 + (i - limit + 1) * 1000)) * 1_000_000
        delta = ((i * 37) % 29 - 14) / 8.0
        state = actor._calc._states.get(tf)
        pre_len = len(state.logp) if state else 1
        if pre_len + 1 > limit + 1:
            g = [state.logp[r] + actor._calc._log_predictive(
                delta, state.mu[r], state.kappa[r], state.alpha[r], state.beta[r])
                for r in range(pre_len)]
            tail = [v + actor._calc._log_1mh for v in g[limit - 1:]]
            assert len(tail) == 2 and all(math.isfinite(v) for v in tail)
            assert tail[0] != tail[1]
            folds.append(i)
            if resumed is None:
                assert state.n_obs == limit and pre_len == limit + 1
                checkpoint = pickle.dumps(engine)
                resumed = IndicatorEngine()
                resumed.__setstate__(checkpoint_state := engine.__getstate__())
                assert checkpoint_state == pickle.loads(checkpoint).__getstate__()
                negative = IndicatorEngine()
                negative.__setstate__(checkpoint_state)
        registry.set('delta_' + tf, delta)
        registry.events.clear()
        value = bar(ns // 1_000_000, tf)
        actor.on_bar(value)
        expected = list(registry.events)
        actual = engine.changepoint_on_bar(tf, ns, delta)
        exact(actual, expected, i, 'continuous')
        if resumed is not None:
            exact(resumed.changepoint_on_bar(tf, ns, delta), expected, i, 'resumed')
            altered = negative.changepoint_on_bar(tf, ns, delta + 100.0)
            if i == folds[0]:
                assert altered != expected  # output sensitivity to the boundary input
        posterior = engine.changepoint_state()['posterior'][0]
        assert posterior[5] == i
        assert len(posterior[0]) == min(i + 1, limit + 1)
        assert len(actor._calc._states[tf].logp) == len(posterior[0])
        if folds and i >= folds[0]:
            assert [key for key, _ in expected] == [
                'changepoint_prob_5m', 'changepoint_detected_5m',
                'changepoint_run_length_5m']
            assert [type(v) for _, v in expected] == [float, bool, int]
    assert folds == list(range(limit + 1, limit + 5))


def test_malformed_checkpoint_by_slot_name():
    engine = IndicatorEngine()
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('changepoint')] = ()
    with pytest.raises(ValueError, match='invalid changepoint state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


def test_host_degraded_list_advances_posterior(tmp_path):
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = ChangepointActor(left)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='changepoint')
    for i, delta in enumerate(([1], 3.0, [])):
        left.set('delta_5m', delta)
        right.set('delta_5m', delta)
        value = bar(START + i * 1000, '5m')
        actor.on_bar(value)
        host.on_bar(value)
        assert_writes_equal(right.events, left.events)
    assert host._engine.changepoint_state()['posterior'][0][5] == 3


def test_host_start_resume_and_no_published_data(monkeypatch, tmp_path):
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = ChangepointActor(left)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='changepoint')
    calls, published = [], []
    for cls in (ChangepointActor, NativeEngineActor):
        monkeypatch.setattr(cls, 'subscribe_trade_ticks', lambda self, inst: calls.append(('trade', inst)))
        monkeypatch.setattr(cls, 'subscribe_bars', lambda self, bt: calls.append(('bar', bt)))
        monkeypatch.setattr(cls, 'publish_data', lambda self, *args: published.append(args))
    actor.on_start(); host.on_start()
    assert [x[0] for x in calls] == ['trade'] + ['bar'] * 5 + ['trade'] + ['bar'] * 5
    assert all(actor._is_warmed_up.values())
    assert_writes_equal(right.events, left.events)
    assert left.events == []
    for i in range(20):
        tf = TFS[i % len(TFS)]
        left.set('delta_' + tf, i); right.set('delta_' + tf, i)
        value = bar(START + i * 1000, tf)
        actor.on_bar(value); host.on_bar(value)
        actor.on_trade_tick(tick(START + i * 1000, 100))
        host.on_trade_tick(tick(START + i * 1000, 100))
        assert_writes_equal(right.events, left.events)
    checkpoint = pickle.dumps(host._engine)
    resumed_registry = RecordingRegistry()
    resumed = NativeEngineActor(resumed_registry, data_dir=tmp_path, slot='changepoint')
    resumed.on_start()
    assert_writes_equal(resumed_registry.events, [])  # pre-restore on_start
    resumed._engine = pickle.loads(checkpoint)
    left.events.clear(); resumed_registry.events.clear()
    for tf in TFS:
        left.set('delta_' + tf, -2.0); resumed_registry.set('delta_' + tf, -2.0)
        value = bar(START + 30_000, tf)
        actor.on_bar(value); resumed.on_bar(value)
        assert_writes_equal(resumed_registry.events, left.events)
    assert published == []
