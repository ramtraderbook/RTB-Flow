"""Offline real-actor warm-state checks (S8)."""
from pathlib import Path
import io
import math
import pickle
import struct
from collections import defaultdict, deque
from dataclasses import replace
from unittest.mock import patch

import pytest

from backend_nautilus.backtest.actor_planner import full_actor_plan
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
from backend_nautilus.backtest.state_checkpoint import actor_names
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.registry.adapter import RegistryAdapter

SLOTS = ('absorption,aggressive,bar_stats,changepoint,cvd,delta,extras,flow_confluence,'
         'flow_ema,footprint,funding,general_accumulators,imbalance,level_rejection,'
         'liquidation,net_positions,ohlcv,oi_signals,oi_tracker,price_levels,sweep,'
         'technical,trapped,velocity,volume_profile,vwap,vwap_multiperiod')


def build(replay_start_ms=1773100800000, plan=None):
    registry = RegistryAdapter()
    root = Path(__file__).resolve().parents[2]
    config = BacktestConfig(strategy_file='', strategy_name='', date_from='2026-01-01', date_to='2026-01-01',
                            mode='precise', execution_mode='compat_fixed_slippage')
    with patch('backend_nautilus.signals.strategy_loader.load_strategies', return_value=[]):
        actors, _ = build_raw_actors_and_strategy(registry, root / 'missing-offline-data',
            make_instrument().id, replay_start_ms, str(root / 'backend/signals/strategies'), config,
            actor_plan=plan or full_actor_plan(), cache_build=plan is None)
    return actors, registry


def difference(left, right, path='', seen=None):
    """Find the first semantic difference, comparing default factories by value."""
    if seen is None:
        seen = set()
    pair = (id(left), id(right))
    if pair in seen:
        return None
    seen.add(pair)
    if type(left) is not type(right):
        return f'{path}: types {type(left).__name__} != {type(right).__name__}'
    if isinstance(left, float):
        if math.isnan(left) and math.isnan(right):
            return None
        if struct.pack('>d', left) != struct.pack('>d', right):
            return f'{path}: float bits differ: {left!r} != {right!r}'
        return None
    if isinstance(left, defaultdict):
        if (left.default_factory is None) != (right.default_factory is None):
            return f'{path}: default factory presence differs'
        if left.default_factory is not None:
            diff = difference(left.default_factory(), right.default_factory(), path + '.default()', seen)
            if diff:
                return diff
    if isinstance(left, dict):
        if left.keys() != right.keys():
            return f'{path}: keys differ'
        for key in left:
            diff = difference(left[key], right[key], f'{path}[{key!r}]', seen)
            if diff:
                return diff
        return None
    if isinstance(left, (tuple, list, deque)):
        if len(left) != len(right):
            return f'{path}: length differs'
        for i, (a, b) in enumerate(zip(left, right)):
            diff = difference(a, b, f'{path}[{i}]', seen)
            if diff:
                return diff
        return None
    if hasattr(left, '__dict__'):
        return difference(vars(left), vars(right), path, seen)
    try:
        if left == right:
            return None
    except (ValueError, TypeError):
        pass
    if pickle.dumps(left) == pickle.dumps(right):
        return None
    return f'{path}: {left!r} != {right!r}'


@pytest.mark.parametrize('lane', ['python', 'native'])
def test_real_roundtrip(lane, monkeypatch):
    if lane == 'python':
        monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    else:
        monkeypatch.setenv('RTB_NATIVE_ENGINE', SLOTS)
    actors, registry = build()
    for actor in actors:
        print('\nINVENTORY', lane, type(actor).__name__,
              [(key, type(value).__name__) for key, value in vars(actor).items()])
    from backend_nautilus.live.warm_state import WarmStateContext, capture_warm_state, restore_warm_state
    target, target_registry = build()
    context = WarmStateContext('BTCUSDT', actor_names(actors), tuple(SLOTS.split(',')) if lane == 'native' else (), None, 'code', 123, 456)
    from backend_nautilus.live.warm_state import STATE_ATTRIBUTES, RUNTIME_ATTRIBUTES
    from backend_nautilus.backtest.state_checkpoint import _Pickler, _Unpickler
    actors[0]._last_publish_ts_ms = 987
    registry._store['warm-test'] = 42
    target_runtime = [{key: value for key, value in vars(actor).items() if key in RUNTIME_ATTRIBUTES} for actor in target]
    blob = capture_warm_state(actors, registry, context)
    class ReferenceInventory(_Unpickler):
        references = None
        def persistent_load(self, pid):
            if isinstance(pid, tuple) and len(pid) == 2 and pid[0] == 'actor':
                self.references.append(pid[1])
            return super().persistent_load(pid)
    inventory = ReferenceInventory(io.BytesIO(blob), registry=registry, actors=actors, snapper=None)
    inventory.references = []
    inventory.load()
    print(f'CANONICAL_ACTOR_REFERENCES {lane}: {inventory.references}')
    for key, value in [('symbol', 'OTHER'), ('actor_names', tuple(reversed(context.actor_names))),
                       ('native_slots', ('wrong',)), ('native_binary_sha256', 'wrong'), ('code_hash', 'wrong')]:
        with pytest.raises(ValueError):
            restore_warm_state(target, target_registry, blob, replace(context, **{key: value}))
        assert 'warm-test' not in target_registry._store
    payload = _Unpickler(io.BytesIO(blob), registry=registry, actors=actors, snapper=None).load()
    payload['actors'][context.actor_names[0]]['_not_state'] = 1
    bad = io.BytesIO()
    _Pickler(bad, registry=registry, actors=actors, snapper=None).dump(payload)
    with pytest.raises(ValueError):
        restore_warm_state(target, target_registry, bad.getvalue(), context)
    assert 'warm-test' not in target_registry._store
    assert restore_warm_state(target, target_registry, blob, replace(context, last_trade_ts_ms=0, last_trade_id=0)) == context
    assert target_registry._store == registry._store
    assert target[0]._last_publish_ts_ms == 987
    for actor, original in zip(target, target_runtime):
        assert all(vars(actor)[key] is value for key, value in original.items())
    recaptured = capture_warm_state(target, target_registry, context)
    first = _Unpickler(io.BytesIO(blob), registry=registry, actors=actors, snapper=None).load()['actors']
    second = _Unpickler(io.BytesIO(recaptured), registry=registry, actors=actors, snapper=None).load()['actors']
    diffs = []
    for name in first:
        for key in first[name]:
            diff = difference(first[name][key], second[name][key], f'{name}.{key}')
            if diff:
                diffs.append(diff)
    assert not diffs, '\n'.join(diffs)


def test_subset_rejects_reference_to_omitted_actor():
    from backend_nautilus.live.warm_state import WarmStateContext, capture_warm_state, restore_warm_state
    class First:
        pass
    class Second:
        pass
    first, second = First(), Second()
    first._calc = {'linked': second}
    second._calc = 1
    source_registry = RegistryAdapter()
    context = WarmStateContext('BTCUSDT', actor_names([first, second]), (), None, 'code', 1, 1)
    blob = capture_warm_state([first, second], source_registry, context)
    target = First()
    target._calc = 'unchanged'
    target_registry = RegistryAdapter()
    target_registry._store['original'] = 1
    with pytest.raises(ValueError, match='absent actor'):
        restore_warm_state([target], target_registry, blob, context, subset=True)
    assert target._calc == 'unchanged'
    assert target_registry._store == {'original': 1}


class RecordingStore(dict):
    def __init__(self):
        super().__init__()
        self.enabled = False
        self.writes = []

    def __setitem__(self, key, value):
        if self.enabled:
            self.writes.append((key, pickle.loads(pickle.dumps(value))))
        super().__setitem__(key, value)

    def update(self, *args, **kwargs):
        for key, value in dict(*args, **kwargs).items():
            self[key] = value


def replay_engine(actors, registry, instrument, restore=None):
    from decimal import Decimal
    from nautilus_trader.backtest.engine import BacktestEngine
    from nautilus_trader.config import BacktestEngineConfig, LoggingConfig
    from nautilus_trader.model.identifiers import TraderId, Venue
    from nautilus_trader.model.enums import OmsType, AccountType
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.objects import Money
    from backend_nautilus.backtest.state_checkpoint import RestoreActor
    engine = BacktestEngine(BacktestEngineConfig(trader_id=TraderId('WARM-001'), logging=LoggingConfig(log_level='ERROR')))
    engine.add_venue(venue=Venue('BINANCE'), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
                     base_currency=USDT, starting_balances=[Money(500, USDT)], default_leverage=Decimal('5'))
    engine.add_instrument(instrument)
    for actor in actors:
        engine.add_actor(actor)
    if restore is not None:
        engine.add_actor(RestoreActor(restore))
    return engine


def feed(engine, ticks, bars):
    if ticks:
        engine.add_data(ticks, sort=False)
    if bars:
        engine.add_data(bars, sort=False)
    engine.sort_data()
    engine.run(streaming=True)
    engine.clear_data()


@pytest.mark.parametrize('lane', ['python', 'native'])
@pytest.mark.parametrize('cut', ['midbar', 'boundary'])
@pytest.mark.parametrize('subset', [False, True])
def test_warm_replay_writes_match(lane, cut, subset, monkeypatch):
    import pandas as pd
    from backend_nautilus.data.catalog_helpers import bars_from_df
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.identifiers import TradeId
    from backend_nautilus.indicators.native_engine_actor import NATIVE_ENGINE_SHA256
    from backend_nautilus.live.warm_state import WarmStateContext, capture_warm_state, restore_warm_state
    if lane == 'python':
        monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    else:
        monkeypatch.setenv('RTB_NATIVE_ENGINE', SLOTS)
    fixture = Path(__file__).parent / 'fixtures/data/btcusdt/aggTrades/2026-03-10.parquet'
    frame = pd.read_parquet(fixture).sort_values('timestamp', kind='stable').reset_index(drop=True)
    start = int(frame.timestamp.iloc[0]) // 300000 * 300000
    boundary = start + 300000
    cut_ms = boundary if cut == 'boundary' else start + 150000
    end = start + 900000
    frame = frame[(frame.timestamp >= start) & (frame.timestamp < end)]
    assert len(frame) > 2 and (frame.timestamp < cut_ms).any() and (frame.timestamp >= cut_ms).any()
    instrument = make_instrument()
    ticks = [TradeTick(instrument_id=instrument.id, price=instrument.make_price(float(row.price)),
                       size=instrument.make_qty(float(row.quantity)),
                       aggressor_side=AggressorSide.SELLER if row.is_buyer_maker else AggressorSide.BUYER,
                       trade_id=TradeId(str(row.agg_trade_id)), ts_event=int(row.timestamp) * 1000000,
                       ts_init=int(row.timestamp) * 1000000) for row in frame.itertuples(index=False)]
    bars = bars_from_df(frame, instrument, window_end_ms=end)
    split_ns = cut_ms * 1000000
    before_ticks = [x for x in ticks if x.ts_init < split_ns]
    after_ticks = [x for x in ticks if x.ts_init >= split_ns]
    before_bars = [x for x in bars if x.ts_init < split_ns]
    after_bars = [x for x in bars if x.ts_init >= split_ns]
    plan = None
    if subset:
        from backend_nautilus.signals.strategy_loader import load_strategies
        from backend_nautilus.backtest.actor_planner import plan_for_strategies
        strategies_dir = Path(__file__).resolve().parents[2] / 'backend/signals/strategies'
        strategies = load_strategies(str(strategies_dir))
        canonical = set(full_actor_plan().actors)
        plans = [plan_for_strategies([strategy]) for strategy in strategies.values()]
        plan = next(p for p in plans if set(p.actors) < canonical)
    actors, registry = build(start, plan)
    registry._store = RecordingStore()
    engine = replay_engine(actors, registry, instrument)
    feed(engine, before_ticks, before_bars)
    registry._store.enabled = True
    feed(engine, after_ticks, after_bars)
    expected = registry._store.writes
    assert expected, 'no post-cut registry writes'
    engine.dispose()
    actors, registry = build(start)
    registry._store = RecordingStore()
    prefix = replay_engine(actors, registry, instrument)
    feed(prefix, before_ticks, before_bars)
    last = frame[frame.timestamp < cut_ms].iloc[-1]
    context = WarmStateContext('BTCUSDT', actor_names(actors), tuple(SLOTS.split(',')) if lane == 'native' else (),
                               NATIVE_ENGINE_SHA256 if lane == 'native' else None, 'code', int(last.timestamp), int(last.agg_trade_id))
    blob = capture_warm_state(actors, registry, context)
    prefix.dispose()
    target, target_registry = build(start, plan)
    target_registry._store = RecordingStore()
    if subset:
        with pytest.raises(ValueError):
            restore_warm_state(target, target_registry, blob, context)
        with pytest.raises(ValueError):
            restore_warm_state(target, target_registry, blob, replace(context, code_hash='wrong'), subset=True)
    def restore():
        if subset:
            restore_warm_state(target, target_registry, blob, context, subset=True)
        else:
            restore_warm_state(target, target_registry, blob, context)
        target_registry._store.enabled = True
    resumed = replay_engine(target, target_registry, instrument, restore)
    try:
        feed(resumed, after_ticks, after_bars)
        actual = target_registry._store.writes
        assert len(actual) == len(expected), (len(actual), len(expected))
        for i, (a, b) in enumerate(zip(expected, actual)):
            diff = difference(a, b, f'write[{i}]')
            assert diff is None, diff
    finally:
        resumed.dispose()
