"""Imbalance actor parity contract, before native methods exist.

imbalance_seed(trades, replay_start_ms, timeframes) replays normalized warmup
aggTrades with the actor's filtering, sorting and period closure semantics.
imbalance_on_trade(ts_ms, price, size, is_buyer_maker) returns ordered writes,
including the actor's 1000ms live throttle. imbalance_on_bar(tf, ts_event_ns,
ts_init_ns) returns ordered writes and ('__data__', constructor_kwargs) at
publication. imbalance_state() maps TFs to get_all_indicators dictionaries.
The actor reads no registry values and has no reset timers. Warmup is supplied
at construction, not on_start; on_start only subscribes to trades and bars.
"""
import pickle
from unittest.mock import patch

import pytest
from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.orderflow.imbalance import IMBALANCE_LOOKBACK, TIMEFRAMES
from backend_nautilus.indicators.orderflow.imbalance_actor import ImbalanceActor, ImbalanceSnapshot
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


def pair(trades=None):
    registry = RecordingRegistry()
    actor = ImbalanceActor(registry, imbalance_warmup_trades=trades, replay_start_ms=START)
    actor.publish_data = lambda *_: None
    engine = IndicatorEngine()
    if trades is not None:
        engine.imbalance_seed(trades, START, list(TIMEFRAMES))
    return actor, registry, engine


def trade(actor, registry, engine, ts, price=95000.0, size=1.0, seller=False):
    value = tick(ts, price)
    value.size = size
    value.aggressor_side = AggressorSide.SELLER if seller else AggressorSide.BUYER
    registry.events.clear()
    actor.on_trade_tick(value)
    assert_writes_equal(engine.imbalance_on_trade(ts, price, size, seller), registry.events)


def close(actor, registry, engine, ts, tf):
    value = bar(ts, tf)
    captured = []

    class CaptureSnapshot(ImbalanceSnapshot):
        def __new__(cls, **kwargs):
            captured.append(kwargs.copy())
            return super().__new__(cls, **kwargs)

    registry.events.clear()
    actor.publish_data = lambda *_: registry.events.append(('__data__', captured[-1]))
    with patch('backend_nautilus.indicators.orderflow.imbalance_actor.ImbalanceSnapshot', CaptureSnapshot):
        actor.on_bar(value)
    assert_writes_equal(engine.imbalance_on_bar(tf, value.ts_event, value.ts_init), registry.events)


def test_trade_order_and_throttle():
    actor, registry, engine = pair()
    for i, offset in enumerate((0, 100, 200, 300, 400, 999, 1000, 1001, 1999, 2000)):
        trade(actor, registry, engine, START + offset, 95000.0 + 10 * i, seller=bool(i % 2))
        if offset == 1000:
            assert len(registry.events) == 35
        if offset in (999, 1001, 1999):
            assert registry.events == []


@pytest.mark.parametrize('tf', list(TIMEFRAMES))
def test_bars_history_and_snapshot(tf):
    actor, registry, engine = pair()
    period = TIMEFRAMES[tf] * 1000
    for i in range(IMBALANCE_LOOKBACK[tf] + 3):
        for j in range(5):
            trade(actor, registry, engine, START + i * period + j * 1000 + 1,
                  95000.0 + j * 10, 0.25 + i % 3, bool(i % 2))
        close(actor, registry, engine, START + (i + 1) * period, tf)
    assert_writes_equal([(tf, engine.imbalance_state()[tf])],
                        [(tf, actor._calc.get_all_indicators(tf))])
    assert registry.events[-1][1]['tf'] == tf


def test_empty_bars():
    actor, registry, engine = pair()
    for tf, seconds in TIMEFRAMES.items():
        close(actor, registry, engine, START + seconds * 1000, tf)
        assert registry.get(f'imbalance_dominant_{tf}') == 'NEUTRAL'


def test_full_on_start_warmup_and_subscriptions(monkeypatch):
    rows = [dict(timestamp=START - 600000, price=95000.0, quantity=2.0, is_buyer_maker=False),
            dict(timestamp=START - 1, price=95010.0, quantity=1.0, is_buyer_maker=True),
            dict(timestamp=START, price=95100.0, quantity=9.0, is_buyer_maker=False)]
    actor, registry, engine = pair(rows)
    calls = []
    monkeypatch.setattr(ImbalanceActor, 'subscribe_trade_ticks', lambda self, instrument: calls.append(('trade', instrument)))
    monkeypatch.setattr(ImbalanceActor, 'subscribe_bars', lambda self, bt: calls.append(('bar', bt)))
    actor.on_start()
    assert [kind for kind, _ in calls] == ['trade'] + ['bar'] * 5
    assert actor._imbalance_warmup_result.processed_trades == 2
    for tf, seconds in TIMEFRAMES.items():
        close(actor, registry, engine, START + seconds * 1000, tf)


def test_checkpoint_mid_window_preserves_throttle_and_periods():
    actor, registry, engine = pair()
    for i in range(6):
        trade(actor, registry, engine, START + i * 200, 95000.0 + i * 10)
    close(actor, registry, engine, START + 1200, '5m')
    engine = pickle.loads(pickle.dumps(engine))
    for i in range(7):
        trade(actor, registry, engine, START + 1300 + i * 200, 95100.0 + i * 10, seller=True)
    for tf, seconds in TIMEFRAMES.items():
        close(actor, registry, engine, START + seconds * 1000, tf)


def test_rejects_malformed_checkpoint():
    engine = IndicatorEngine()
    engine.imbalance_seed([], START, list(TIMEFRAMES))
    state = list(pickle.loads(engine.__getstate__()))
    state[engine.checkpoint_slot_names().index('imbalance')] = ()
    with pytest.raises(ValueError, match='invalid imbalance state'):
        IndicatorEngine().__setstate__(pickle.dumps(tuple(state)))


@pytest.mark.parametrize('ts,price,size', [
    (0, 95000.0, 1.0), (START + 1, float('nan'), 1.0),
    (START + 1, float('inf'), 1.0), (START + 1, -float('inf'), 1.0),
    (START + 1, 95000.0, float('nan')), (START + 1, 95000.0, float('inf')),
    (START + 1, 95000.0, -float('inf')), (START + 1, 95000.0, 0.0),
])
def test_edge_trade_and_bar(ts, price, size):
    actor, registry, engine = pair()
    value = tick(ts, price)
    value.size = size

    def outcome(call):
        try:
            return ('ok', call())
        except Exception as exc:
            return ('error', type(exc), str(exc))

    expected = outcome(lambda: actor.on_trade_tick(value))
    actual = outcome(lambda: engine.imbalance_on_trade(ts, price, size, False))
    if expected[0] == 'error':
        assert actual == expected
    else:
        assert actual[0] == 'ok', actual
        assert_writes_equal(actual[1], registry.events)
        close(actor, registry, engine, ts + 300000, '5m')


def test_host_warmup_and_synthetic_close(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    rows = [dict(timestamp=START - 600000, price=95000.0, quantity=2.0, is_buyer_maker=False),
            dict(timestamp=START - 1, price=95010.0, quantity=1.0, is_buyer_maker=True)]
    left, right = RecordingRegistry(), RecordingRegistry()
    actor = ImbalanceActor(left, data_dir=tmp_path, imbalance_warmup_trades=rows, replay_start_ms=START)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='imbalance', imbalance_warmup_trades=iter(rows), replay_start_ms=START)
    assert_writes_equal(list(host._engine.imbalance_state().items()),
                        [(tf, actor._calc.get_all_indicators(tf)) for tf in TIMEFRAMES])
    fake = tick(START, 95000.0)
    fake.trade_id = 'NATIVE-CLOSE-1'
    actor.on_trade_tick(fake)
    host.on_trade_tick(fake)
    assert_writes_equal(right.events, left.events)
    assert_writes_equal(list(host._engine.imbalance_state().items()),
                        [(tf, actor._calc.get_all_indicators(tf)) for tf in TIMEFRAMES])


def test_host_public_reseed_result_and_subsequent_bars(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    left, right = RecordingRegistry(), RecordingRegistry()
    actor = ImbalanceActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='imbalance')
    actor.publish_data = lambda *_: None
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda *_: None)
    rows = [dict(timestamp=0, price=100., quantity=1., is_buyer_maker=False)]
    for data in (rows, []):
        expected = actor.seed_from_aggtrades(iter(data), replay_start_ms=300000, timeframes=('5m',))
        actual = host.seed_from_aggtrades(iter(data), replay_start_ms=300000, timeframes=('5m',))
        assert (actual.status, actual.processed_trades, actual.closed_periods) == (
            expected.status, expected.processed_trades, expected.closed_periods)
        assert host._imbalance_warmup_result is actual
        assert_writes_equal(list(host._engine.imbalance_state().items()),
                            [(tf, expected.calculator.get_all_indicators(tf)) for tf in TIMEFRAMES])
        left.events.clear(); right.events.clear()
        actor.on_bar(bar(START + 300000, '5m'))
        host.on_bar(bar(START + 300000, '5m'))
        assert_writes_equal(right.events, left.events)


def test_host_seed_result_calculator_tracks_later_trades_and_closes(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    actor = ImbalanceActor(RecordingRegistry(), data_dir=tmp_path)
    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='imbalance')
    actor.publish_data = lambda *_: None
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda *_: None)
    rows = [dict(timestamp=0, price=100., quantity=1., is_buyer_maker=False)]
    expected = actor.seed_from_aggtrades(rows, replay_start_ms=300000, timeframes=('5m',))
    actual = host.seed_from_aggtrades(rows, replay_start_ms=300000, timeframes=('5m',))
    actor.on_trade_tick(tick(300010, 130.))
    host.on_trade_tick(tick(300010, 130.))
    actor.on_bar(bar(600000, '5m'))
    host.on_bar(bar(600000, '5m'))
    expected_indicators = expected.calculator.get_all_indicators('5m')
    assert expected_indicators['imbalance_buy_zones_5m'][0]['price'] == 130.
    assert actual.calculator.get_all_indicators('5m') == expected_indicators


def test_host_seed_result_calculator_mutations_match_python(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    actor = ImbalanceActor(RecordingRegistry(), data_dir=tmp_path)
    host = NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='imbalance')
    expected = actor.seed_from_aggtrades([], replay_start_ms=300000, timeframes=('5m',)).calculator
    actual = host.seed_from_aggtrades([], replay_start_ms=300000, timeframes=('5m',)).calculator
    for price in (100., 110., 120.):
        trade = dict(price=price, quantity=1., is_buyer_maker=False)
        assert actual.add_trade(trade) == expected.add_trade(trade)
    assert actual.close_period('5m') == expected.close_period('5m')
    assert actual.get_all_indicators('5m') == expected.get_all_indicators('5m')


def test_reseed_detached_calculator_mutates_independently(tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    actors = [ImbalanceActor(RecordingRegistry(), data_dir=tmp_path),
              NativeEngineActor(RecordingRegistry(), data_dir=tmp_path, slot='imbalance')]
    old = [a.seed_from_aggtrades([], replay_start_ms=300000, timeframes=('5m',)).calculator for a in actors]
    new = [a.seed_from_aggtrades([], replay_start_ms=300000, timeframes=('5m',)).calculator for a in actors]
    for i in range(5):
        trade = dict(price=100. + i * 10, quantity=1., is_buyer_maker=False)
        for calc in old:
            calc.add_trade(trade)
    assert old[1].get_current_indicators('5m') == old[0].get_current_indicators('5m')
    assert new[1].get_current_indicators('5m') == new[0].get_current_indicators('5m') == {}
    assert old[1].close_period('5m') == old[0].close_period('5m')
    assert new[1].get_all_indicators('5m') == new[0].get_all_indicators('5m')


def test_negative_zero_price_level_matches_python_bits():
    import math
    actor, registry, engine = pair()
    trade(actor, registry, engine, START, -0.0, 1.0)
    close(actor, registry, engine, START + 300000, '5m')
    level = engine.imbalance_state()['5m']['imbalance_buy_zones_5m'][0]['price']
    assert math.copysign(1.0, level) == 1.0


def test_host_lifecycle_and_publication(monkeypatch, tmp_path):
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    left, right = RecordingRegistry(), RecordingRegistry()
    actor = ImbalanceActor(left, data_dir=tmp_path)
    host = NativeEngineActor(right, data_dir=tmp_path, slot='imbalance', replay_start_ms=START)
    calls = []
    monkeypatch.setattr(ImbalanceActor, 'subscribe_trade_ticks', lambda self, instrument: calls.append(('trade', instrument)))
    monkeypatch.setattr(ImbalanceActor, 'subscribe_bars', lambda self, bt: calls.append(('bar', bt)))
    monkeypatch.setattr(NativeEngineActor, 'subscribe_trade_ticks', lambda self, instrument: calls.append(('trade', instrument)))
    monkeypatch.setattr(NativeEngineActor, 'subscribe_bars', lambda self, bt: calls.append(('bar', bt)))
    snapshots = []
    snapshot_kwargs = []
    class CaptureSnapshot(ImbalanceSnapshot):
        def __new__(cls, **kwargs):
            snapshot_kwargs.append(kwargs.copy())
            return super().__new__(cls, **kwargs)
    monkeypatch.setattr('backend_nautilus.indicators.orderflow.imbalance_actor.ImbalanceSnapshot', CaptureSnapshot)
    monkeypatch.setattr('backend_nautilus.indicators.native_engine_actor.ImbalanceSnapshot', CaptureSnapshot)
    actor.publish_data = lambda dt, snap: snapshots.append(('python', dt, snap, list(left.events)))
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda self, dt, snap: snapshots.append(('native', dt, snap, list(right.events))))
    actor.on_start()
    host.on_start()
    assert [x[0] for x in calls] == (['trade'] + ['bar'] * 5) * 2
    for i in range(6):
        t = tick(START + i * 1000, 95000.0 + i * 10)
        actor.on_trade_tick(t)
        host.on_trade_tick(t)
    host._engine = pickle.loads(pickle.dumps(host._engine))
    for tf, seconds in TIMEFRAMES.items():
        b = bar(START + seconds * 1000, tf)
        actor.on_bar(b)
        host.on_bar(b)
    assert_writes_equal(right.events, left.events)
    assert len(snapshots) == len(snapshot_kwargs) == 10
    for p, n, p_kwargs, n_kwargs in zip(snapshots[::2], snapshots[1::2], snapshot_kwargs[::2], snapshot_kwargs[1::2]):
        assert p[0] == 'python' and n[0] == 'native'
        assert isinstance(n[2], ImbalanceSnapshot)
        assert p[1] == n[1]
        assert_writes_equal([('data', n_kwargs), ('before', n[3])],
                            [('data', p_kwargs), ('before', p[3])])
