"""Closed test-owned registered Extras/Velocity composition over synthetic data."""
from decimal import Decimal
from fnmatch import fnmatchcase
from importlib.machinery import ExtensionFileLoader
import importlib.util
import os
from pathlib import Path
import pickle
import tempfile
from unittest.mock import patch
import unittest

import pandas as pd
from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import Bar, BarType, TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.indicators.orderflow.aggtrade_extras_actor import AggTradeOrderFlowExtrasSnapshot
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.rust_engine_oracle.tapes import generate_tape
from backend_nautilus.tests.rust_engine_oracle.recorder import canonical

"""Opt-in paired host uses the same shared engine and ordered side effects."""
import pickle
import importlib.util
from pathlib import Path

import pandas as pd
from backend_nautilus.tests.rust_engine_oracle.tapes import generate_tape
from types import SimpleNamespace

import pytest
from nautilus_trader.model.enums import AggressorSide
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.native.engine_native import IndicatorEngine
from backend_nautilus.registry.adapter import RegistryAdapter


def make_tick(ts, size=0.1, price=68000.0):
    return SimpleNamespace(ts_event=ts, ts_init=ts, price=price, size=size,
                           aggressor_side=AggressorSide.BUYER, trade_id='market')


def hosts(tmp_path):
    registry, engine = RegistryAdapter(), IndicatorEngine()
    extras = NativeEngineActor(registry, data_dir=tmp_path, slot='extras', engine=engine)
    velocity = NativeEngineActor(registry, data_dir=tmp_path, slot='velocity', engine=engine)
    return extras, velocity, registry, engine


def run(tmp_path, fused, nested=False):
    extras, velocity, registry, engine = hosts(tmp_path)
    events, observations = [], []
    old_set = registry.set
    active = [False]
    def data(self, dtype, value):
        events.append(('data', value.source, value.indicators))
        if nested and not active[0] and value.source == 'vpin':
            active[0] = True
            observations.append(pickle.loads(engine.__getstate__()))
            deliver(make_tick(3_000_000_000))
            observations.append(pickle.loads(engine.__getstate__()))
    def write(key, value):
        events.append(('write', key, value))
        old_set(key, value)
    registry.set = write
    def deliver(tick):
        if fused:
            extras.on_paired_trade_tick(velocity, tick)
        else:
            extras.on_trade_tick(tick)
            velocity.on_trade_tick(tick)
    return extras, velocity, engine, events, observations, deliver, data


def test_shared_pair_nested_and_checkpoint(monkeypatch, tmp_path):
    baseline = run(tmp_path, False, True)
    fused = run(tmp_path, True, True)
    current = [None]
    monkeypatch.setattr(NativeEngineActor, 'publish_data', lambda self, dtype, value: current[0](self, dtype, value))
    for result in (baseline, fused):
        extras, velocity, engine, events, observations, deliver, publish = result
        current[0] = publish
        deliver(make_tick(1_000_000_000, 49.9))
        deliver(make_tick(2_000_000_000))
        names = engine.checkpoint_slot_names()
        assert names.index('extras') != names.index('velocity')
        extras._engine = velocity._engine = pickle.loads(pickle.dumps(engine))
        # Continue through the shared restored instance.
        if result is fused:
            extras.on_paired_trade_tick(velocity, make_tick(12_000_000_000))
        else:
            extras.on_trade_tick(make_tick(12_000_000_000))
            velocity.on_trade_tick(make_tick(12_000_000_000))
    assert baseline[3] == fused[3]
    for idx in (12, 13):
        assert [x[idx] for x in baseline[4]] == [x[idx] for x in fused[4]]
        assert pickle.loads(baseline[0]._engine.__getstate__())[idx] == pickle.loads(fused[0]._engine.__getstate__())[idx]


def test_registered_bus_reuses_shared_engine(monkeypatch, tmp_path):
    day = generate_tape(tmp_path, 'boundaries')[0]
    frame = pd.read_parquet(tmp_path / 'btcusdt' / 'aggTrades' / (day + '.parquet'))
    assert len(frame) == 1800
    baseline = registered_run(tmp_path, frame, False)
    fused = registered_run(tmp_path, frame, True)
    assert baseline[:2] == fused[:2]
    assert fused[2]['ticks'] == 1801
    assert fused[2]['bars'] == baseline[2]['bars'] == 415
    assert fused[2]['begin'] == 1801
    assert fused[2]['finish'] == fused[2]['effect'] == 3
    assert sum(event[0] == 'receive' for event in fused[0]) == 418


def test_pair_guards_and_exception_prefix(monkeypatch, tmp_path):
    extras, velocity, registry, engine = hosts(tmp_path)
    other = NativeEngineActor(registry, data_dir=tmp_path, slot='velocity')
    wrong_registry = NativeEngineActor(RegistryAdapter(), data_dir=tmp_path, slot='velocity', engine=engine)
    before = engine.__getstate__()
    for a, b in ((extras, None), (velocity, extras), (extras, other), (extras, wrong_registry)):
        with pytest.raises((TypeError, ValueError)):
            a.on_paired_trade_tick(b, make_tick(1))
        assert engine.__getstate__() == before
    close = make_tick(1)
    close.trade_id = 'NATIVE-CLOSE-1'
    extras.on_paired_trade_tick(velocity, close)
    assert engine.__getstate__() == before
    extras.on_paired_trade_tick(velocity, make_tick(1, 49.9))
    def fail(*args): raise RuntimeError('publish failed')
    monkeypatch.setattr(NativeEngineActor, 'publish_data', fail)
    with pytest.raises(RuntimeError, match='publish failed'):
        extras.on_paired_trade_tick(velocity, make_tick(2))
    state = pickle.loads(engine.__getstate__())
    assert state[engine.checkpoint_slot_names().index('extras')][4] == 1
    assert state[engine.checkpoint_slot_names().index('velocity')][1] == 1

class SharedEngineAdapter:
    def __init__(self):
        self.engine = IndicatorEngine()
    def begin(self, *args):
        return self.engine.extras_velocity_begin(*args)
    def finish(self, *args):
        return self.engine.extras_velocity_finish(*args)
    def extras_on_bar(self, *args):
        return self.engine.extras_on_bar(*args)
    def raw_states(self):
        state = pickle.loads(self.engine.__getstate__())
        names = self.engine.checkpoint_slot_names()
        return state[names.index('extras')], state[names.index('velocity')]

TOPIC = 'data.trades.BINANCE.BTCUSDT-PERP'

def registered_run(root, frame, fused):
    instrument = make_instrument()
    registry = RegistryAdapter()
    events = []
    class Store(dict):
        def __setitem__(self, key, value):
            events.append(('write', canonical(key), canonical(value)))
            super().__setitem__(key, value)
    registry._store = Store()
    with patch.dict(os.environ, {'RTB_NATIVE_ENGINE': 'extras,velocity'}):
        actors, _ = build_raw_actors_and_strategy(registry, root, instrument.id, int(frame.timestamp.iloc[0]), str(root), BacktestConfig(strategy_file=''))
    hosts = [a for a in actors if isinstance(a, NativeEngineActor) and a._native_slot in ('extras', 'velocity')]
    assert [h._native_slot for h in hosts] == ['extras', 'velocity']
    extras, velocity = hosts
    assert extras._engine is velocity._engine
    counts = {'ticks': 0, 'baseline_extras': 0, 'baseline_velocity': 0, 'begin': 0, 'finish': 0, 'quiet': 0, 'effect': 0, 'bars': 0}
    if fused:
        shared = SharedEngineAdapter()
        extras._engine = velocity._engine = shared
    else:
        original_engine = extras._engine
        class CountedEngine:
            def __getattr__(self, name):
                method = getattr(original_engine, name)
                if name not in ('extras_on_trade', 'velocity_on_trade'):
                    return method
                def call(*args):
                    counts['baseline_extras' if name == 'extras_on_trade' else 'baseline_velocity'] += 1
                    return method(*args)
                return call
        extras._engine = velocity._engine = CountedEngine()
    assert extras._engine is velocity._engine
    original_start = NativeEngineActor.on_start
    original_trade = NativeEngineActor.on_trade_tick
    original_bar = NativeEngineActor.on_bar
    original_publish = NativeEngineActor.publish_data
    bus_subscriptions = []
    def received(value):
        if isinstance(value, AggTradeOrderFlowExtrasSnapshot):
            events.append(('receive', canonical(value)))
    def start(self):
        if fused and self is velocity:
            return
        original_start(self)
        if self is extras:
            self.msgbus.subscribe(topic='data.*', handler=received)
    def trade(self, tick):
        if not fused or self is not extras:
            if self is extras: counts['ticks'] += 1
            return original_trade(self, tick)
        counts['ticks'] += 1
        if str(tick.trade_id).startswith('NATIVE-CLOSE-'): return
        counts['begin'] += 1
        pending, writes = self._engine.begin(tick.ts_event, tick.ts_init, float(tick.price), float(tick.size), tick.aggressor_side == AggressorSide.SELLER, tick)
        counts['effect' if pending else 'quiet'] += 1
        if pending:
            self._apply_extras(writes)
            counts['finish'] += 1
            writes = self._engine.finish(tick.ts_event)
        for key, value in writes: self._registry.set(key, value)
    def bar(self, value):
        if self is extras: counts['bars'] += 1
        return original_bar(self, value)
    def publish(self, dtype, data, *args, **kwargs):
        events.append(('publish', canonical([dtype.type.__module__ + '.' + dtype.type.__qualname__, dtype.metadata]), canonical(data)))
        return original_publish(self, dtype, data, *args, **kwargs)
    engine = BacktestEngine(BacktestEngineConfig(trader_id=TraderId('PAIR-TEST-001'), logging=LoggingConfig(log_level='ERROR')))
    engine.add_venue(venue=Venue('BINANCE'), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN, base_currency=USDT, starting_balances=[Money(500.0, USDT)], default_leverage=Decimal('5'))
    engine.add_instrument(instrument)
    ticks = [TradeTick(instrument_id=instrument.id, price=instrument.make_price(row.price), size=instrument.make_qty(row.quantity), aggressor_side=AggressorSide.SELLER if row.is_buyer_maker else AggressorSide.BUYER, trade_id=TradeId(str(row.agg_trade_id)), ts_event=int(row.timestamp)*1_000_000, ts_init=int(row.timestamp)*1_000_000) for row in frame.itertuples()]
    # First tick next UTC day forces daily rollover and a 1D close.
    day = int(frame.timestamp.iloc[0] // 86_400_000 * 86_400_000)
    ns = (day + 86_400_000)*1_000_000
    ticks.append(TradeTick(instrument_id=instrument.id, price=instrument.make_price(100000), size=instrument.make_qty(0.1), aggressor_side=AggressorSide.BUYER, trade_id=TradeId('rollover'), ts_event=ns, ts_init=ns))
    bars = []
    p = instrument.make_price(100000)
    q = instrument.make_qty(1.0)
    for spec, step in [('5-MINUTE', 300_000), ('15-MINUTE', 900_000), ('1-HOUR', 3_600_000), ('4-HOUR', 14_400_000), ('1-DAY', 86_400_000)]:
        bt = BarType.from_str(f'BTCUSDT-PERP.BINANCE-{spec}-LAST-EXTERNAL')
        for ms in range(day + step, day + 86_400_000 + 1, step):
            at = ms * 1_000_000
            bars.append(Bar(bt, p, p, p, p, q, at, at))
    with patch.object(NativeEngineActor, 'on_start', start), patch.object(NativeEngineActor, 'on_trade_tick', trade), patch.object(NativeEngineActor, 'on_bar', bar), patch.object(NativeEngineActor, 'publish_data', publish):
        for host in hosts: engine.add_actor(host)
        try:
            engine.add_data(ticks)
            engine.add_data(bars)
            engine.run(streaming=True)
            bus_subscriptions.extend((getattr(getattr(s.handler, '__self__', None), '_native_slot', None), s.topic) for s in extras.msgbus.subscriptions() if fnmatchcase(TOPIC, s.topic))
            if fused: state = shared.raw_states()
            else:
                slots = pickle.loads(original_engine.__getstate__())
                state = (slots[12], slots[13])
        finally:
            engine.end()
    return events, canonical(state), counts, bus_subscriptions
