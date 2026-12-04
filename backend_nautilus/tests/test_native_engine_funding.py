"""FundingActor native parity contract, before the slot exists.

funding_seed(events) mirrors seed_mark_events and returns ordered writes;
empty input publishes the absent-data snapshot without clearing calculator
history. funding_on_trade(ts_event_ns) and funding_on_bar(tf, ts_event_ns)
return ordered writes; funding_state() is _get_current_indicators(). The host
exposes seed_mark_events and reproduces on_start subscriptions and its ten
pre-restore None writes. FundingActor has no timer, REST, Data subscription,
registry reads, published Data, or kline/file warmup; mark events are its only
external input seam. Only 1h bars publish; all other timeframes are ignored.
"""
import pickle
from datetime import datetime, timezone

import pytest

from backend_nautilus.indicators.general.funding_actor import FundingActor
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


def pair():
    registry = RecordingRegistry()
    return FundingActor(registry), registry, IndicatorEngine()


def seed(actor, registry, engine, events):
    registry.events.clear()
    actor.seed_mark_events(events)
    assert_writes_equal(engine.funding_seed(events), registry.events)
    assert_writes_equal([('state', engine.funding_state())],
                        [('state', actor._get_current_indicators())])


def trade(actor, registry, engine, ts, price=100.0, size=1.0, ns=None):
    value = tick(ts, price)
    value.size = size
    if ns is not None:
        value.ts_event = ns
    registry.events.clear()
    actor.on_trade_tick(value)
    assert_writes_equal(engine.funding_on_trade(value.ts_event), registry.events)


def close(actor, registry, engine, ts, tf, ns=None):
    value = bar(ts, tf)
    if ns is not None:
        value.ts_event = ns
    registry.events.clear()
    actor.on_bar(value)
    assert_writes_equal(engine.funding_on_bar(tf, value.ts_event), registry.events)


def events(count=50):
    return [dict(timestamp=START + i * 1_800_000,
                 funding_rate=(i % 7 - 3) * 0.00001,
                 next_funding_time=START + (i + 1) * 28_800_000)
            for i in range(count)]


def test_cached_history_mutation_republished_and_checkpointed():
    actor, registry, engine = pair()
    seed(actor, registry, engine, events(1))
    python_history = registry.get('funding_history')
    native_history = engine.funding_state()['funding_history']
    python_history[0]['rate'] = 33.0
    native_history[0]['rate'] = 33.0
    trade(actor, registry, engine, START + 500)
    assert engine.funding_state()['funding_history'] is native_history
    engine = pickle.loads(pickle.dumps(engine))
    assert engine.funding_state()['funding_history'][0]['rate'] == 33.0
    seed(actor, registry, engine, events(2))
    assert engine.funding_state()['funding_history'][0]['rate'] != 33.0


def test_absent_data_and_empty_seed():
    actor, registry, engine = pair()
    seed(actor, registry, engine, [])
    assert len(registry.events) == 10
    assert all(value is None for _, value in registry.events)
    trade(actor, registry, engine, START)
    for tf in ('5m', '15m', '1h', '4h', '1D'):
        close(actor, registry, engine, START, tf)
        assert registry.events == []


def test_seed_history_reseed_and_throttled_ordered_writes():
    actor, registry, engine = pair()
    seed(actor, registry, engine, events())
    for offset in (0, 1, 499, 500, 501, 999, 1000, 1500):
        trade(actor, registry, engine, START + offset)
    seed(actor, registry, engine, [])
    seed(actor, registry, engine, events(2))
    trade(actor, registry, engine, START + 2000)


@pytest.mark.parametrize('tf', ['5m', '15m', '1h', '4h', '1D'])
def test_empty_bars_and_bar_throttle(tf):
    actor, registry, engine = pair()
    seed(actor, registry, engine, events(1))
    for offset in (0, 499, 500, 3_600_000):
        close(actor, registry, engine, START + offset, tf)
        assert len(registry.events) == (10 if tf == '1h' else 0)
        trade(actor, registry, engine, START + offset + 499)


def test_checkpoint_roundtrip_and_resume_across_calendar_boundaries():
    actor, registry, engine = pair()
    seed(actor, registry, engine, events(20))
    for date in ('2026-01-03', '2026-01-05', '2026-04-01'):
        boundary = int(datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp() * 1e9)
        trade(actor, registry, engine, boundary // 1_000_000 - 1)
        engine = pickle.loads(pickle.dumps(engine))
        close(actor, registry, engine, boundary // 1_000_000, '1h', boundary - 1)
        trade(actor, registry, engine, boundary // 1_000_000 + 500)
        assert_writes_equal([('state', engine.funding_state())],
                            [('state', actor._get_current_indicators())])


def test_failed_update_keeps_cached_snapshot_and_mutated_timestamp_fallback():
    actor, registry, engine = pair()
    seed(actor, registry, engine, events(1))
    bad = [dict(funding_rate=0.1, next_funding_time=10**400, timestamp=START + 1_800_000)]
    with pytest.raises(OverflowError):
        actor.seed_mark_events(bad)
    with pytest.raises(OverflowError):
        engine.funding_seed(bad)
    engine = pickle.loads(pickle.dumps(engine))
    assert_writes_equal([('state', engine.funding_state())], [('state', actor._get_current_indicators())])
    trade(actor, registry, engine, START + 10_000_000)
    seed(actor, registry, engine, [dict(funding_rate=0.2, next_funding_time=0, timestamp=START + 3_600_000)])


def test_malformed_checkpoint_by_slot_name():
    engine = IndicatorEngine()
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('funding')] = ()
    with pytest.raises(ValueError, match='invalid funding state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


@pytest.mark.parametrize('ts,price,size', [
    (0, 100.0, 1.0), (START, float('nan'), 1.0),
    (START, float('inf'), 1.0), (START, -float('inf'), 1.0),
    (START, 100.0, float('nan')), (START, 100.0, float('inf')),
    (START, 100.0, -float('inf')), (START, 100.0, 0.0),
    (START, -0.0, -0.0),
])
def test_trade_edge_inputs(ts, price, size):
    actor, registry, engine = pair()
    seed(actor, registry, engine, events(1))
    trade(actor, registry, engine, ts, price, size)


@pytest.mark.parametrize('rate', [float('nan'), float('inf'), -float('inf'), -0.0, 0.0])
def test_mark_edge_values(rate):
    actor, registry, engine = pair()
    seed(actor, registry, engine, [dict(timestamp=0, funding_rate=rate, next_funding_time=0)])
    trade(actor, registry, engine, 0)


@pytest.mark.parametrize('rows', [
    [None],
    ['not a mapping'],
    [{}],
    [dict(funding_rate='not-a-rate', timestamp=START, next_funding_time=0)],
    [dict(funding_rate=None, timestamp=START, next_funding_time=0)],
    [dict(funding_rate=0.1, timestamp=START, next_funding_time='invalid')],
    [dict(funding_rate=0.1, timestamp='invalid', next_funding_time=0)],
    [dict(funding_rate=float('nan'), timestamp=START, next_funding_time=0)],
    [dict(funding_rate=float('inf'), timestamp=START, next_funding_time=0)],
    [dict(funding_rate=-float('inf'), timestamp=START, next_funding_time=0)],
    [dict(funding_rate=0.1, timestamp=START + 3_600_000, next_funding_time=0),
     dict(funding_rate=-0.2, timestamp=START, next_funding_time=0)],
    [dict(funding_rate=0.1, timestamp=START, next_funding_time=0),
     dict(funding_rate=-0.2, timestamp=START, next_funding_time=0)],
    [dict(funding_rate=0.2, timestamp=START + 3_600_000, next_funding_time=0),
     dict(funding_rate='invalid', timestamp=START + 5_400_000, next_funding_time=0)],
], ids=['null-row', 'string-row', 'missing-fields', 'bad-rate', 'null-rate',
        'bad-next-time', 'bad-timestamp', 'nan-rate', 'positive-infinity',
        'negative-infinity', 'unsorted', 'duplicate', 'valid-then-invalid'])
def test_invalid_seed_rows_match_exception_or_writes(rows):
    actor, registry, engine = pair()
    seed(actor, registry, engine, events(1))
    registry.events.clear()

    def outcome(call):
        try:
            return ('ok', call())
        except Exception as exc:
            return ('error', type(exc), str(exc))

    expected = outcome(lambda: actor.seed_mark_events(rows))
    actual = outcome(lambda: engine.funding_seed(rows))
    if expected[0] == 'error':
        assert actual == expected
        assert registry.events == []
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)
    assert_writes_equal([('state', engine.funding_state())],
                        [('state', actor._get_current_indicators())])
    # A failed multi-row seed can have updated calculator history before failure.
    # Compare subsequent observable output rather than assuming atomicity.
    seed(actor, registry, engine, events(2))
    trade(actor, registry, engine, START + 10_000_000)


def test_missing_funding_file_degrades_on_host_start(monkeypatch, tmp_path):
    # FundingActor never opens a table; an empty data directory must not invent one.
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = FundingActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='funding')
    for cls in (FundingActor, NativeEngineActor):
        monkeypatch.setattr(cls, 'subscribe_trade_ticks', lambda *_: None)
        monkeypatch.setattr(cls, 'subscribe_bars', lambda *_: None)
    actor.on_start()
    host.on_start()
    assert_writes_equal(right.events, left.events)
    assert len(left.events) == 10
    assert all(value is None for _, value in left.events)
    actor.on_trade_tick(tick(START, 100))
    host.on_trade_tick(tick(START, 100))
    actor.on_bar(bar(START + 3_600_000, '1h'))
    host.on_bar(bar(START + 3_600_000, '1h'))
    assert_writes_equal(right.events, left.events)
    assert len(left.events) == 10


@pytest.mark.parametrize('offset', [-1000, -501, -500, -128, -1, 1, 999])
def test_submicrosecond_midnight(offset):
    actor, registry, engine = pair()
    seed(actor, registry, engine, events(1))
    midnight = int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp()) * 1_000_000_000
    trade(actor, registry, engine, midnight // 1_000_000, ns=midnight + offset)
    close(actor, registry, engine, midnight // 1_000_000, '1h', midnight + offset)
    trade(actor, registry, engine, midnight // 1_000_000 + 500, ns=midnight + offset + 500_000_000)


def test_host_full_start_seed_checkpoint_resume(monkeypatch, tmp_path):
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = FundingActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='funding')
    calls, published = [], []
    for cls in (FundingActor, NativeEngineActor):
        monkeypatch.setattr(cls, 'subscribe_trade_ticks', lambda self, instrument: calls.append(('trade', instrument)))
        monkeypatch.setattr(cls, 'subscribe_bars', lambda self, bt: calls.append(('bar', bt)))
        monkeypatch.setattr(cls, 'publish_data', lambda self, *args: published.append(args))
    actor.on_start()
    host.on_start()
    assert [kind for kind, _ in calls] == ['trade', 'bar', 'trade', 'bar']
    assert_writes_equal(right.events, left.events)
    assert len(left.events) == 10
    actor.seed_mark_events(events(20))
    host.seed_mark_events(events(20))
    assert_writes_equal(right.events, left.events)
    for offset in (0, 499, 500, 1000):
        actor.on_trade_tick(tick(START + offset, 100))
        host.on_trade_tick(tick(START + offset, 100))
        assert_writes_equal(right.events, left.events)
    checkpoint = pickle.dumps(host._engine)
    # A fresh host starts before checkpoint restore: its None writes are observable.
    resumed_registry = RecordingRegistry()
    resumed = NativeEngineActor(resumed_registry, data_dir=tmp_path, slot='funding')
    resumed.on_start()
    assert_writes_equal(resumed_registry.events, left.events[:10])
    resumed._engine = pickle.loads(checkpoint)
    resumed_registry.events.clear()
    left.events.clear()
    for tf in ('5m', '15m', '1h', '4h', '1D'):
        value = bar(START + 3_600_000, tf)
        actor.on_bar(value)
        resumed.on_bar(value)
        assert_writes_equal(resumed_registry.events, left.events)
    actor.on_trade_tick(tick(START + 3_600_500, 100))
    resumed.on_trade_tick(tick(START + 3_600_500, 100))
    assert_writes_equal(resumed_registry.events, left.events)
    assert published == []


@pytest.mark.parametrize('bad', [b'not a pickle', pickle.dumps([1, 2, 3]),
                                 pickle.dumps({'funding_rate_current': 'bogus'})])
def test_restore_rejects_invalid_funding_schema_atomically(bad):
    engine = IndicatorEngine()
    engine.funding_seed(events(1))
    before = engine.__getstate__()
    slots = list(pickle.loads(before))
    funding = list(slots[22])
    funding[7] = bad
    slots[22] = tuple(funding)
    with pytest.raises(ValueError, match='^invalid funding state$'):
        engine.__setstate__(pickle.dumps(tuple(slots)))
    assert engine.__getstate__() == before


def test_restore_rejects_invalid_funding_next_time_atomically():
    engine = IndicatorEngine()
    engine.funding_seed(events(1))
    before = engine.__getstate__()
    slots = list(pickle.loads(before))
    funding = list(slots[22])
    funding[3] = 'not-an-int'
    slots[22] = tuple(funding)
    with pytest.raises(ValueError, match='^invalid funding state$'):
        engine.__setstate__(pickle.dumps(tuple(slots)))
    assert engine.__getstate__() == before


def test_restore_rejects_malformed_cached_result_atomically():
    engine = IndicatorEngine()
    engine.funding_seed(events(1))
    before = engine.funding_state()
    slots = list(pickle.loads(engine.__getstate__()))
    funding = list(slots[22])
    funding[7] = b""
    slots[22] = tuple(funding)
    with pytest.raises(ValueError, match="invalid funding state"):
        engine.__setstate__(pickle.dumps(tuple(slots)))
    assert engine.funding_state() == before
