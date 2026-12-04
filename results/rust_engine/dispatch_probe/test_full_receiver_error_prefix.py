"""Synthetic, test-only observer fault in the full pre-start receiver composition."""
from decimal import Decimal
from fnmatch import fnmatchcase
import pickle
import struct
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
from backend_nautilus.tests.rust_engine_oracle.recorder import canonical

TOPIC = 'data.trades.BINANCE.BTCUSDT-PERP'


def encode(value):
    if type(value) is float:
        return ('float', struct.pack('>d', value).hex())
    if type(value) in (tuple, list):
        return (type(value).__name__, tuple(encode(v) for v in value))
    if type(value) is dict:
        return ('dict', tuple((encode(k), encode(v)) for k, v in value.items()))
    return canonical(value)


class ObserverFault(RuntimeError):
    pass


def run(root, monkeypatch, grouped, target=None, swallow=False):
    monkeypatch.setenv('RTB_NATIVE_ENGINE', ','.join(sorted(SUPPORTED_NATIVE_SLOTS)))
    instrument = make_instrument()
    registry = RegistryAdapter()
    events, handlers = [], []
    active = None
    phase = 'startup'
    target_writes = 0
    armed = target is not None
    original_set = registry.set
    def write(key, value):
        nonlocal target_writes, armed
        original_set(key, value)
        if phase != 'startup':
            events.append((phase, 'write', active, encode(key), encode(value)))
            if phase == 'fault' and target and (active, key) == target[:2]:
                target_writes += 1
                if armed and target_writes == target[2]:
                    armed = False
                    events.append((phase, 'raise', active))
                    raise ObserverFault('registry observer fault')
    registry.set = write
    actors, strategy = build_raw_actors_and_strategy(registry, root, instrument.id, 1785542400000, str(root), BacktestConfig(strategy_file=''), actor_plan=full_actor_plan(), cache_build=True)
    hosts = [a for a in actors if isinstance(a, NativeEngineActor)]
    assert len(hosts) == 27
    host_ids = {id(h) for h in hosts}
    engine = BacktestEngine(BacktestEngineConfig(trader_id=TraderId('ERROR-PROBE-001'), logging=LoggingConfig(log_level='ERROR')))
    engine.add_venue(venue=Venue('BINANCE'), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN, base_currency=USDT, starting_balances=[Money(500.0, USDT)], default_leverage=Decimal('5'))
    engine.add_instrument(instrument)
    start = 1785542400000000000
    def tick(name, offset, size=0.1):
        return TradeTick(instrument.id, instrument.make_price(68000), instrument.make_qty(size), AggressorSide.BUYER, TradeId(name), start + offset, start + offset)
    original_start = NativeEngineActor.on_start
    original_trade = NativeEngineActor.on_trade_tick
    def receive(value):
        for handler in handlers:
            if swallow:
                try:
                    handler(value)
                except ObserverFault:
                    events.append((phase, 'swallowed'))
            else:
                handler(value)
    def start_host(self):
        original_start(self)
        if grouped:
            matches = [s for s in self.msgbus.subscriptions() if fnmatchcase(TOPIC, s.topic) and getattr(s.handler, '__self__', None) is self and getattr(s.handler, '__name__', '') == 'handle_trade_tick']
            assert len(matches) <= 1
            if matches:
                sub = matches[0]
                assert sub.priority == 0
                self.msgbus.unsubscribe(sub.topic, sub.handler)
                handlers.append(sub.handler)
                if len(handlers) == 1:
                    self.msgbus.subscribe(TOPIC, receive, priority=0)
    def trade(self, value):
        nonlocal active
        previous = active
        active = self._native_slot
        if phase != 'startup':
            events.append((phase, 'host', active))
        try:
            return original_trade(self, value)
        finally:
            active = previous
    strategy_code = type(strategy).on_trade_tick.__code__
    def profile(frame, event, arg):
        if event == 'call' and frame.f_code is strategy_code and phase != 'startup':
            events.append((phase, 'strategy'))
    old = sys.getprofile()
    def snapshot():
        return (encode(dict(registry._store)), encode(pickle.loads(hosts[0]._engine.__getstate__())))
    with monkeypatch.context() as patch:
        patch.setattr(NativeEngineActor, 'on_start', start_host)
        patch.setattr(NativeEngineActor, 'on_trade_tick', trade)
        for actor in actors: engine.add_actor(actor)
        engine.add_actor(BarSnapshotActor(registry, instrument.id))
        engine.add_strategy(strategy)
        engine.add_data([tick('warmup', 0, 49.9)])
        try:
            engine.run(streaming=True)
            bus = hosts[0].msgbus
            subs = [s for s in bus.subscriptions() if fnmatchcase(TOPIC, s.topic)]
            host_subs = [s for s in subs if id(getattr(s.handler, '__self__', None)) in host_ids and getattr(s.handler, '__name__', '') == 'handle_trade_tick']
            active_hosts = [h.__self__ for h in handlers] if grouped else [s.handler.__self__ for s in host_subs]
            assert len(active_hosts) == 25 and all(s.priority == 0 for s in subs)
            phase = 'fault'
            sys.setprofile(profile)
            try:
                bus.publish(TOPIC, tick('fault', 1_000_000_000))
                outcome = ('returned',)
            except Exception as exc:
                outcome = (type(exc).__module__, type(exc).__qualname__, str(exc))
            sys.setprofile(old)
            after_fault = snapshot()
            phase = 'next'
            sys.setprofile(profile)
            try:
                bus.publish(TOPIC, tick('next', 2_000_000_000))
                next_outcome = ('returned',)
            except Exception as exc:
                next_outcome = (type(exc).__module__, type(exc).__qualname__, str(exc))
            sys.setprofile(old)
            after_next = snapshot()
        finally:
            sys.setprofile(old)
            engine.end()
    if target:
        assert target_writes >= target[2] and not armed, (target, target_writes, [e[:4] for e in events if e[0] == 'fault'])
    return events, outcome, after_fault, next_outcome, after_next


def test_full_receiver_error_prefix(tmp_path, monkeypatch):
    calibration = run(tmp_path, monkeypatch, False)
    writes = [(e[2], e[3]) for e in calibration[0] if e[:2] == ('fault', 'write')]
    expected = ['vpin_value', 'vpin_bucket_count', 'vpin_current_bucket_fill',
                'vpin_imbalance', 'vpin_percentile', 'vpin_toxicity_active',
                'vpin_toxicity_level']
    extras = [key for host, key in writes if host == 'extras']
    assert extras == [encode(key) for key in expected], writes
    target = ('extras', 'vpin_bucket_count', 1)
    original = run(tmp_path, monkeypatch, False, target)
    grouped = run(tmp_path, monkeypatch, True, target)
    swallowed = run(tmp_path, monkeypatch, True, target, swallow=True)
    assert original[1][1:] == ('ObserverFault', 'registry observer fault')
    assert swallowed[1] == ('returned',)
    assert original[2] != swallowed[2]
    assert any(e[:2] == ('fault', 'swallowed') for e in swallowed[0])
    assert original == grouped
