"""Out-of-domain OI inputs are rejected before touching the shared engine."""

import pytest

from backend_nautilus.native.engine_native import IndicatorEngine
from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.native_parity_helpers import assert_writes_equal


class ReentrantEvent(dict):
    def __init__(self, engine, **values):
        super().__init__(values)
        self.engine = engine

    def get(self, *args):
        self.engine.key_table()
        return super().get(*args)


def test_funding_seed_reentrant_get_matches_plain_input():
    engine = IndicatorEngine()
    plain = IndicatorEngine()
    event = dict(funding_rate=0.001, next_funding_time=28800000, timestamp=1800000)
    assert engine.funding_seed([ReentrantEvent(engine, **event)]) == plain.funding_seed([event])
    assert engine.funding_state() == plain.funding_state()


class RecordingRegistry(RegistryAdapter):
    def __init__(self):
        super().__init__()
        self.events = []

    def set(self, key, value):
        super().set(key, value)
        self.events.append((key, value))


def pair(tmp_path):
    left, right = RecordingRegistry(), RecordingRegistry()
    return (OITrackerActor(left, data_dir=tmp_path),
            NativeEngineActor(right, data_dir=tmp_path, slot='oi_tracker'), left, right)


@pytest.mark.parametrize('which,value', [('oi', 'hook'), ('ts', 'hook'), ('oi', 'int'), ('ts', 'int')])
def test_oi_rejects_hook_inputs_atomically(tmp_path, which, value):
    actor, host, left, right = pair(tmp_path)
    calls = []

    class Hook(float):
        def __int__(self):
            calls.append('int')
            host._engine.key_table()
            return super().__int__()

        def __float__(self):
            calls.append('float')
            host._engine.key_table()
            return super().__float__()

        def __round__(self, digits=None):
            calls.append('round')
            host._engine.key_table()
            return super().__round__(digits)

    before = host._engine.__getstate__()
    bad = Hook(1000.0) if value == 'hook' else 1000
    args = (bad, 300000.0) if which == 'oi' else (1000.0, bad)
    with pytest.raises(TypeError, match='^inject_oi_live: oi_value/ts_ms must be float$'):
        host.inject_oi_live(*args)
    assert calls == []
    assert host._engine.__getstate__() == before
    assert right.events == []
    actor.inject_oi_live(1000.0, 300000.0)
    host.inject_oi_live(1000.0, 300000.0)
    assert_writes_equal(right.events, left.events)


@pytest.mark.parametrize('oi,ts', [(1000.0, 300000.0),
    (float('nan'), 300000.0), (float('inf'), 300000.0), (-float('inf'), 300000.0),
    (-0.0, 300000.0), (1000.0, float(2**63)), (1000.0, float('nan')),
    (1000.0, float('inf')), (1e300, 300000.0), (1000.0, 1e30)])
def test_oi_builtin_edge_parity(tmp_path, oi, ts):
    actor, host, left, right = pair(tmp_path)
    def outcome(target):
        try:
            target.inject_oi_live(oi, ts)
            return None
        except Exception as exc:
            return type(exc), str(exc)
    assert outcome(host) == outcome(actor)
    assert_writes_equal(right.events, left.events)
    for (lk, lv), (rk, rv) in zip(left.events, right.events):
        assert lk == rk
        assert type(lv) is type(rv)
    actor.inject_oi_live(42.0, 600000.0)
    host.inject_oi_live(42.0, 600000.0)
    assert_writes_equal(right.events, left.events)


def test_oi_large_timestamp_periods_remain_ordered(tmp_path):
    actor, host, left, right = pair(tmp_path)
    for ts in (1e30, 2e30, 1e30):
        actor.inject_oi_live(1000.0, ts)
        host.inject_oi_live(1000.0, ts)
        assert_writes_equal(right.events, left.events)


def test_oi_timestamp_outside_i128_is_atomic(tmp_path):
    _, host, _, right = pair(tmp_path)
    before = host._engine.__getstate__()
    for ts in (1e300, -1e300):
        with pytest.raises(ValueError, match='timestamp outside i128 range'):
            host.inject_oi_live(1000.0, ts)
        assert host._engine.__getstate__() == before
        assert right.events == []
    host.inject_oi_live(1000.0, 300000.0)
    assert right.events


def test_oi_primitive_engine_matches_host(tmp_path):
    _, host, _, right = pair(tmp_path)
    engine = IndicatorEngine()
    host.inject_oi_live(1000.0, 300000.0)
    assert engine.oi_tracker_claim_period(300000)
    engine.oi_tracker_push_short(1000.0, 300000.0)
    engine.oi_tracker_push_price(300000.0)
    assert engine.oi_tracker_compute(1000.0, 300000.0) == right.events
