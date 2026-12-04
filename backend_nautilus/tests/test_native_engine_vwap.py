"""VWAPActor native parity contract (slot ``vwap``).

vwap_seed(klines) accepts the exact daily rows returned by the actor's
aggregate_klines_1d seam. vwap_on_trade(ts_ms, price, size, seller) returns
ordered writes; vwap_on_bar(tf, ts_event_ns, ts_init_ns, open, high, low,
close, volume) returns ordered writes including ('__data__', VWAPSnapshot
constructor kwargs) at the publication point. vwap_state() returns the
calculator's get_indicators() result. The actor has no timer, on_data, or
registry reads; session reset is internal to trade processing. Non-daily bars
are ignored. Seed and on_start do not themselves publish registry writes.
"""
import pickle
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.general.vwap_actor import VWAPActor, VWAPSnapshot, _make_bar_type_1d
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


def pair(rows=()):
    registry = RecordingRegistry()
    actor = VWAPActor(registry, replay_start_ms=START)
    actor._bar_type_1d = _make_bar_type_1d(actor._instrument_id)
    if rows:
        actor._calc.initialize_from_klines(list(rows))
    engine = IndicatorEngine()
    engine.vwap_seed(list(rows))
    return actor, registry, engine


def outcome(call):
    try:
        return ('ok', call())
    except Exception as exc:
        return ('error', type(exc), str(exc))


def trade(actor, registry, engine, ts, price=95000.0, size=1.0, seller=False, ns=None):
    value = tick(ts, price)
    value.size = size
    value.ts_event = ts * 1_000_000 if ns is None else ns
    value.aggressor_side = AggressorSide.SELLER if seller else AggressorSide.BUYER
    registry.events.clear()
    expected = outcome(lambda: actor.on_trade_tick(value))
    actual = outcome(lambda: engine.vwap_on_trade(value.ts_event // 1_000_000, price, size, seller))
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)


def close(actor, registry, engine, ts, tf='1D', volume=5.0, ns=None):
    value = bar(ts, tf)
    value.open, value.high, value.low, value.close, value.volume = 100.0, 110.0, 90.0, 105.0, volume
    if ns is not None:
        value.ts_event, value.ts_init = ns, ns + 17
    captured = []

    class Capture(VWAPSnapshot):
        def __new__(cls, **kwargs):
            captured.append(kwargs.copy())
            return super().__new__(cls, **kwargs)

    registry.events.clear()
    actor.publish_data = lambda *_: registry.events.append(('__data__', captured[-1]))
    with patch('backend_nautilus.indicators.general.vwap_actor.VWAPSnapshot', Capture):
        expected = outcome(lambda: actor.on_bar(value))
    actual = outcome(lambda: engine.vwap_on_bar(tf, value.ts_event, value.ts_init, value.open, value.high, value.low, value.close, value.volume))
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)


def test_cold_getter_matches_reference_after_checkpoint():
    actor, _, engine = pair()
    expected = outcome(actor._calc.get_indicators)
    assert expected[0] == 'error'
    assert outcome(engine.vwap_state) == expected
    restored = pickle.loads(pickle.dumps(engine))
    assert outcome(restored.vwap_state) == expected


def test_trade_order_throttle_and_state():
    actor, registry, engine = pair()
    for i, offset in enumerate((0, 1, 249, 250, 251, 499, 500, 300000, 600000, 900000)):
        trade(actor, registry, engine, START + offset, 95000.0 + i * (-1 if i % 2 else 1), 0.25, bool(i % 2))
    assert_writes_equal([('state', engine.vwap_state())], [('state', actor._calc.get_indicators())])


@pytest.mark.parametrize('tf', ['5m', '15m', '1h', '4h', '1D'])
def test_bar_types_and_empty_bars(tf):
    actor, registry, engine = pair()
    close(actor, registry, engine, START, tf, 0.0)
    trade(actor, registry, engine, START + 1)
    close(actor, registry, engine, START + 86400000, tf, 0.0)
    close(actor, registry, engine, START + 86400001, tf, 2.0)


@pytest.mark.parametrize('date', ['2026-01-03', '2026-01-05', '2026-02-01', '2026-04-01'])
def test_checkpoint_and_calendar_resume(date):
    boundary = int(datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp() * 1000)
    rows = [dict(open=98.0, high=110.0, low=90.0, close=100.0, volume=10.0)]
    actor, registry, engine = pair(rows)
    trade(actor, registry, engine, boundary - 1000, 100.0, 2.0)
    close(actor, registry, engine, boundary, volume=3.0)
    engine = pickle.loads(pickle.dumps(engine))
    trade(actor, registry, engine, boundary + 1000, 102.0, 3.0)
    close(actor, registry, engine, boundary + 86400000)


def test_judge_invalid_reclaim_restore_is_atomic():
    engine = IndicatorEngine()
    before = engine.__getstate__()
    slots = list(pickle.loads(before))
    index = engine.checkpoint_slot_names().index('vwap')
    vwap = list(slots[index])
    vwap[5] = ('SIDEWAYS', 'BOGUS_RECLAIM', 0.0)
    slots[index] = tuple(vwap)
    with pytest.raises(ValueError, match='^invalid vwap state$'):
        engine.__setstate__(pickle.dumps(tuple(slots)))
    assert engine.__getstate__() == before


def test_malformed_checkpoint():
    engine = IndicatorEngine()
    engine.vwap_seed([])
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('vwap')] = ()
    with pytest.raises(ValueError, match='invalid vwap state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


@pytest.mark.parametrize('ts,price,size', [
    (0, 100.0, 1.0), (START, float('nan'), 1.0),
    (START, float('inf'), 1.0), (START, -float('inf'), 1.0),
    (START, 100.0, float('nan')), (START, 100.0, float('inf')),
    (START, 100.0, -float('inf')), (START, 100.0, 0.0),
    (START, -0.0, -0.0),
])
def test_edge_trade(ts, price, size):
    actor, registry, engine = pair()
    trade(actor, registry, engine, ts, price, size)


@pytest.mark.parametrize('offset', [-1000, -501, -500, -128, -1, 1, 999])
def test_near_midnight_ns(offset):
    actor, registry, engine = pair()
    boundary = int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp()) * 1_000_000_000
    trade(actor, registry, engine, boundary // 1_000_000 - 2000, 100.0)
    trade(actor, registry, engine, boundary // 1_000_000, 101.0, ns=boundary + offset)
    close(actor, registry, engine, boundary // 1_000_000, ns=boundary + offset)


@pytest.mark.parametrize('rows', [[], [dict(open=98.0, high=110.0, low=90.0, close=100.0, volume=10.0)]])
def test_host_full_start_seed_and_restore(monkeypatch, tmp_path, rows):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    left, right = RecordingRegistry(), RecordingRegistry()
    actor = VWAPActor(left, data_dir=tmp_path, replay_start_ms=START)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='vwap', replay_start_ms=START)
    calls = []
    def load(path, start):
        calls.append((path, start))
        return list(rows)
    monkeypatch.setattr('backend_nautilus.indicators.general.vwap_actor.aggregate_klines_1d', load)
    monkeypatch.setattr('backend_nautilus.indicators.native_engine_actor.aggregate_klines_1d', load)
    for cls in (VWAPActor, NativeEngineActor):
        monkeypatch.setattr(cls, 'subscribe_trade_ticks', lambda *_: None)
        monkeypatch.setattr(cls, 'subscribe_bars', lambda *_: None)
    published = []
    actor.publish_data = lambda dt, snap: published.append(('python', dt, snap.indicators, list(left.events)))
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda self, dt, snap: published.append(('native', dt, snap.indicators, list(right.events))))
    actor.on_start()
    host.on_start()
    assert calls == [(tmp_path, START), (tmp_path, START)]
    assert_writes_equal(right.events, left.events)
    assert left.events == []  # Includes the pre-restore on_start phase (L7).
    for i in range(5):
        value = tick(START + i * 250, 100.0 + i)
        actor.on_trade_tick(value)
        host.on_trade_tick(value)
        assert_writes_equal(right.events, left.events)
    host._engine = pickle.loads(pickle.dumps(host._engine))
    value = bar(START + 86400000, '1D')
    value.open, value.high, value.low, value.close, value.volume = 100.0, 110.0, 90.0, 105.0, 5.0
    actor.on_bar(value)
    host.on_bar(value)
    assert_writes_equal(right.events, left.events)
    assert len(published) == 2
    assert published[0][0] == 'python' and published[1][0] == 'native'
    assert published[0][1] == published[1][1]
    assert_writes_equal(published[1][2:], published[0][2:])
