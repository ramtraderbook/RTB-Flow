"""Synthetic full Cribado composition; grouping is test-only, not a safety claim."""
from collections import Counter
from decimal import Decimal
from fnmatch import fnmatchcase
import sys

from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money
from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS, full_actor_plan
from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.registry.adapter import RegistryAdapter

TOPIC = 'data.trades.BINANCE.BTCUSDT-PERP'


def run(root, monkeypatch, grouped, artificial=False):
    monkeypatch.setenv('RTB_NATIVE_ENGINE', ','.join(sorted(SUPPORTED_NATIVE_SLOTS)))
    instrument = make_instrument()
    registry = RegistryAdapter()
    actors, strategy = build_raw_actors_and_strategy(registry, root, instrument.id, 1785542400000, str(root), BacktestConfig(strategy_file=''), actor_plan=full_actor_plan(), cache_build=True)
    hosts = [a for a in actors if isinstance(a, NativeEngineActor)]
    host_ids = {id(host): host for host in hosts}  # Retain live references; never invoke cross-type equality.
    assert len(host_ids) == 27
    engine = BacktestEngine(BacktestEngineConfig(trader_id=TraderId('FULL-PROBE-001'), logging=LoggingConfig(log_level='ERROR')))
    engine.add_venue(venue=Venue('BINANCE'), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN, base_currency=USDT, starting_balances=[Money(500.0, USDT)], default_leverage=Decimal('5'))
    engine.add_instrument(instrument)
    start = 1785542400000000000
    def tick(name, offset):
        return TradeTick(instrument.id, instrument.make_price(68000), instrument.make_qty(0.1), AggressorSide.BUYER, TradeId(name), start + offset, start + offset)
    handlers = []
    trace = []
    triggered = False
    original_start = NativeEngineActor.on_start
    original_trade = NativeEngineActor.on_trade_tick
    def receive(value):
        for handler in handlers:
            handler(value)
    def start_host(self):
        original_start(self)
        if grouped:
            matches = [s for s in self.msgbus.subscriptions() if fnmatchcase(TOPIC, s.topic)
                       and getattr(s.handler, '__self__', None) is self
                       and getattr(s.handler, '__name__', '') == 'handle_trade_tick']
            assert len(matches) <= 1
            if not matches:
                return
            assert matches[0].priority == 0
            sub = matches[0]
            self.msgbus.unsubscribe(sub.topic, sub.handler)
            handlers.append(sub.handler)
            if len(handlers) == 1:
                self.msgbus.subscribe(TOPIC, receive, priority=0)
    def observer(value):
        trace.append((str(value.trade_id), 'observer'))
    def trade(self, value):
        nonlocal triggered
        name = str(value.trade_id)
        if name != 'warmup':
            trace.append((name, self._native_slot))
        if name == 'outer' and not triggered:
            triggered = True
            self.msgbus.subscribe(TOPIC, observer, priority=0)
            self.msgbus.publish(TOPIC, tick('inner', 2_000_000_000))
        return original_trade(self, value)
    strategy_code = type(strategy).on_trade_tick.__code__
    def profile(frame, event, arg):
        if event == 'call' and frame.f_code is strategy_code:
            name = str(frame.f_locals['tick'].trade_id)
            if name != 'warmup':
                trace.append((name, 'strategy'))
    old = sys.getprofile()
    with monkeypatch.context() as patch:
        patch.setattr(NativeEngineActor, 'on_start', start_host)
        patch.setattr(NativeEngineActor, 'on_trade_tick', trade)
        for actor in actors: engine.add_actor(actor)
        engine.add_actor(BarSnapshotActor(registry, instrument.id))
        engine.add_strategy(strategy)
        engine.add_data([tick('warmup', 0)])
        try:
            engine.run(streaming=True)
            bus = hosts[0].msgbus
            subs = [s for s in bus.subscriptions() if fnmatchcase(TOPIC, s.topic)]
            host_subs = [s for s in subs if id(getattr(s.handler, '__self__', None)) in host_ids
                         and getattr(s.handler, '__name__', '') == 'handle_trade_tick']
            assert len(host_subs) == (0 if grouped else 25)
            assert len(handlers) == (25 if grouped else 0)
            active_hosts = [handler.__self__ for handler in handlers] if grouped else [s.handler.__self__ for s in host_subs]
            assert all(s.priority == 0 for s in subs)
            if artificial:
                assert not grouped
                for sub in host_subs:
                    bus.unsubscribe(sub.topic, sub.handler)
                    handlers.append(sub.handler)
                bus.subscribe(TOPIC, receive, priority=0)
            sys.setprofile(profile)
            bus.publish(TOPIC, tick('outer', 1_000_000_000))
        finally:
            sys.setprofile(old)
            engine.end()
    assert triggered
    expected = Counter({host._native_slot: 1 for host in active_hosts})
    assert len(expected) == 25
    expected['strategy'] = 1
    for name in ('outer', 'inner'):
        counts = Counter(label for tick_id, label in trace if tick_id == name and label != 'observer')
        assert counts == expected, (name, counts, expected)
        assert sum(tick_id == name and label == 'observer' for tick_id, label in trace) == (1 if name == 'inner' else 0)
    return trace


def test_full_receiver_priorities(tmp_path, monkeypatch):
    original = run(tmp_path, monkeypatch, False)
    grouped = run(tmp_path, monkeypatch, True)
    artificial = run(tmp_path, monkeypatch, False, artificial=True)
    print('ORIGINAL', original)
    print('GROUPED', grouped)
    print('ARTIFICIAL', artificial)
    assert original == grouped
    # Deliberately reinstalling after startup is a negative control, not the grouped composition.
    assert len(original) == len(artificial)
    first_difference = next(i for i, pair in enumerate(zip(original, artificial)) if pair[0] != pair[1])
    assert (first_difference, original[first_difference], artificial[first_difference]) == (0, ('outer', 'vwap'), ('outer', 'strategy'))
