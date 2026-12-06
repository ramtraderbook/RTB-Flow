"""OITracker parity contract for the not-yet-implemented native slot.

The actor consumes only OILookup and live REST OI injection; it does not
subscribe to bars, timers or Data, nor read registry values or publish Data.
oi_tracker_seed(date_from_ms, lookup_map) reproduces the one-shot on_start
seed (including its exclusive end and rolling 30-minute sampling).
oi_tracker_on_trade(ts_ms, price, oi_or_none) takes the lookup result for the
current five-minute bucket and returns ordered registry writes.
oi_tracker_inject_live(oi, ts_ms) returns ordered writes from REST injection;
the two entry points share the same period gate. oi_tracker_state() is the
checkpointable slot state. The host owns lookup and lifecycle integration.
"""
import pickle
from datetime import datetime, timezone

import pytest
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.data import Bar
from nautilus_trader.model.objects import Price, Quantity

from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor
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


class FakeLookup:
    def __init__(self, data_dir=None, symbol=None):
        self.map = {}

    def get(self, ts):
        return self.map.get((ts // 300000) * 300000)


@pytest.fixture
def make_pair(monkeypatch, tmp_path):
    monkeypatch.setattr('backend_nautilus.indicators.general.oi_tracker_actor.OILookup', FakeLookup)
    def make(rows=None, date=START):
        registry = RecordingRegistry()
        actor = OITrackerActor(registry, data_dir=tmp_path, date_from_ms=date)
        actor._oi_lookup.map.update(rows or {})
        engine = IndicatorEngine()
        return actor, registry, engine
    return make


def start(actor, engine, monkeypatch):
    calls = []
    monkeypatch.setattr(OITrackerActor, 'subscribe_trade_ticks', lambda self, instrument: calls.append(instrument))
    actor.on_start()
    assert len(calls) == 1
    assert_writes_equal(engine.oi_tracker_seed(actor._date_from_ms, dict(actor._oi_lookup.map)), [])


def compare_trade(actor, registry, engine, ts, price=95000.0, size=1.0, ns=None):
    value = tick(ts, price)
    value.size = size
    value.aggressor_side = AggressorSide.BUYER
    if ns is not None:
        value.ts_event = ns
    ts_ms = value.ts_event // 1_000_000
    oi = actor._oi_lookup.get(ts_ms)
    registry.events.clear()
    def outcome(fn):
        try:
            return ('ok', fn())
        except Exception as exc:
            return ('error', type(exc), str(exc))
    expected = outcome(lambda: actor.on_trade_tick(value))
    actual = outcome(lambda: engine.oi_tracker_on_trade(ts_ms, price, oi))
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)


def compare_live(actor, registry, engine, oi, ts):
    registry.events.clear()
    actor.inject_oi_live(oi, ts)
    assert_writes_equal(engine.oi_tracker_inject_live(oi, ts), registry.events)


def test_seed_and_trade_order_throttle_and_missing_data(make_pair, monkeypatch):
    base = START // 300000 * 300000
    rows = {base + i * 300000: 1000.0 + i for i in range(-90, 15) if i != 3}
    actor, registry, engine = make_pair(rows, base)
    start(actor, engine, monkeypatch)
    for i, offset in enumerate((0, 1, 299999, 300000, 300001, 600000, 900000, 1200000, 1800000, 3600000)):
        compare_trade(actor, registry, engine, base + offset, 95000 + i)
        if offset == 900000:
            assert registry.events == []  # missing OI keeps previous registry values
    assert registry.get('oi_current') == rows[base + 3600000]


@pytest.mark.parametrize('oi,price,kind,signal', [
    (1100.0, 90.0, 'OI_UP_PRICE_DOWN', 'SHORT_SQUEEZE_RISK'),
    (1100.0, 110.0, 'OI_UP_PRICE_UP', 'TREND_CONFIRM'),
    (900.0, 110.0, 'OI_DOWN_PRICE_UP', 'SHORT_COVERING'),
    (900.0, 90.0, 'OI_DOWN_PRICE_DOWN', 'CAPITULATION'),
])
def test_divergence_after_checkpoint(make_pair, monkeypatch, oi, price, kind, signal):
    base = START // 300000 * 300000
    actor, registry, engine = make_pair({base: 1000.0, base + 3600000: oi})
    start(actor, engine, monkeypatch)
    compare_trade(actor, registry, engine, base, 100.0)
    engine = pickle.loads(pickle.dumps(engine))
    compare_trade(actor, registry, engine, base + 3600000, price)
    assert registry.get('oi_divergence')['type'] == kind
    assert registry.get('oi_divergence')['signal'] == signal


@pytest.mark.parametrize('price,direction', [(90.0, 'LONG_LIQUIDATION'), (110.0, 'SHORT_LIQUIDATION'), (100.0, None)])
def test_flush_after_checkpoint(make_pair, monkeypatch, price, direction):
    base = START // 300000 * 300000
    actor, registry, engine = make_pair({base: 1000.0, base + 300000: 980.0})
    start(actor, engine, monkeypatch)
    compare_trade(actor, registry, engine, base, 100.0)
    engine = pickle.loads(pickle.dumps(engine))
    compare_trade(actor, registry, engine, base + 300000, price)
    assert registry.get('oi_flush') == {'detected': True, 'magnitude_pct': 2.0, 'direction': direction, 'window_minutes': 5}


def test_seed_is_idempotent_and_missing_history_degrades(make_pair, monkeypatch):
    actor, registry, engine = make_pair()
    start(actor, engine, monkeypatch)
    actor._seed_from_oi_lookup()
    assert_writes_equal(engine.oi_tracker_seed(actor._date_from_ms, {}), [])
    compare_trade(actor, registry, engine, START)
    assert registry.events == []
    compare_live(actor, registry, engine, 1000.0, START + 300000)
    assert registry.get('oi_change_1h_pct') is None
    assert registry.get('oi_percentile_week') is None


def test_live_poll_and_trade_share_period_gate(make_pair, monkeypatch):
    base = START // 300000 * 300000
    actor, registry, engine = make_pair({base: 1000.0, base + 300000: 1100.0})
    start(actor, engine, monkeypatch)
    compare_trade(actor, registry, engine, base, 100.0)
    compare_live(actor, registry, engine, 9999.0, base + 1)
    assert registry.events == []
    compare_live(actor, registry, engine, 1050.0, base + 300000)
    compare_trade(actor, registry, engine, base + 300001, 101.0)
    assert registry.events == []


@pytest.mark.parametrize('tf', ['5m', '15m', '1h', '4h', '1D'])
def test_unsubscribed_empty_bars_do_not_change_state(make_pair, monkeypatch, tf):
    actor, registry, engine = make_pair()
    start(actor, engine, monkeypatch)
    before = engine.oi_tracker_state()
    template = bar(START + 300000, tf)
    price = Price.from_str('95000')
    value = Bar(template.bar_type, price, price, price, price, Quantity.from_str('0'),
                template.ts_event, template.ts_init)
    actor.on_bar(value)
    assert registry.events == []
    assert_writes_equal([('state', engine.oi_tracker_state())], [('state', before)])


def test_checkpoint_roundtrip_and_resume(make_pair, monkeypatch):
    base = START // 300000 * 300000
    rows = {base + i * 300000: 1000.0 + i for i in range(-100, 25)}
    actor, registry, engine = make_pair(rows, base)
    start(actor, engine, monkeypatch)
    for i in range(10):
        compare_trade(actor, registry, engine, base + i * 300000, 100 + i)
    before = engine.oi_tracker_state()
    engine = pickle.loads(pickle.dumps(engine))
    assert_writes_equal([('state', engine.oi_tracker_state())], [('state', before)])
    for i in range(10, 25):
        compare_trade(actor, registry, engine, base + i * 300000, 100 + i)


def test_oi_live_rejects_integer_bucket_before_mutation(tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='oi_tracker')
    before = host._engine.__getstate__()
    for ts in (9007199254799999, 9007199254800000):
        with pytest.raises(TypeError, match='inject_oi_live: oi_value/ts_ms must be float'):
            host.inject_oi_live(1.0, ts)
        assert host._engine.__getstate__() == before
    assert host._registry.events == []


def test_oi_period_warning_getter_matches_checkpoint(make_pair, monkeypatch):
    actor, registry, engine = make_pair()
    start(actor, engine, monkeypatch)
    for ts, oi in [(START, None), (START + 300000, 1000.0)]:
        engine.oi_tracker_on_trade(ts, 100.0, oi)
        state = engine.oi_tracker_state()
        assert engine.oi_tracker_period_warning() == (state[7], state[9])
    restored = pickle.loads(pickle.dumps(engine))
    state = restored.oi_tracker_state()
    assert restored.oi_tracker_period_warning() == (state[7], state[9])


def test_malformed_checkpoint_by_slot_name():
    engine = IndicatorEngine()
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('oi_tracker')] = ()
    with pytest.raises(ValueError, match='invalid oi_tracker state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


@pytest.mark.parametrize('ts,price,size', [
    (0, 100.0, 1.0), (START, float('nan'), 1.0),
    (START, float('inf'), 1.0), (START, -float('inf'), 1.0),
    (START, 100.0, float('nan')), (START, 100.0, float('inf')),
    (START, 100.0, -float('inf')), (START, 100.0, 0.0),
    (START, -0.0, -0.0),
])
def test_edge_trade_exception_or_ordered_writes(make_pair, monkeypatch, ts, price, size):
    base = ts // 300000 * 300000
    actor, registry, engine = make_pair({base: 1000.0})
    start(actor, engine, monkeypatch)
    compare_trade(actor, registry, engine, ts, price, size)


@pytest.mark.parametrize('oi', [float('nan'), float('inf'), -float('inf'), 0.0, -0.0])
def test_edge_external_oi(make_pair, monkeypatch, oi):
    base = START // 300000 * 300000
    actor, registry, engine = make_pair({base: oi})
    start(actor, engine, monkeypatch)
    compare_trade(actor, registry, engine, base)


@pytest.mark.parametrize('offset', [-1000, -501, -500, -128, -1, 1, 999])
def test_ns_near_midnight(make_pair, monkeypatch, offset):
    midnight = int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp()) * 1_000_000_000
    ms = (midnight + offset) // 1_000_000
    base = ms // 300000 * 300000
    actor, registry, engine = make_pair({base: 1000.0, base + 300000: 1001.0})
    start(actor, engine, monkeypatch)
    compare_trade(actor, registry, engine, ms, ns=midnight + offset)
    compare_trade(actor, registry, engine, base + 300000)


def test_host_live_fractional_timestamp_and_shared_gate(make_pair, monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    base = START // 300000 * 300000
    actor, left, _ = make_pair({base: 1000.0, base + 300000: 1100.0}, base)
    right = RecordingRegistry()
    host = NativeEngineActor(right, data_dir=tmp_path, slot='oi_tracker', replay_start_ms=base)
    host._oi_lookup = FakeLookup()
    host._oi_lookup.map.update(actor._oi_lookup.map)
    for cls in (OITrackerActor, NativeEngineActor):
        monkeypatch.setattr(cls, 'subscribe_trade_ticks', lambda *_: None)
    actor.on_start(); host.on_start()
    for ts, price in [(base, 100), (base + 1, 101)]:
        actor.on_trade_tick(tick(ts, price)); host.on_trade_tick(tick(ts, price))
    actor.inject_oi_live(1050.0, base + 300000.5)
    host.inject_oi_live(1050.0, base + 300000.5)
    assert_writes_equal(right.events, left.events)
    assert host._engine.oi_tracker_state()[0][-1][1] == base + 300000.5
    actor.on_trade_tick(tick(base + 300001, 102)); host.on_trade_tick(tick(base + 300001, 102))
    assert_writes_equal(right.events, left.events)


def test_live_poller_discovers_python_and_native_oi_only(monkeypatch, tmp_path):
    import ast
    from pathlib import Path
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS
    from backend_nautilus.live.actor_lookup import find_actor
    from scripts import run_live_nautilus as live

    # Evaluate the actual discovery expression from the launcher, without starting
    # a TradingNode or making network requests.
    tree = ast.parse(Path(live.__file__).read_text(encoding='utf-8'))
    assignment = next(node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == '_oi_actor_inst'
                              for target in node.targets))
    discovery = compile(ast.Expression(assignment.value), str(live.__file__), 'eval')
    registries = []
    for selection in ('', 'oi_tracker'):
        monkeypatch.setenv('RTB_NATIVE_ENGINE', selection)
        registry = RecordingRegistry()
        actor = (NativeEngineActor(registry, data_dir=tmp_path, slot='oi_tracker') if selection
                 else OITrackerActor(registry, data_dir=tmp_path))
        others = [NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot=slot)
                  for slot in sorted(SUPPORTED_NATIVE_SLOTS - {'oi_tracker'})]
        assert eval(discovery, {'actors_all': others, 'find_actor': find_actor}) is None
        found = eval(discovery, {'actors_all': [*others, actor], 'find_actor': find_actor})
        assert found is actor
        poller = live._OIPollerThread(found)
        monkeypatch.setattr(poller, '_fetch_oi', lambda: (1000.0, float(START)))
        waits = iter((False, True))
        monkeypatch.setattr(poller._stop_event, 'wait', lambda _: next(waits))
        poller.run()
        assert len(registry.events) == 12
        registries.append(registry.events)
    assert_writes_equal(registries[0], registries[1])


def test_host_start_reads_each_lookup_file_once(monkeypatch, tmp_path):
    import pandas as pd
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    directory = tmp_path / 'btcusdt' / 'oi_history'
    directory.mkdir(parents=True)
    base = START // 300000 * 300000
    for i in range(2):
        pd.DataFrame({'timestamp': [base - (i + 1) * 1800000],
                      'sum_open_interest': [1000.0 + i]}).to_parquet(directory / f'{i}.parquet')
    original = pd.read_parquet
    reads = []
    def counted(path, *args, **kwargs):
        reads.append(path)
        return original(path, *args, **kwargs)
    monkeypatch.setattr(pd, 'read_parquet', counted)
    monkeypatch.setattr(NativeEngineActor, 'subscribe_trade_ticks', lambda *_: None)
    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='oi_tracker', replay_start_ms=base)
    host.on_start()
    host._seed_from_oi_lookup()
    assert len(reads) == 2
    assert len(set(reads)) == 2
    assert len(host._engine.oi_tracker_state()[1]) == 2


def test_host_full_start_and_pre_restore_writes(make_pair, monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    base = START // 300000 * 300000
    rows = {base + i * 300000: 1000.0 + i for i in range(-80, 5)}
    actor, left, _ = make_pair(rows, base)
    right = RecordingRegistry()
    host = NativeEngineActor(right, data_dir=tmp_path, slot='oi_tracker', replay_start_ms=base)
    host._oi_lookup = FakeLookup()
    host._oi_lookup.map.update(rows)
    calls = []
    for cls in (OITrackerActor, NativeEngineActor):
        monkeypatch.setattr(cls, 'subscribe_trade_ticks', lambda self, instrument: calls.append(instrument))
    actor.on_start()
    host.on_start()
    assert len(calls) == 2
    assert_writes_equal(right.events, left.events)
    assert left.events == []  # unlike L7's other actors this seed emits no writes
    for i in range(5):
        value = tick(base + i * 300000, 100 + i)
        actor.on_trade_tick(value)
        host.on_trade_tick(value)
        assert_writes_equal(right.events, left.events)
    host._engine = pickle.loads(pickle.dumps(host._engine))
    compare = tick(base + 1800000, 111.0)
    actor.on_trade_tick(compare)
    host.on_trade_tick(compare)
    assert_writes_equal(right.events, left.events)


def test_lookup_live_injection_same_period_matches_reference(tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = OITrackerActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot="oi_tracker")
    class InjectingLookup:
        def __init__(self, target):
            self.target = target
        def get(self, ts):
            self.target.inject_oi_live(22.0, float(ts))
            return 11.0
    actor._oi_lookup = InjectingLookup(actor)
    host._oi_lookup = InjectingLookup(host)
    value = tick(300000, 100)
    actor.on_trade_tick(value)
    host.on_trade_tick(value)
    assert left.get("oi_current") == 11.0
    assert_writes_equal(right.events, left.events)
