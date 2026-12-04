"""TradeVelocity parity contract before the native slot exists.

velocity_seed() mirrors on_start (subscription only; no klines or reset).
velocity_on_trade(ts_event_ns) returns ordered (key, value) writes; price,
size and registry values are not read. Bucket closure, not a time throttle,
controls publication. Synthetic NATIVE-CLOSE ticks are filtered by the host.
velocity_on_bar(tf, ts_event_ns, ts_init_ns) returns []: this tick-only actor
subscribes to no bars and publishes no Data objects. velocity_state() returns
Calculator.snapshot(). There are no timers. Checkpoints retain the open bucket;
on_start during resume must not reset it.
"""
import pickle
from types import SimpleNamespace

import pytest
from nautilus_trader.model.data import Bar
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Price, Quantity

from backend_nautilus.indicators.orderflow.trade_velocity import BUCKET_NS, ROLLING_WINDOW
from backend_nautilus.indicators.orderflow.trade_velocity_actor import TradeVelocityActor
from backend_nautilus.native.engine_native import IndicatorEngine
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.native_parity_helpers import assert_writes_equal
from backend_nautilus.tests.test_footprint_live_boundary import START, bar


class RecordingRegistry(RegistryAdapter):
    def __init__(self):
        super().__init__()
        self.events = []

    def set(self, key, value):
        super().set(key, value)
        self.events.append((key, value))


def pair():
    registry = RecordingRegistry()
    return TradeVelocityActor(registry), registry, IndicatorEngine()


def tick(ns, price=95000.0, size=1.0, trade_id='x'):
    return SimpleNamespace(ts_event=ns, price=price, size=size, trade_id=trade_id)


def trade(actor, registry, engine, ns):
    registry.events.clear()
    actor.on_trade_tick(tick(ns))
    assert_writes_equal(engine.velocity_on_trade(ns), registry.events)
    assert_writes_equal([('state', engine.velocity_state())],
                        [('state', actor._calc.snapshot())])


def test_ordered_writes_bucket_boundaries_and_gap():
    actor, registry, engine = pair()
    start = START * 1_000_000
    for offset in (0, 1, 249_000_000, 250_000_000, BUCKET_NS - 1,
                   BUCKET_NS, BUCKET_NS + 1, 5 * BUCKET_NS, 205 * BUCKET_NS):
        trade(actor, registry, engine, start + offset)
        if registry.events:
            assert [key for key, _ in registry.events] == [
                'trade_velocity_rate', 'trade_velocity_z', 'trade_velocity_bucket_count']
    assert registry.events[0][1] == 0.1
    assert registry.events[-1][1] == 205


def test_warmup_and_nonflat_rolling_window():
    actor, registry, engine = pair()
    start = START * 1_000_000
    for i in range(ROLLING_WINDOW + 3):
        trade(actor, registry, engine, start + i * BUCKET_NS)
        if i % 3 == 0:
            trade(actor, registry, engine, start + i * BUCKET_NS + 1)
    assert registry.get('trade_velocity_z') is not None


@pytest.mark.parametrize('tf', ['5m', '15m', '1h', '4h', '1D'])
def test_empty_and_interleaved_bars_do_nothing(tf):
    actor, registry, engine = pair()
    template = bar(START + 300000, tf)
    price = Price.from_str('95000')
    value = Bar(template.bar_type, price, price, price, price, Quantity.from_str('0'),
                template.ts_event, template.ts_init)
    actor.on_bar(value)
    assert_writes_equal(engine.velocity_on_bar(tf, value.ts_event, value.ts_init), registry.events)
    trade(actor, registry, engine, START * 1_000_000)
    registry.events.clear()
    actor.on_bar(value)
    assert_writes_equal(engine.velocity_on_bar(tf, value.ts_event, value.ts_init), registry.events)
    trade(actor, registry, engine, START * 1_000_000 + BUCKET_NS)


def test_on_start_subscription_and_seed(monkeypatch):
    actor, registry, engine = pair()
    subscriptions = []
    monkeypatch.setattr(TradeVelocityActor, 'subscribe_trade_ticks',
                        lambda self, instrument: subscriptions.append(instrument))
    actor.on_start()
    assert subscriptions == [InstrumentId.from_str('BTCUSDT-PERP.BINANCE')]
    assert_writes_equal(engine.velocity_seed(), registry.events)
    trade(actor, registry, engine, START * 1_000_000)


def test_checkpoint_mid_window_and_resume_start(monkeypatch):
    actor, registry, engine = pair()
    start = START * 1_000_000
    for offset in (0, BUCKET_NS, BUCKET_NS + 1):
        trade(actor, registry, engine, start + offset)
    actor._calc = pickle.loads(pickle.dumps(actor._calc))
    engine = pickle.loads(pickle.dumps(engine))
    monkeypatch.setattr(TradeVelocityActor, 'subscribe_trade_ticks', lambda *_: None)
    actor.on_start()
    assert_writes_equal(engine.velocity_seed(), [])
    for offset in (BUCKET_NS + 2, 2 * BUCKET_NS, 300 * BUCKET_NS):
        trade(actor, registry, engine, start + offset)


def test_malformed_checkpoint_rejected():
    engine = IndicatorEngine()
    engine.velocity_seed()
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('velocity')] = ()
    with pytest.raises(ValueError, match='invalid velocity state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


@pytest.mark.parametrize('ts,price,size', [
    (0, 95000.0, 1.0), (START * 1_000_000, float('nan'), 1.0),
    (START * 1_000_000, float('inf'), 1.0), (START * 1_000_000, -float('inf'), 1.0),
    (START * 1_000_000, 95000.0, float('nan')), (START * 1_000_000, 95000.0, float('inf')),
    (START * 1_000_000, 95000.0, -float('inf')), (START * 1_000_000, 95000.0, 0.0),
])
def test_edge_inputs(ts, price, size):
    actor, registry, engine = pair()
    def outcome(call):
        try:
            return ('ok', call())
        except Exception as exc:
            return ('error', type(exc), str(exc))
    expected = outcome(lambda: actor.on_trade_tick(tick(ts, price, size)))
    actual = outcome(lambda: engine.velocity_on_trade(ts))
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)
        trade(actor, registry, engine, ts + BUCKET_NS)


@pytest.mark.parametrize('end', [2**63, 2**64 - 1])
def test_host_full_trade_tick_timestamp_domain(monkeypatch, tmp_path, end):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = TradeVelocityActor(left)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='velocity')
    for ns in (0, end):
        actor.on_trade_tick(tick(ns))
        host.on_trade_tick(tick(ns))
        assert_writes_equal(right.events, left.events)
    assert left.get('trade_velocity_rate') == 0.1
    assert left.get('trade_velocity_z') is None
    assert left.get('trade_velocity_bucket_count') == end // BUCKET_NS


def test_host_lifecycle_and_synthetic_close(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    left, right = RecordingRegistry(), RecordingRegistry()
    actor = TradeVelocityActor(left)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='velocity', replay_start_ms=START)
    subscriptions = []
    monkeypatch.setattr(TradeVelocityActor, 'subscribe_trade_ticks',
                        lambda self, instrument: subscriptions.append(('python', instrument)))
    monkeypatch.setattr(NativeEngineActor, 'subscribe_trade_ticks',
                        lambda self, instrument: subscriptions.append(('native', instrument)))
    monkeypatch.setattr(NativeEngineActor, 'publish_data',
                        lambda *_: pytest.fail('velocity must not publish Data'))
    actor.on_start()
    host.on_start()
    assert subscriptions == [('python', actor._instrument_id), ('native', actor._instrument_id)]
    start = START * 1_000_000
    for value in (tick(start), tick(start + BUCKET_NS, trade_id='NATIVE-CLOSE-1'),
                  tick(start + 2 * BUCKET_NS), tick(start + 2 * BUCKET_NS + 1)):
        actor.on_trade_tick(value)
        host.on_trade_tick(value)
        assert_writes_equal(right.events, left.events)
    host._engine = pickle.loads(pickle.dumps(host._engine))
    actor._calc = pickle.loads(pickle.dumps(actor._calc))
    actor.on_start()
    host.on_start()
    value = tick(start + 3 * BUCKET_NS)
    actor.on_trade_tick(value)
    host.on_trade_tick(value)
    assert_writes_equal(right.events, left.events)
