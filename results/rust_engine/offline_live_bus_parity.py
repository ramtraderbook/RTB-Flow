"""Research-only real actor lifecycle over stock Nautilus bus; no strategy startup."""
import hashlib
import socket
from contextlib import contextmanager
from collections.abc import MutableMapping
from fnmatch import fnmatchcase

import nautilus_trader
from nautilus_trader.cache.cache import Cache
from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.data.engine import DataEngine
from nautilus_trader.model.data import Bar, TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER, SUPPORTED_NATIVE_SLOTS
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import _canonical_actor_name
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.registry.adapter import RegistryAdapter
from results.rust_engine.registry_write_observer import _encode
import scripts.run_live_nautilus as live

INSTRUMENT = InstrumentId.from_str('BTCUSDT-PERP.BINANCE')
START = 1785542400000000000
_SOCKET_CLASS = socket.socket


class _Store(MutableMapping):
    def __init__(self):
        self.data = {}
        self.hash = hashlib.sha256()
        self.count = 0

    def __getitem__(self, key): return self.data[key]
    def __iter__(self): return iter(self.data)
    def __len__(self): return len(self.data)
    def __delitem__(self, key): del self.data[key]
    def copy(self): return self.data.copy()
    def __setitem__(self, key, value):
        encoded = _encode((key, value))
        self.data[key] = value
        self.hash.update(encoded)
        self.count += 1


def synthetic_ticks():
    return tuple(TradeTick(INSTRUMENT, Price.from_str(str(68000 + i * 10)),
                           Quantity.from_str('0.5'),
                           AggressorSide.BUYER if i % 2 == 0 else AggressorSide.SELLER,
                           TradeId(str(i + 1)), START + i * 1_000_000_000,
                           START + i * 1_000_000_000) for i in range(8))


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


def run_probe(ticks, monkeypatch, tmp_path, *, mixed=False):
    with offline_fence(monkeypatch) as guard:
        return _run_probe(ticks, guard, tmp_path, mixed=mixed)


def _run_probe(ticks, monkeypatch, tmp_path, *, mixed=False):
    assert nautilus_trader.__version__ == '1.231.0', 'requires Nautilus 1.231.0'
    ticks = tuple(ticks)
    if not ticks or any(
        not ((type(t) is TradeTick and t.instrument_id == INSTRUMENT) or
             (mixed and type(t) is Bar and t.bar_type.instrument_id == INSTRUMENT
              and str(t.bar_type).endswith('-EXTERNAL')))
        for t in ticks
    ):
        raise ValueError('expected nonempty BTCUSDT-PERP.BINANCE TradeTick tape or external bars in mixed mode')
    if (any(t.ts_event - t.ts_init not in ((0, 1) if type(t) is Bar else (0,))
            for t in ticks)
            or any(a.ts_event > b.ts_event or a.ts_init > b.ts_init
                   for a, b in zip(ticks, ticks[1:]))):
        raise ValueError('incompatible or nonmonotone timestamp tape')
    start = ticks[0].ts_event
    results = {}
    for enabled in (False, True):
        lane = tmp_path / ('on' if enabled else 'off')
        lane.mkdir()
        strategy_dir = lane / 'strategies'
        strategy_dir.mkdir()
        if enabled:
            monkeypatch.setenv('RTB_NATIVE_ENGINE', ','.join(sorted(SUPPORTED_NATIVE_SLOTS)))
        else:
            monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
        registry = RegistryAdapter()
        store = _Store()
        registry._store = store
        clock = TestClock()
        clock.set_time(start)
        bus = MessageBus(trader_id=TraderId('OFFLINE-001'), clock=clock)
        register_order_guards(bus)
        cache = Cache()
        data_engine = DataEngine(msgbus=bus, cache=cache, clock=clock)
        portfolio = TestComponentStubs.portfolio()
        config = BacktestConfig(strategy_file='', data_dir=str(lane), output_dir=str(lane), imbalance_warmup_enabled=False)
        actors, strategy = live._build_actors_and_strategy(registry=registry, data_dir=lane, instrument_id=INSTRUMENT, now_ms=start // 1_000_000, strategies_dir=str(strategy_dir), sim_config=config)
        _assert_isolated(bus, data_engine, strategy)
        assert strategy._config.live_mode is True
        assert [_canonical_actor_name(a) for a in actors] == list(FULL_ACTOR_ORDER)
        if enabled:
            assert all(type(a) is NativeEngineActor for a in actors)
            assert len({id(a._engine) for a in actors}) == 1
            assert {a._native_slot for a in actors} == SUPPORTED_NATIVE_SLOTS
        else:
            assert not any(isinstance(a, NativeEngineActor) for a in actors)
        started = []
        try:
            for actor in actors:
                actor.register_base(portfolio=portfolio, msgbus=bus, cache=cache, clock=clock)
                actor.start()
                started.append(actor)
            _assert_isolated(bus, data_engine, strategy)
            before = store.count
            checkpoints = []
            delta = []
            event_writes = []
            topics = {}
            subscriber_counts = []
            for tick in ticks:
                if mixed:
                    topic = (f'data.bars.{tick.bar_type}' if type(tick) is Bar else
                             f'data.trades.{INSTRUMENT.venue}.{INSTRUMENT.symbol}')
                    matches = [s for s in bus.subscriptions() if fnmatchcase(topic, s.topic)
                               and getattr(s.handler, '__self__', None) in actors]
                    if not matches:
                        raise ValueError(f'no live actor subscription for {topic}')
                    topics[str(tick.bar_type) if type(tick) is Bar else 'trades'] = topic
                    subscriber_counts.append(len(matches))
                for handler in clock.advance_time(tick.ts_event): handler.handle()
                event_before = store.count
                if mixed:
                    data_engine.process(tick)
                else:
                    bus.publish(topic=f'data.trades.{INSTRUMENT.venue}.{INSTRUMENT.symbol}', msg=tick)
                event_writes.append(store.count - event_before)
                checkpoints.append(store.hash.hexdigest())
                delta.append(_encode(registry.get('delta_current_5m')).hex())
            _assert_isolated(bus, data_engine, strategy)
            results['on' if enabled else 'off'] = {'writes': store.count, 'tick_writes': store.count - before, 'digest': store.hash.hexdigest(), 'checkpoints': checkpoints, 'delta': delta, 'hosts': len(actors) if enabled else 0}
            if mixed:
                results['on' if enabled else 'off'].update(event_writes=event_writes, topics=topics,
                                                           subscriber_counts=subscriber_counts)
        finally:
            for actor in reversed(started): actor.stop()
            _assert_isolated(bus, data_engine, strategy)
    return results
