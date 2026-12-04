"""TechnicalIndicatorsActor parity contract for the not-yet-implemented slot.

technical_seed() reproduces on_start (five bar subscriptions, no writes or
external seed); technical_on_trade(ts_ns, price, size) returns ordered writes,
and technical_on_bar(tf, ts_event, ts_init, open, high, low, close, volume)
returns ordered writes. The host extracts these plain ints and floats from the
Nautilus Bar before borrowing the engine; it never passes the Bar itself.
technical_state(tf) mirrors get_indicators(tf). The host subscribes to the
same five bars, does not subscribe to trades, timers or Data, read external
files or registry values, publish Data, or call Python while engine-borrowed.
Unknown bar types are ignored. Warmup is natural, not kline-seeded.
"""
import pickle
from datetime import datetime, timezone

import pytest
from nautilus_trader.model.data import Bar
from nautilus_trader.model.objects import Price, Quantity

from backend_nautilus.indicators.technical.technical_actor import TechnicalIndicatorsActor, ALL_TFS
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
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


def make_bar(tf, index, ns=None, volume='1'):
    template = bar(START + index * 300000, tf)
    center = 95000 + ((index * 37) % 211) - 105
    p = lambda x: Price.from_str(str(x))
    ts = template.ts_event if ns is None else ns
    return Bar(template.bar_type, p(center), p(center + 10), p(center - 10),
               p(center + (index % 9) - 4), Quantity.from_str(volume), ts, ts)


def outcome(fn):
    try:
        return ('ok', fn())
    except Exception as exc:
        return ('error', type(exc), str(exc))


def compare(expected, actual, registry):
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)


@pytest.fixture
def pair(monkeypatch):
    registry = RecordingRegistry()
    actor = TechnicalIndicatorsActor(registry)
    monkeypatch.setattr(TechnicalIndicatorsActor, 'subscribe_bars', lambda *_: None)
    actor.on_start()
    engine = IndicatorEngine()
    assert_writes_equal(engine.technical_seed(), registry.events)
    return actor, registry, engine


def feed(actor, registry, engine, tf, value):
    registry.events.clear()
    expected = outcome(lambda: actor.on_bar(value))
    args = (tf, value.ts_event, value.ts_init, value.open.as_double(),
            value.high.as_double(), value.low.as_double(), value.close.as_double(),
            value.volume.as_double())
    actual = outcome(lambda: engine.technical_on_bar(*args))
    compare(expected, actual, registry)
    if expected[0] == 'ok':
        assert_writes_equal([('state', engine.technical_state(tf))],
                            [('state', actor.get_indicators(tf))])


@pytest.mark.parametrize('tf', ALL_TFS)
def test_warmup_convergence_and_ordered_bar_writes(pair, tf):
    actor, registry, engine = pair
    # Cross every convergence threshold, including EMA200's 600 bars.
    for i in range(610):
        feed(actor, registry, engine, tf, make_bar(tf, i))
    assert registry.events
    assert actor.get_indicators(tf)[f'ema_{tf}_200'] is not None


def test_interleaved_timeframes_and_empty_bar(pair):
    actor, registry, engine = pair
    for i in range(45):
        for tf in ALL_TFS:
            feed(actor, registry, engine, tf, make_bar(tf, i, volume='0'))


@pytest.mark.parametrize('ts,price,size', [
    (0, 100.0, 1.0), (START * 1000000, float('nan'), 1.0),
    (START * 1000000, float('inf'), 1.0),
    (START * 1000000, -float('inf'), 1.0),
    (START * 1000000, 100.0, float('nan')),
    (START * 1000000, 100.0, float('inf')),
    (START * 1000000, -0.0, -0.0), (2**64 - 1, 100.0, 0.0),
])
def test_unsubscribed_trades_do_not_write(pair, ts, price, size):
    actor, registry, engine = pair
    value = tick(0, price)
    value.ts_event, value.size = ts, size
    registry.events.clear()
    expected = outcome(lambda: actor.on_trade_tick(value))
    actual = outcome(lambda: engine.technical_on_trade(ts, price, size))
    compare(expected, actual, registry)
    assert registry.events == []


@pytest.mark.parametrize('ns', [0, 2**64 - 1] + [
    int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp()) * 10**9 + n
    for n in (-1000, -501, -1, 1, 999)
])
def test_bar_timestamp_boundaries(pair, ns):
    actor, registry, engine = pair
    feed(actor, registry, engine, '5m', make_bar('5m', 0, ns=ns))


def test_checkpoint_roundtrip(pair):
    actor, registry, engine = pair
    for i in range(160):
        for tf in ALL_TFS:
            feed(actor, registry, engine, tf, make_bar(tf, i))
    engine = pickle.loads(pickle.dumps(engine))
    for i in range(160, 205):
        for tf in ALL_TFS:
            feed(actor, registry, engine, tf, make_bar(tf, i))


def test_malformed_checkpoint_by_slot_name():
    engine = IndicatorEngine()
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('technical')] = ()
    with pytest.raises(ValueError, match='invalid technical state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


def test_host_start_pre_restore_and_resume(monkeypatch):
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = TechnicalIndicatorsActor(left)
    host = NativeEngineActor(right, slot='technical')
    subscriptions, published = [], []
    for cls in (TechnicalIndicatorsActor, NativeEngineActor):
        monkeypatch.setattr(cls, 'subscribe_bars', lambda self, bt: subscriptions.append(str(bt)))
        monkeypatch.setattr(cls, 'publish_data', lambda self, *args: published.append(args))
    actor.on_start(); host.on_start()
    assert subscriptions[:5] == subscriptions[5:] and len(subscriptions) == 10
    assert_writes_equal(right.events, left.events)
    assert left.events == []
    for i in range(90):
        for tf in ALL_TFS:
            value = make_bar(tf, i)
            actor.on_bar(value); host.on_bar(value)
            assert_writes_equal(right.events, left.events)
    checkpoint = pickle.dumps(host._engine)
    resumed_registry = RecordingRegistry()
    resumed = NativeEngineActor(resumed_registry, slot='technical')
    resumed.on_start()
    assert_writes_equal(resumed_registry.events, [])
    resumed._engine = pickle.loads(checkpoint)
    left.events.clear()
    for i in range(90, 160):
        for tf in ALL_TFS:
            value = make_bar(tf, i)
            actor.on_bar(value); resumed.on_bar(value)
            assert_writes_equal(resumed_registry.events, left.events)
    assert published == []
