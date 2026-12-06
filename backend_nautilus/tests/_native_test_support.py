"""Test-only helpers for native engine parity probes."""
import socket
import struct
from contextlib import contextmanager
import scripts.run_live_nautilus as live

from decimal import Decimal
from fnmatch import fnmatchcase
import sys
import pickle

from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.registry.adapter import RegistryAdapter

_SOCKET_CLASS = socket.socket
TOPIC = 'data.trades.BINANCE.BTCUSDT-PERP'


def run_pair(tmp_path, monkeypatch, paired, scenario, checkpoint=False):
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'extras,velocity')
    instrument = make_instrument()
    registry = RegistryAdapter()
    actors, _ = build_raw_actors_and_strategy(
        registry, tmp_path, instrument.id, 1785542400000, str(tmp_path),
        BacktestConfig(strategy_file=''))
    hosts = [a for a in actors if isinstance(a, NativeEngineActor)
             and a._native_slot in ('extras', 'velocity')]
    assert [a._native_slot for a in hosts] == ['extras', 'velocity']
    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId('PAIR-TEST-001'), logging=LoggingConfig(log_level='ERROR')))
    engine.add_venue(venue=Venue('BINANCE'), oms_type=OmsType.NETTING,
                     account_type=AccountType.MARGIN, base_currency=USDT,
                     starting_balances=[Money(500.0, USDT)], default_leverage=Decimal('5'))
    engine.add_instrument(instrument)
    deliveries, writes, observed, entries = [], [], [], []
    original_trade = NativeEngineActor.on_trade_tick
    if paired == 'closed':
        # Closed test constructor owns the complete subscriber set before start.
        original_start = NativeEngineActor.on_start
        def start(self):
            if self is not hosts[1]:
                original_start(self)
            # Velocity's entire on_start is its trade subscription.
        def forward(self, value):
            if self is hosts[0]:
                deliveries.append(('pair', str(value.trade_id)))
                original_trade(self, value)
                hosts[1].handle_trade_tick(value)
            else:
                original_trade(self, value)
        monkeypatch.setattr(NativeEngineActor, 'on_start', start)
        monkeypatch.setattr(NativeEngineActor, 'on_trade_tick', forward)
    for host in hosts:
        engine.add_actor(host)

    assert all(host._registry is registry for host in hosts)

    def tick(name, ns, size=0.1):
        value = TradeTick(instrument_id=instrument.id, price=instrument.make_price(68000),
                          size=instrument.make_qty(size), aggressor_side=AggressorSide.BUYER,
                          trade_id=TradeId(name), ts_event=ns, ts_init=ns)
        assert str(value.trade_id) == name
        return value

    start = 1785542400000000000
    engine.add_data([tick('warmup', start, 49.9)])
    engine.run(streaming=True)
    assert len(hosts[0]._bar_types) == 5
    if checkpoint:
        assert hosts[0]._engine is hosts[1]._engine
        before = hosts[0]._engine.__getstate__()
        restored = pickle.loads(pickle.dumps(hosts[0]._engine))
        assert restored.__getstate__() == before
        assert {'extras', 'velocity'} <= set(restored.checkpoint_slot_names())
        hosts[0]._engine = hosts[1]._engine = restored
    bus = hosts[0].msgbus
    bars = [s for s in bus.subscriptions()
            if getattr(s.handler, '__self__', None) is hosts[0]
            and getattr(s.handler, '__name__', '') == 'handle_bar']
    assert len(bars) == 5
    assert TOPIC == f'data.trades.{instrument.id.venue}.{instrument.id.symbol}'
    subs = [s for s in bus.subscriptions() if fnmatchcase(TOPIC, s.topic)]
    expected_subs = [('extras', 'handle_trade_tick')]
    if paired != 'closed':
        expected_subs.append(('velocity', 'handle_trade_tick'))
    assert [(s.handler.__self__._native_slot, s.handler.__name__) for s in subs] == expected_subs
    deliveries.clear()
    active = []
    nested = [False]
    original_set = registry.set
    code = original_trade.__code__
    old_profile = sys.getprofile()

    def profile(frame, event, arg):
        if frame.f_code is code:
            if event == 'call':
                active.append((frame.f_locals['self']._native_slot, str(frame.f_locals['tick'].trade_id)))
                entries.append(active[-1])
                if not paired:
                    deliveries.append(active[-1])
            elif event == 'return':
                active.pop()

    def write(key, value):
        writes.append((active[-1] if active else None, key, value))
        original_set(key, value)
        if active and active[-1] == ('extras', 'outer') and not nested[0]:
            nested[0] = True
            if scenario == 'error':
                raise ValueError('registry failure')
            if scenario == 'nested':
                bus.publish(TOPIC, tick('inner', start + 2_000_000_000))

    registry.set = write
    if paired is True:
        for sub in subs:
            bus.unsubscribe(topic=sub.topic, handler=sub.handler)
        def receive(value):
            deliveries.append(('pair', str(value.trade_id)))
            for host in hosts:
                host.handle_trade_tick(value)
        bus.subscribe(topic=TOPIC, handler=receive, priority=0)

    def observer(value):
        observed.append((str(value.trade_id), dict(registry._store)))
    bus.subscribe(topic=TOPIC, handler=observer, priority=0)
    error = None
    try:
        sys.setprofile(profile)
        try:
            bus.publish(TOPIC, tick('outer', start + 1_000_000_000))
        except ValueError as exc:
            error = (type(exc).__name__, str(exc))
    finally:
        sys.setprofile(old_profile)
        engine.end()
    return deliveries, writes, observed, error, nested[0], entries


def _frame(tag, payload):
    return tag + len(payload).to_bytes(8, 'big') + payload


def _encode(value, active=None):
    kind = type(value)
    if value is None:
        return _frame(b'n', b'')
    if kind is bool:
        return _frame(b'b', b'1' if value else b'0')
    if kind is int:
        return _frame(b'i', str(value).encode('ascii'))
    if kind is float:
        return _frame(b'f', struct.pack('>d', value))
    if kind is str:
        return _frame(b's', value.encode('utf-8', 'surrogatepass'))
    if kind not in (dict, list, tuple):
        raise TypeError(f'unsupported trace type: {kind.__name__}')
    if active is None:
        active = set()
    if id(value) in active:
        raise TypeError('cyclic trace value')
    active.add(id(value))
    try:
        if kind is dict:
            payload = b''.join(_encode(k, active) + _encode(v, active) for k, v in value.items())
            tag = b'd'
        else:
            payload = b''.join(_encode(item, active) for item in value)
            tag = b'l' if kind is list else b't'
        return _frame(tag, payload)
    finally:
        active.remove(id(value))


class OfflineOrderDenied(Exception):
    """An order path was attempted inside the process-local offline probe."""


def _deny_order(*args, **kwargs):
    raise OfflineOrderDenied('offline probe denies order execution')


def register_order_guards(bus):
    bus.register('ExecEngine.execute', _deny_order)
    bus.register('RiskEngine.execute', _deny_order)


_ALLOWED_ENDPOINTS = frozenset({
    'DataEngine.execute', 'DataEngine.process', 'DataEngine.request',
    'DataEngine.response', 'DataEngine.process_historical',
    'ExecEngine.execute', 'RiskEngine.execute',
})


def _assert_isolated(bus, data_engine, strategy):
    assert set(bus.endpoints()) == _ALLOWED_ENDPOINTS
    assert data_engine.registered_clients == []
    assert strategy.trader_id is None
    assert strategy.cache is None
    assert strategy.msgbus is None
    assert strategy.portfolio is None
    assert strategy.is_running is False


def forbidden(*args, **kwargs):
    raise AssertionError('offline probe forbids network, dotenv, node and order paths')


@contextmanager
def offline_fence(monkeypatch):
    import nautilus_trader.live.node as node
    import nautilus_trader.live.node_builder as builder
    import nautilus_trader.adapters.binance.factories as factories
    import backend_nautilus.live.sandbox_factory as sandbox
    with monkeypatch.context() as guard:
        guard.setattr(_SOCKET_CLASS, 'connect', forbidden)
        guard.setattr(_SOCKET_CLASS, 'connect_ex', forbidden)
        guard.setattr(socket, 'socket', forbidden)
        guard.setattr(socket, 'create_connection', forbidden)
        guard.setattr(live, '_load_dotenv', forbidden)
        guard.setattr(node, 'TradingNode', forbidden)
        guard.setattr(node, 'TradingNodeBuilder', forbidden)
        guard.setattr(builder, 'TradingNodeBuilder', forbidden)
        guard.setattr(factories, 'BinanceLiveDataClientFactory', forbidden)
        guard.setattr(factories, 'BinanceLiveExecClientFactory', forbidden)
        guard.setattr(sandbox, 'SandboxLiveExecClientFactory', forbidden)
        yield guard
