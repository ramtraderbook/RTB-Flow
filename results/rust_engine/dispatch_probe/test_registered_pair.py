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

path = Path(__file__).parent / 'target/debug/dispatch_probe.dll'
spec = importlib.util.spec_from_file_location('dispatch_probe', path, loader=ExtensionFileLoader('dispatch_probe', str(path)))
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
TOPIC = 'data.trades.BINANCE.BTCUSDT-PERP'


def run(root, frame, fused):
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
        shared = probe.Pair()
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

class RegisteredTests(unittest.TestCase):
    def test_registered_composition(self):
        with tempfile.TemporaryDirectory(prefix='dispatch-registered-') as scratch:
            root = Path(scratch)
            day = generate_tape(root, 'boundaries')[0]
            frame = pd.read_parquet(root / 'btcusdt' / 'aggTrades' / (day + '.parquet'))
            self.assertEqual(len(frame), 1800)
            baseline = run(root, frame, False)
            fused = run(root, frame, True)
        self.assertEqual(baseline[0], fused[0])
        self.assertEqual(baseline[1], fused[1])
        self.assertEqual(baseline[2]['ticks'], 1801)
        self.assertEqual(fused[2]['ticks'], 1801)
        self.assertEqual((baseline[2]['baseline_extras'], baseline[2]['baseline_velocity']), (1801, 1801))
        self.assertEqual(baseline[2]['bars'], fused[2]['bars'])
        self.assertGreater(fused[2]['quiet'], 0)
        self.assertGreater(fused[2]['effect'], 0)
        self.assertGreater(fused[2]['bars'], 0)
        self.assertEqual(fused[2]['finish'], fused[2]['effect'])
        self.assertTrue(any(event[0] == 'receive' for event in fused[0]))
        self.assertTrue(any(event[0] == 'publish' and "'1D'" in repr(event) for event in fused[0]))
        self.assertEqual([x[0] for x in baseline[3] if x[0] is not None], ['extras', 'velocity'])
        self.assertEqual([x[0] for x in fused[3] if x[0] is not None], ['extras'])
        print('REGISTERED_COUNTS', baseline[2], fused[2], {kind: sum(e[0] == kind for e in fused[0]) for kind in ('write', 'publish', 'receive')}, 'mismatches', 0)

if __name__ == '__main__': unittest.main()
