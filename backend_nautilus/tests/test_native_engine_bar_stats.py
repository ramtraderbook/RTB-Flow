"""BarStats actor reference behavior for the shared native engine port."""
from types import SimpleNamespace
import pickle
import pytest
from backend_nautilus.tests.native_parity_helpers import assert_writes_equal

from backend_nautilus.native.engine_native import IndicatorEngine

from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.general.bar_stats_actor import BarStatsActor


class RecordingRegistry:
    def __init__(self):
        self.writes = []

    def set(self, key, value):
        self.writes.append((key, value))


@pytest.mark.parametrize('price,size', [(float('nan'), 1.0), (100.0, float('nan')), (float('inf'), 1.0), (100.0, float('inf'))])
def test_nonfinite_trade_fails_before_writes(tmp_path, price, size):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    left, right = RecordingRegistry(), RecordingRegistry()
    reference = BarStatsActor(left, data_dir=tmp_path)
    native = NativeEngineActor(right, data_dir=tmp_path, slot='bar_stats')
    value = SimpleNamespace(ts_event=300_000_000_000, price=price, size=size, aggressor_side=AggressorSide.BUYER)
    errors = []
    for actor in (reference, native):
        with pytest.raises(ValueError) as error:
            actor.on_trade_tick(value)
        errors.append(str(error.value))
    assert errors[1] == errors[0]
    assert left.writes == right.writes == []


@pytest.mark.parametrize('price,size', [(float('nan'), 1.0), (100.0, float('nan'))])
def test_invalid_boundary_trade_updates_oi_before_rejection(tmp_path, price, size):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    registries = [RecordingRegistry(), RecordingRegistry()]
    actors = [BarStatsActor(registries[0], data_dir=tmp_path),
              NativeEngineActor(registries[1], data_dir=tmp_path, slot='bar_stats')]
    calls = [[], []]
    values = {300_000: 100.0, 600_000: 110.0, 900_000: None}
    for actor, seen in zip(actors, calls):
        def lookup(ms, seen=seen):
            seen.append(ms)
            return values[ms]
        actor._oi_lookup.get = lookup

    def tick(ms, px, qty):
        return SimpleNamespace(ts_event=ms * 1_000_000, price=px, size=qty,
                               aggressor_side=AggressorSide.BUYER)

    for actor, registry in zip(actors, registries):
        actor.on_trade_tick(tick(300_000, 100.0, 1.0))
        registry.writes.clear()
        with pytest.raises(ValueError):
            actor.on_trade_tick(tick(600_000, price, size))
        assert registry.writes == []
        actor.on_trade_tick(tick(900_000, 101.0, 1.0))
        assert dict(registry.writes)['bar_stats_5m_last']['oi_change'] == 10.0
    assert calls == [[300_000, 600_000, 900_000]] * 2
    assert_writes_equal(registries[1].writes, registries[0].writes)


def test_bar_stats_seed_none_preserves_state():
    engine = IndicatorEngine()
    before = engine.__getstate__()
    assert engine.bar_stats_seed(None) is None
    assert engine.__getstate__() == before
    engine.bar_stats_seed(42.0)
    assert engine.__getstate__() != before


def test_bar_stats_seed_rejects_nonbuiltin_float_before_mutation():
    engine = IndicatorEngine()
    calls = []
    class Hook(float):
        def __float__(self):
            calls.append('float')
            engine.key_table()
            return super().__float__()
    before = engine.__getstate__()
    with pytest.raises(TypeError):
        engine.bar_stats_seed(Hook(42.0))
    assert calls == []
    assert engine.__getstate__() == before


def test_reference_actor_zero_timestamp_and_boundary_oi_order(tmp_path):
    registry = RecordingRegistry()
    actor = BarStatsActor(registry, data_dir=tmp_path)
    calls = []
    actor._oi_lookup.get = lambda timestamp: calls.append(timestamp) or 100.0

    def tick(ms, price):
        registry.writes.clear()
        actor.on_trade_tick(SimpleNamespace(
            ts_event=ms * 1_000_000, price=price, size=1.0,
            aggressor_side=AggressorSide.BUYER,
        ))
        assert len(registry.writes) == 46
        return dict(registry.writes)

    first = tick(0, 100.0)
    assert first['bar_stats_5m_current']['period_start_ms'] == 0
    assert calls == []
    tick(300_000, 101.0)
    assert calls == [300_000]
    result = tick(600_000, 102.0)
    assert calls == [300_000, 600_000]
    assert result['bar_stats_5m_last']['open'] == 100.0
    assert result['bar_stats_5m_last']['close'] == 101.0
    assert result['bar_stats_5m_last']['oi_change'] == 0.0
    assert result['bar_stats_4h_history'] == []


def test_shared_engine_ordered_actor_parity_and_checkpoint(tmp_path):
    registry = RecordingRegistry()
    actor = BarStatsActor(registry, data_dir=tmp_path)
    oracle_calls, native_calls = [], []

    def lookup(calls, timestamp):
        calls.append(timestamp)
        return 100.0 + timestamp / 300_000

    actor._oi_lookup.get = lambda timestamp: lookup(oracle_calls, timestamp)
    engine = IndicatorEngine()
    events = [0, 300_000, 600_000, 900_000, 3_600_000, 14_400_000, 86_400_000, 172_800_000]
    for i, ms in enumerate(events):
        registry.writes.clear()
        tick = SimpleNamespace(ts_event=ms * 1_000_000, price=100.0 + i,
                               size=0.1 + i / 100, aggressor_side=AggressorSide.BUYER)
        actor.on_trade_tick(tick)
        lookup_ts = engine.bar_stats_lookup_timestamp(tick.ts_event)
        oi = lookup(native_calls, lookup_ts) if lookup_ts is not None else None
        writes = engine.bar_stats_on_trade(tick.ts_event, tick.price, tick.size, False, oi)
        assert_writes_equal(writes, registry.writes)
        assert native_calls == oracle_calls
        actor.on_bar(None)
        assert engine.bar_stats_on_bar() is None
        if i == 3:
            engine = pickle.loads(pickle.dumps(engine))


def test_bar_stats_host_selection_and_shared_engine(monkeypatch, tmp_path):
    from backend_nautilus.backtest.engine_runner import _make_bar_stats_actor, _canonical_actor_name
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.native.engine_provenance import engine_provenance
    from backend_nautilus.registry.adapter import RegistryAdapter

    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    off = _make_bar_stats_actor(RegistryAdapter(), tmp_path)
    off_hash = _compute_hash_for_backend_nautilus()
    assert type(off).__name__ == 'BarStatsActor'
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'bar_stats')
    shared = IndicatorEngine()
    native = _make_bar_stats_actor(RegistryAdapter(), tmp_path, engine=shared)
    assert native._engine is shared
    assert _canonical_actor_name(native) == 'BarStatsActor'
    assert _compute_hash_for_backend_nautilus() != off_hash
    assert engine_provenance()['selection'] == 'bar_stats'


def test_bar_stats_host_matches_actor_across_boundaries(tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    left, right = RecordingRegistry(), RecordingRegistry()
    reference = BarStatsActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='bar_stats')
    reference._oi_lookup.get = lambda ms: 100.0 + ms / 300_000
    host._oi_lookup.get = reference._oi_lookup.get
    for ms in (0, 300_000, 600_000, 3_600_000, 14_400_000, 86_400_000):
        left.writes.clear()
        right.writes.clear()
        tick = SimpleNamespace(ts_event=ms * 1_000_000, price=100.0, size=1.0,
                               aggressor_side=AggressorSide.SELLER)
        reference.on_trade_tick(tick)
        host.on_trade_tick(tick)
        assert_writes_equal(right.writes, left.writes)
        assert host.get_history('4h') == reference.get_history('4h')
        reference.on_bar(None)
        host.on_bar(None)
        assert_writes_equal(right.writes, left.writes)


def test_shared_engine_missing_and_nan_oi_matches_actor(tmp_path):
    registry = RecordingRegistry()
    actor = BarStatsActor(registry, data_dir=tmp_path)
    def lookup(ms):
        return {300_000: None, 600_000: float('nan'), 900_000: 110.0}.get(ms)
    actor._oi_lookup.get = lookup
    engine = IndicatorEngine()
    for ms in (0, 300_000, 600_000, 900_000, 1_200_000):
        registry.writes.clear()
        tick = SimpleNamespace(ts_event=ms * 1_000_000, price=100.0, size=1.0,
                               aggressor_side=AggressorSide.SELLER)
        actor.on_trade_tick(tick)
        lookup_ts = engine.bar_stats_lookup_timestamp(tick.ts_event)
        oi = lookup(lookup_ts) if lookup_ts is not None else None
        writes = engine.bar_stats_on_trade(tick.ts_event, tick.price, tick.size, True, oi)
        assert_writes_equal(writes, registry.writes)
