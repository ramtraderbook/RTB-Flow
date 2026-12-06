"""OISignals native parity contract before the slot exists.

The actor starts with five warmed timeframes, subscribes to trades and bars,
reads no klines and emits no startup writes. Trades are no-ops (no throttle).
Bars read OI at close milliseconds and delta_<tf> from the registry; missing
OI leaves prior values untouched, missing delta becomes 0.0. No Data is
published, no timer is scheduled and there is no separate live injection.

The proposed borrow-free engine API is oi_signals_seed() -> writes,
oi_signals_on_trade(ts_ns, price, size) -> writes,
oi_signals_on_bar(tf, ts_ns, oi, delta, open, close) -> writes, and
 oi_signals_state() -> per-timeframe get_all_indicators dictionaries. The
host reads OI and delta before borrowing the engine; it owns subscriptions
and logging. Seed does not discard calculator history on repeated start.
"""
import pickle
from datetime import datetime, timezone

import pytest
from nautilus_trader.model.data import Bar
from nautilus_trader.model.objects import Price, Quantity

from backend_nautilus.indicators.orderflow.oi_signals_actor import OISignalsActor
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor, _oi_signals_values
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


class Lookup:
    def __init__(self):
        self.values = {}
        self.calls = []

    def get(self, ts):
        self.calls.append(ts)
        return self.values.get(ts // 300000 * 300000)


def outcome(fn):
    try:
        return ('ok', fn())
    except Exception as exc:
        return ('error', type(exc), str(exc))


def compare(expected, actual, writes):
    assert actual[0] == expected[0], (expected, actual)
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert_writes_equal(actual[1], writes)


@pytest.fixture
def pair(monkeypatch, tmp_path):
    registry = RecordingRegistry()
    actor = OISignalsActor(registry, data_dir=tmp_path)
    actor._oi_lookup = Lookup()
    engine = IndicatorEngine()
    monkeypatch.setattr(OISignalsActor, 'subscribe_trade_ticks', lambda *_: None)
    monkeypatch.setattr(OISignalsActor, 'subscribe_bars', lambda *_: None)
    actor.on_start()
    assert all(actor._is_warmed_up.values())
    assert_writes_equal(engine.oi_signals_seed(), registry.events)
    return actor, registry, engine


def trade(actor, registry, engine, ns, price=100.0, size=1.0):
    value = tick(ns // 1000000, 100.0)
    value.ts_event, value.price, value.size = ns, price, size
    registry.events.clear()
    expected = outcome(lambda: actor.on_trade_tick(value))
    actual = outcome(lambda: engine.oi_signals_on_trade(ns, price, size))
    compare(expected, actual, registry.events)


def close(actor, registry, engine, tf, ns, oi, delta, empty=False):
    value = bar(ns // 1000000, tf)
    value.open = 100.0
    value.ts_event = ns
    if empty:
        p = Price.from_str('100')
        value = Bar(value.bar_type, p, p, p, p, Quantity.from_str('0'), ns, ns)
    ms = ns // 1000000
    actor._oi_lookup.values[ms // 300000 * 300000] = oi
    registry.set('delta_' + tf, delta)
    registry.events.clear()
    expected = outcome(lambda: actor.on_bar(value))
    def native_close():
        values = _oi_signals_values(oi, lambda: delta, value)
        return [] if values is None else engine.oi_signals_on_bar(tf, ns, *values)
    actual = outcome(native_close)
    compare(expected, actual, registry.events)
    assert actor._oi_lookup.calls[-1] == ms


def state(actor, engine):
    expected = {tf: actor._calc.get_all_indicators(tf) for tf in TFS}
    assert_writes_equal([('state', engine.oi_signals_state())], [('state', expected)])


def test_ordered_trade_bar_stream_and_checkpoint(pair):
    actor, registry, engine = pair
    base = START * 1000000
    for i in range(35):
        for offset in (0, 1, 499000000, 500000000):
            trade(actor, registry, engine, base + i * 300000000000 + offset)
            assert registry.events == []
        for tf in TFS:
            close(actor, registry, engine, tf, base + i * 300000000000,
                  1000.0 + i * 3, (-1.0 if i % 2 else 1.0) * i)
        if i == 16:
            state(actor, engine)
            engine = pickle.loads(pickle.dumps(engine))
            state(actor, engine)
    close(actor, registry, engine, '5m', base + 36 * 300000000000, None, None)
    assert registry.events == []
    close(actor, registry, engine, '5m', base + 37 * 300000000000, 1100.0, None)
    state(actor, engine)


@pytest.mark.parametrize('tf', TFS)
def test_empty_bar_and_missing_oi(pair, tf):
    actor, registry, engine = pair
    close(actor, registry, engine, tf, START * 1000000, None, None, empty=True)
    assert registry.events == []
    close(actor, registry, engine, tf, (START + 300000) * 1000000, 1000.0, None, empty=True)
    assert len(registry.events) == 9


@pytest.mark.parametrize('ns,price,size', [
    (0, 100.0, 1.0), (2**64 - 1, 100.0, 1.0),
    (START * 1000000, float('nan'), 1.0),
    (START * 1000000, float('inf'), -0.0),
    (START * 1000000, -float('inf'), 0.0),
    (START * 1000000, -0.0, float('nan')),
    (START * 1000000, 100.0, float('inf')),
])
def test_trade_edges(pair, ns, price, size):
    trade(*pair, ns, price, size)


@pytest.mark.parametrize('oi,delta', [(0.0, 0.0), (-0.0, -0.0),
    (float('nan'), 1.0), (float('inf'), -1.0),
    (-float('inf'), float('nan')), (1000.0, float('inf')),
    (1000.0, -float('inf')), (None, None), (1000.0, 'bad')])
def test_external_values(pair, oi, delta):
    actor, registry, engine = pair
    close(actor, registry, engine, '5m', START * 1000000, oi, delta)


@pytest.mark.parametrize('ns', [0, 2**64 - 1] + [
    int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp()) * 1000000000 + offset
    for offset in (-1000, -501, -500, -128, -1, 1, 999)])
def test_bar_timestamp_boundaries(pair, ns):
    actor, registry, engine = pair
    close(actor, registry, engine, '5m', ns, 1000.0, 1.0)


def test_mature_active_squeeze_first_close_after_restore(monkeypatch, tmp_path):
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = OISignalsActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='oi_signals')
    actor._oi_lookup, host._oi_lookup = Lookup(), Lookup()
    for cls in (OISignalsActor, NativeEngineActor):
        monkeypatch.setattr(cls, 'subscribe_trade_ticks', lambda *_: None)
        monkeypatch.setattr(cls, 'subscribe_bars', lambda *_: None)
    actor.on_start(); host.on_start()
    base = START // 300000 * 300000

    def deliver(target, registry, index, oi, close_price):
        ts = base + index * 300000
        target._oi_lookup.values[ts] = oi
        registry.set('delta_5m', 1.0)
        registry.events.clear()
        value = bar(ts, '5m')
        value.open, value.close = 100.0, close_price
        target.on_bar(value)
        return list(registry.events)

    for i in range(23):
        oi = 1000.0 + i if i < 20 else 1019.0 - (i - 19)
        price = 110.0 if i < 20 else 101.0
        expected = deliver(actor, left, i, oi, price)
        actual = deliver(host, right, i, oi, price)
        assert_writes_equal(actual, expected)
        if i == 19:
            assert dict(expected)['oi_alignment_5m'] == 'BULLISH'
            assert dict(expected)['oi_squeeze_5m'] is False
        if i == 22:
            assert dict(expected)['oi_squeeze_5m'] is True
            assert dict(expected)['oi_squeeze_5m_bars'] == 3

    checkpoint = pickle.dumps(host._engine)
    resumed = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='oi_signals')
    resumed._oi_lookup = Lookup()
    resumed.on_start()
    resumed._engine = pickle.loads(checkpoint)
    negative = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='oi_signals')
    negative._oi_lookup = Lookup()
    negative.on_start()
    negative._engine = pickle.loads(checkpoint)
    expected = deliver(actor, left, 23, 1015.0, 101.0)
    actual = deliver(resumed, resumed._registry, 23, 1015.0, 101.0)
    assert_writes_equal(actual, expected)
    assert len(actual) == 9
    assert dict(actual)['oi_squeeze_5m'] is True
    assert dict(actual)['oi_squeeze_5m_bars'] == 4
    assert dict(actual)['oi_shorts_exiting_5m'] is True
    changed = deliver(negative, negative._registry, 23, 1020.0, 101.0)
    assert dict(changed)['oi_squeeze_5m'] is False
    assert dict(changed)['oi_alignment_5m'] == 'BULLISH'
    with pytest.raises(AssertionError):
        assert_writes_equal(changed, expected)


def test_malformed_checkpoint_by_slot_name():
    engine = IndicatorEngine()
    checkpoint = list(pickle.loads(engine.__getstate__()))
    checkpoint[engine.checkpoint_slot_names().index('oi_signals')] = ()
    with pytest.raises(ValueError, match='invalid oi_signals state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(checkpoint)))


def test_host_start_resume_and_external_reads_are_borrow_free(monkeypatch, tmp_path):
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = OISignalsActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='oi_signals')
    actor._oi_lookup, host._oi_lookup = Lookup(), Lookup()
    subscriptions, published = [], []
    for cls in (OISignalsActor, NativeEngineActor):
        monkeypatch.setattr(cls, 'subscribe_trade_ticks', lambda self, x: subscriptions.append(('trade', x)))
        monkeypatch.setattr(cls, 'subscribe_bars', lambda self, x: subscriptions.append(('bar', x)))
        monkeypatch.setattr(cls, 'publish_data', lambda self, *x: published.append(x))
    actor.on_start(); host.on_start()
    assert [x[0] for x in subscriptions] == ['trade'] + ['bar'] * 5 + ['trade'] + ['bar'] * 5
    assert_writes_equal(right.events, left.events)
    assert left.events == []
    base = START // 300000 * 300000
    for i in range(12):
        ts = base + i * 300000
        actor._oi_lookup.values[ts] = host._oi_lookup.values[ts] = 1000.0 + i
        for tf in TFS:
            left.set('delta_' + tf, i); right.set('delta_' + tf, i)
            value = bar(ts, tf)
            value.open = 100.0
            actor.on_trade_tick(tick(ts, 100)); host.on_trade_tick(tick(ts, 100))
            actor.on_bar(value); host.on_bar(value)
            assert_writes_equal(right.events, left.events)
    checkpoint = pickle.dumps(host._engine)
    resumed_registry = RecordingRegistry()
    resumed = NativeEngineActor(resumed_registry, data_dir=tmp_path, slot='oi_signals')
    resumed._oi_lookup = Lookup()
    resumed.on_start()
    assert_writes_equal(resumed_registry.events, [])  # pre-restore startup bucket
    resumed._engine = pickle.loads(checkpoint)
    left.events.clear(); resumed_registry.events.clear()
    ts = base + 13 * 300000
    actor._oi_lookup.values[ts] = resumed._oi_lookup.values[ts] = 1013.0
    for tf in TFS:
        left.set('delta_' + tf, 13); resumed_registry.set('delta_' + tf, 13)
        value = bar(ts, tf)
        value.open = 100.0
        actor.on_bar(value); resumed.on_bar(value)
        assert_writes_equal(resumed_registry.events, left.events)
    assert published == []
