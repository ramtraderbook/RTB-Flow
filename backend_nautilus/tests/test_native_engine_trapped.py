"""TrappedActor parity contract before the native slot exists.

trapped_seed() initializes the actor's empty, unseeded detector; on_start only
subscribes. trapped_on_trade(ts_ms, price, size, is_buyer_maker) returns
ordered writes (always empty: this actor has no live throttle). trapped_on_bar
(tf, ts_event_ns, ts_init_ns) returns ordered writes followed by
('__data__', TrappedSnapshot constructor kwargs). trapped_state() maps each
TF to its get_all_indicators dict. No registry keys or Data objects are
consumed, and there are no calendar timers. Bar time uses the full ns value.
"""
import pickle


def test_invalid_checkpoint_envelope_is_value_error():
    from backend_nautilus.native.engine_native import IndicatorEngine
    for payload in (b'', pickle.dumps([])):
        engine = IndicatorEngine()
        with pytest.raises(ValueError):
            engine.__setstate__(payload)
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.orderflow.trapped import TIMEFRAMES, MAX_BARS_AGE
from backend_nautilus.indicators.orderflow.trapped_actor import TrappedActor, TrappedSnapshot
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
    actor = TrappedActor(registry)
    engine = IndicatorEngine()
    engine.trapped_seed()
    return actor, registry, engine


def trade(actor, registry, engine, ts, price=95000.0, size=1.0, seller=False):
    value = tick(ts, price)
    value.size = size
    value.aggressor_side = AggressorSide.SELLER if seller else AggressorSide.BUYER
    registry.events.clear()
    actor.on_trade_tick(value)
    assert_writes_equal(engine.trapped_on_trade(ts, price, size, seller), registry.events)
    assert registry.events == []


def close(actor, registry, engine, ts, tf, ns=None):
    value = bar(ts, tf)
    if ns is not None:
        value.ts_event = ns
        value.ts_init = ns + 17
    captured = []

    class CaptureSnapshot(TrappedSnapshot):
        def __new__(cls, **kwargs):
            captured.append(kwargs.copy())
            return super().__new__(cls, **kwargs)

    registry.events.clear()
    actor.publish_data = lambda *_: registry.events.append(('__data__', captured[-1]))
    with patch('backend_nautilus.indicators.orderflow.trapped_actor.TrappedSnapshot', CaptureSnapshot):
        actor.on_bar(value)
    assert_writes_equal(engine.trapped_on_bar(tf, value.ts_event, value.ts_init), registry.events)
    assert len(registry.events) == 17
    assert registry.events[-1][1]['tf'] == tf
    assert_writes_equal([(tf, engine.trapped_state()[tf])],
                        [(tf, actor._calc.get_all_indicators(tf))])


@pytest.mark.parametrize('ts', [2**63 - 1, 2**63, 2**64 - 1])
@pytest.mark.parametrize('entry', [
    'absorption_trade', 'absorption_bar', 'trapped_trade', 'trapped_bar', 'level_trade', 'level_bar',
    'confluence_trade', 'confluence_bar', 'ema_trade', 'ema_bar', 'ema_data',
])
def test_tanda4_entry_points_accept_uint64_timestamps(ts, entry):
    engine = IndicatorEngine()
    calls = {
        'absorption_trade': lambda: engine.absorption_on_trade(ts, 100., 1., False),
        'absorption_bar': lambda: engine.absorption_on_bar('5m', ts, ts),
        'trapped_trade': lambda: engine.trapped_on_trade(ts, 100., 1., False),
        'trapped_bar': lambda: engine.trapped_on_bar('5m', ts, ts),
        'level_trade': lambda: engine.level_rejection_on_trade(ts, 100., 1., False),
        'level_bar': lambda: engine.level_rejection_on_bar('1h', ts, {}),
        'confluence_trade': lambda: engine.flow_confluence_on_trade(ts, 100., 1., False),
        'confluence_bar': lambda: engine.flow_confluence_on_bar('5m', ts, ts, {}),
        'ema_trade': lambda: engine.flow_ema_on_trade(ts, 100., 1., False),
        'ema_bar': lambda: engine.flow_ema_on_bar('5m', ts, ts),
        'ema_data': lambda: engine.flow_ema_on_data('5m', {}, ts, ts),
    }
    writes = calls[entry]()
    if entry in ('absorption_bar', 'trapped_bar'):
        assert writes[-1][1]['ts_event'] == ts
        assert writes[-1][1]['ts_init'] == ts


@pytest.mark.parametrize('ts', [2**63 - 1, 2**63, 2**64 - 1])
@pytest.mark.parametrize('slot', ['trapped', 'absorption', 'level_rejection', 'flow_confluence', 'flow_ema'])
def test_uint64_host_matches_python_actor(ts, slot, monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    from backend_nautilus.indicators.orderflow.absorption_actor import AbsorptionActor
    from backend_nautilus.indicators.orderflow.level_rejection_actor import LevelRejectionActor
    from backend_nautilus.indicators.orderflow.flow_confluence_actor import FlowConfluenceActor
    from backend_nautilus.indicators.orderflow.flow_ema_actor import FlowEmaActor
    from backend_nautilus.indicators.orderflow.delta_actor import DeltaSnapshot
    from nautilus_trader.model.identifiers import InstrumentId

    left, right = RecordingRegistry(), RecordingRegistry()
    cls = {'trapped': TrappedActor, 'absorption': AbsorptionActor,
           'level_rejection': LevelRejectionActor, 'flow_confluence': FlowConfluenceActor,
           'flow_ema': FlowEmaActor}[slot]
    actor = cls(left, InstrumentId.from_str('BTCUSDT-PERP.BINANCE')) if slot == 'flow_ema' else cls(left)
    host = NativeEngineActor(right, data_dir=tmp_path, slot=slot)
    snapshots = []
    if slot in ('trapped', 'absorption'):
        from backend_nautilus.indicators.orderflow.absorption_actor import AbsorptionSnapshot
        base = TrappedSnapshot if slot == 'trapped' else AbsorptionSnapshot
        captured = []
        class CaptureSnapshot(base):
            def __new__(cls, **kwargs):
                captured.append(kwargs.copy())
                return super().__new__(cls, **kwargs)
        module = f'backend_nautilus.indicators.orderflow.{slot}_actor'
        monkeypatch.setattr(f'{module}.{base.__name__}', CaptureSnapshot)
        monkeypatch.setattr(f'backend_nautilus.indicators.native_engine_actor.{base.__name__}', CaptureSnapshot)
        monkeypatch.setattr(cls, 'publish_data', lambda self, dt, snap: snapshots.append(('python', captured[-1])))
        monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda self, dt, snap: snapshots.append(('native', captured[-1])))
    if slot in ('trapped', 'absorption', 'level_rejection'):
        value = tick(1000, 100.)
        value.ts_event = value.ts_init = ts
        actor.on_trade_tick(value); host.on_trade_tick(value)
        assert_writes_equal(right.events, left.events)
    if slot == 'flow_ema':
        value = DeltaSnapshot(instrument_id='BTCUSDT-PERP.BINANCE', timeframe='5m',
                              ts_event=ts, ts_init=ts, indicators={'delta_5m': 1.})
        actor.on_data(value); host.on_data(value)
    else:
        value = bar(1000, '1h')
        value.ts_event = value.ts_init = ts
        actor.on_bar(value); host.on_bar(value)
    assert_writes_equal(right.events, left.events)
    if snapshots:
        assert snapshots[0][0] == 'python' and snapshots[1][0] == 'native'
        assert_writes_equal([('snapshot', snapshots[1][1:])], [('snapshot', snapshots[0][1:])])


def test_ordered_trade_writes_without_throttle():
    actor, registry, engine = pair()
    for i, offset in enumerate((0, 1, 249, 250, 999, 1000, 1001)):
        trade(actor, registry, engine, START + offset, 95000 + 50 * i, 0.25, bool(i % 2))
    close(actor, registry, engine, START + 300000, '5m')


@pytest.mark.parametrize('tf', list(TIMEFRAMES))
def test_bars_zones_percentiles_and_expiry(tf):
    actor, registry, engine = pair()
    period = TIMEFRAMES[tf] * 1000
    for i in range(MAX_BARS_AGE[tf] + 3):
        for j in range(4):
            trade(actor, registry, engine, START + i * period + j,
                  95000 + ((i + j) % 5) * 100, 0.25 + j, bool(j % 2))
        close(actor, registry, engine, START + (i + 1) * period, tf)


def test_empty_bars_and_snapshot_debounce():
    actor, registry, engine = pair()
    for tf in TIMEFRAMES:
        for offset in (0, 9999, 10000, 10001, 20000):
            close(actor, registry, engine, offset, tf)


def test_checkpoint_mid_window_and_resume():
    actor, registry, engine = pair()
    for i in range(8):
        trade(actor, registry, engine, START + i, 95000 + i * 50, i + 1, bool(i % 2))
    close(actor, registry, engine, START + 300000, '5m')
    trade(actor, registry, engine, START + 300001, 94000, 3)
    engine = pickle.loads(pickle.dumps(engine))
    for tf, seconds in TIMEFRAMES.items():
        close(actor, registry, engine, START + seconds * 1000, tf)
    trade(actor, registry, engine, START + 90000000, 96000, 2, True)
    close(actor, registry, engine, START + 90001000, '5m')


def test_rejected_checkpoint_leaves_every_slot_unchanged():
    engine = IndicatorEngine()
    engine.flow_ema_on_data('5m', {'delta_5m': 10.0}, 0, 0)
    engine.trapped_on_trade(0, 100., 1., False)
    before = engine.__getstate__()
    replacement = IndicatorEngine()
    replacement.flow_ema_on_data('5m', {'delta_5m': 200.0}, 0, 0)
    state = list(pickle.loads(replacement.__getstate__()))
    index = replacement.checkpoint_slot_names().index('trapped')
    trapped = list(state[index])
    trapped[0] = []
    state[index] = tuple(trapped)
    with pytest.raises(ValueError, match='invalid trapped state'):
        engine.__setstate__(pickle.dumps(tuple(state)))
    assert engine.__getstate__() == before
    assert engine.flow_ema_state()['5m'] == 10.0


@pytest.mark.parametrize('which', [0, 1])
def test_rejects_duplicate_trapped_price_keys(which):
    engine = IndicatorEngine()
    state = list(pickle.loads(engine.__getstate__()))
    index = engine.checkpoint_slot_names().index('trapped')
    trapped = list(state[index])
    entry = (100., 1., 0.) if which == 0 else (100., 1., 0., 0)
    trapped[which][0] = [entry, entry]
    state[index] = tuple(trapped)
    before = engine.__getstate__()
    with pytest.raises(ValueError, match='invalid trapped state'):
        engine.__setstate__(pickle.dumps(tuple(state)))
    assert engine.__getstate__() == before


def test_rejects_malformed_checkpoint():
    engine = IndicatorEngine()
    engine.trapped_seed()
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('trapped')] = ()
    with pytest.raises(ValueError, match='invalid trapped state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


@pytest.mark.parametrize('ts,price,size', [
    (0, 95000.0, 1.0), (START + 1, float('nan'), 1.0),
    (START + 1, float('inf'), 1.0), (START + 1, -float('inf'), 1.0),
    (START + 1, 95000.0, float('nan')), (START + 1, 95000.0, float('inf')),
    (START + 1, 95000.0, -float('inf')), (START + 1, 95000.0, 0.0),
    (START + 1, -0.0, -0.0),
])
def test_edge_trade_exception_or_writes(ts, price, size):
    actor, registry, engine = pair()
    value = tick(ts, price)
    value.size = size

    def outcome(call):
        try:
            return ('ok', call())
        except Exception as exc:
            return ('error', type(exc), str(exc))

    expected = outcome(lambda: actor.on_trade_tick(value))
    actual = outcome(lambda: engine.trapped_on_trade(ts, price, size, False))
    if expected[0] == 'error':
        assert actual == expected
        assert registry.events == []
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)
        close(actor, registry, engine, ts + 300000, '5m')


@pytest.mark.parametrize('offset', [-1000, -501, -500, -128, -1, 1, 999])
def test_submicrosecond_midnight_bar(offset):
    actor, registry, engine = pair()
    midnight = int(datetime(2026, 8, 3, tzinfo=timezone.utc).timestamp()) * 1_000_000_000
    trade(actor, registry, engine, midnight // 1_000_000 - 1000, 95000)
    close(actor, registry, engine, midnight // 1_000_000, '5m', midnight + offset)
    close(actor, registry, engine, midnight // 1_000_000 + 10000, '5m', midnight + offset + 10_000_000_000)


def test_host_full_on_start_publication_and_resume(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    left, right = RecordingRegistry(), RecordingRegistry()
    actor = TrappedActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='trapped')
    calls, snapshots, kwargs = [], [], []
    for cls in (TrappedActor, NativeEngineActor):
        monkeypatch.setattr(cls, 'subscribe_trade_ticks', lambda self, instrument: calls.append(('trade', instrument)))
        monkeypatch.setattr(cls, 'subscribe_bars', lambda self, bt: calls.append(('bar', bt)))

    class CaptureSnapshot(TrappedSnapshot):
        def __new__(cls, **kw):
            kwargs.append(kw.copy())
            return super().__new__(cls, **kw)

    monkeypatch.setattr('backend_nautilus.indicators.orderflow.trapped_actor.TrappedSnapshot', CaptureSnapshot)
    monkeypatch.setattr('backend_nautilus.indicators.native_engine_actor.TrappedSnapshot', CaptureSnapshot)
    actor.publish_data = lambda dt, snap: snapshots.append(('python', dt, snap, list(left.events)))
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda self, dt, snap: snapshots.append(('native', dt, snap, list(right.events))))
    actor.on_start()
    host.on_start()
    assert [kind for kind, _ in calls] == (['trade'] + ['bar'] * 5) * 2
    for i in range(8):
        value = tick(START + i * 250, 95000 + 50 * i)
        value.aggressor_side = AggressorSide.SELLER if i % 2 else AggressorSide.BUYER
        actor.on_trade_tick(value)
        host.on_trade_tick(value)
        assert_writes_equal(right.events, left.events)
    host._engine = pickle.loads(pickle.dumps(host._engine))
    for tf, seconds in TIMEFRAMES.items():
        value = bar(START + seconds * 1000, tf)
        actor.on_bar(value)
        host.on_bar(value)
    assert_writes_equal(right.events, left.events)
    assert len(snapshots) == len(kwargs) == 10
    for p, n, pk, nk in zip(snapshots[::2], snapshots[1::2], kwargs[::2], kwargs[1::2]):
        assert p[0] == 'python' and n[0] == 'native'
        assert isinstance(n[2], TrappedSnapshot)
        assert p[1] == n[1]
        assert_writes_equal([('data', nk), ('before', n[3])], [('data', pk), ('before', p[3])])


def test_host_snapshot_nearest_shares_first_zone(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    left, right = RecordingRegistry(), RecordingRegistry()
    actor, host = TrappedActor(left), NativeEngineActor(right, data_dir=tmp_path, slot='trapped')
    snapshots = []
    monkeypatch.setattr(TrappedActor, 'publish_data', lambda self, dt, snap: snapshots.append(snap))
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda self, dt, snap: snapshots.append(snap))
    for i, price in enumerate((100., 89.)):
        value = tick(1000 + i * 300000, price)
        actor.on_trade_tick(value); host.on_trade_tick(value)
        value = bar(300000 + i * 300000, '5m')
        actor.on_bar(value); host.on_bar(value)
    for snap in snapshots[-2:]:
        nearest = snap.indicators['trapped_longs_nearest_5m']
        zones = snap.indicators['trapped_longs_zones_5m']
        assert nearest is zones[0]
        nearest['buy_vol'] = 2.
        assert zones[0]['buy_vol'] == 2.


@pytest.mark.parametrize('volumes', [
    [3., 2., 1., 4.], [float('inf'), 3., 2., 1.],
    [0., -0., 1., 1., 5., 2.], list(range(30, 0, -1)),
])
def test_finite_sort_path_matches_python(volumes):
    actor, registry, engine = pair()
    for i, size in enumerate(volumes):
        trade(actor, registry, engine, 1000 + i, 10000. + 50 * i, size)
    close(actor, registry, engine, 300000, '5m')
    trade(actor, registry, engine, 300001, 1000., 1.)
    close(actor, registry, engine, 600000, '5m')


def test_nan_percentile_matches_python_and_never_panics():
    for count in range(2, 30):
        for pos in range(count):
            actor, registry, engine = pair()
            for i in range(count):
                size = float('nan') if i == pos else float(count - i)
                trade(actor, registry, engine, 1000 + i, 10000. + 50 * i, size)
            close(actor, registry, engine, 300000, '5m')
            trade(actor, registry, engine, 300001, 1000., 1.)
            close(actor, registry, engine, 600000, '5m')
