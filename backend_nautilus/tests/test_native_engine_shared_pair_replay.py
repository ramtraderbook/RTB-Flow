"""Synthetic registered Replay of the shared paired API; not live or profitability proof."""
from decimal import Decimal
from pathlib import Path
import sys

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.enums import AccountType, OmsType
from nautilus_trader.model.events import OrderFilled
from nautilus_trader.model.identifiers import TraderId, Venue
from nautilus_trader.model.objects import Money

from backend_nautilus.backtest.actor_planner import ActorPlan
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests._venue_helpers import add_fidelity_venue
from backend_nautilus.tests.test_depth_strategy_replay_e2e import BASE_MS, _bar, _feed, _tick
from backend_nautilus.tests.rust_engine_oracle.recorder import canonical


def run(root, monkeypatch, paired):
    root.mkdir()
    fixture = Path(__file__).parent / 'fixtures/strategies/parity_test.yaml'
    (root / fixture.name).write_bytes(fixture.read_bytes())
    monkeypatch.setenv('RTB_NATIVE_ENGINE', 'extras,velocity')
    instrument, registry = make_instrument(), RegistryAdapter()
    events, decisions, equity = [], [], []
    class Store(dict):
        def __setitem__(self, key, value):
            events.append(('write', canonical(key), canonical(value)))
            super().__setitem__(key, value)
    registry._store = Store()
    actors, strategy = build_raw_actors_and_strategy(
        registry, root, instrument.id, BASE_MS, str(root),
        BacktestConfig(strategy_file='', initial_capital=1000, leverage=5,
                       execution_mode='nautilus_trade_fill'),
        actor_plan=ActorPlan(actors=['OHLCVActor', 'AggTradeOrderFlowExtrasActor', 'TradeVelocityActor']))
    hosts = {a._native_slot: a for a in actors if isinstance(a, NativeEngineActor)}
    extras, velocity = hosts['extras'], hosts['velocity']
    assert extras._engine is velocity._engine
    counts = {'begin': 0, 'finish': 0, 'effect': 0}
    native = extras._engine
    class Counted:
        def __getattr__(self, name):
            method = getattr(native, name)
            if name == 'extras_velocity_begin':
                def begin(*args):
                    counts['begin'] += 1
                    result = method(*args)
                    counts['effect'] += bool(result[0])
                    return result
                return begin
            if name == 'extras_velocity_finish':
                def finish(*args):
                    counts['finish'] += 1
                    return method(*args)
                return finish
            return method
    if paired:
        extras._engine = velocity._engine = Counted()
    original_start, original_trade = NativeEngineActor.on_start, NativeEngineActor.on_trade_tick
    original_publish = NativeEngineActor.publish_data
    def start(self):
        if paired and self is velocity:
            return
        return original_start(self)
    def trade(self, tick):
        if paired and self is extras:
            return self.on_paired_trade_tick(velocity, tick)
        return original_trade(self, tick)
    def publish(self, dtype, data, *args, **kwargs):
        events.append(('data', getattr(data, 'source', None), canonical([dtype.type.__module__ + '.' + dtype.type.__qualname__, dtype.metadata]), canonical(data)))
        return original_publish(self, dtype, data, *args, **kwargs)
    monkeypatch.setattr(NativeEngineActor, 'on_start', start)
    monkeypatch.setattr(NativeEngineActor, 'on_trade_tick', trade)
    monkeypatch.setattr(NativeEngineActor, 'publish_data', publish)
    engine = BacktestEngine(config=BacktestEngineConfig(trader_id=TraderId('SHARED-PAIR-001'), logging=LoggingConfig(bypass_logging=True)))
    add_fidelity_venue(engine, venue=Venue('BINANCE'), oms_type=OmsType.NETTING,
                       account_type=AccountType.MARGIN, base_currency=USDT,
                       starting_balances=[Money(1000, USDT)], default_leverage=Decimal('5'))
    engine.add_instrument(instrument)
    for actor in actors:
        engine.add_actor(actor)
    engine.add_strategy(strategy)
    bar_code, fill_code = type(strategy).on_bar.__code__, type(strategy).on_order_filled.__code__
    previous_profile = sys.getprofile()
    def profile(frame, event, arg):
        if frame.f_code is bar_code and event == 'call':
            decisions.append(('entry', int(frame.f_locals['bar'].ts_event), canonical(dict(registry._store))))
        elif frame.f_code is bar_code and event == 'return':
            decisions.append(('return', int(frame.f_locals['bar'].ts_event), canonical([(s.type.value, s.timestamp, s.price, s.market_mode) for s in strategy.signals])))
        elif frame.f_code is fill_code and event == 'return':
            equity.append((int(frame.f_locals['event'].ts_event), str(engine.cache.accounts()[0].balance_total(USDT))))
    try:
        sys.setprofile(profile)
        _feed(engine, instrument, trades=[_tick(instrument, 299900, qty=49.9), _tick(instrument, 299950, qty=0.1)])
        assert len(strategy._strategies) == 1
        _feed(engine, instrument, bars=[_bar(instrument, 300000)], trades=[_tick(instrument, 301000)])
        _feed(engine, instrument, bars=[_bar(instrument, 600000)], trades=[_tick(instrument, 601000), _tick(instrument, 602000)])
        fills = sorted((e.ts_event, e.order_side.name, str(e.last_px), str(e.last_qty)) for order in engine.cache.orders() for e in order.events if isinstance(e, OrderFilled))
        rows = strategy.native_trades_for_metrics()
        signals = canonical([(s.type.value, s.timestamp, s.price, s.market_mode) for s in strategy.signals])
        balance = (equity, str(engine.cache.accounts()[0].balance_total(USDT)))
        return events, decisions, rows, signals, fills, balance, counts
    finally:
        sys.setprofile(previous_profile)
        engine.end()
        engine.dispose()


def test_shared_pair_registered_replay(tmp_path, monkeypatch):
    with monkeypatch.context() as m:
        baseline = run(tmp_path / 'baseline', m, False)
    with monkeypatch.context() as m:
        paired = run(tmp_path / 'paired', m, True)
    assert any(d[0] == 'return' for d in baseline[1])
    assert baseline[3] and len(baseline[4]) >= 2 and len(baseline[5][0]) >= 2
    assert any(row['status'] == 'CLOSED' for row in baseline[2])
    assert any(event[0] == 'data' and event[1] == 'vpin' for event in baseline[0])
    assert paired[6]['begin'] > 0 and paired[6]['effect'] > 0
    assert paired[6]['finish'] == paired[6]['effect']
    for name, a, b in zip(('registry/data', 'decisions', 'trades', 'signals', 'fills', 'equity'), baseline[:6], paired[:6]):
        assert canonical(a) == canonical(b), f'{name} differs: {a!r} != {b!r}'
    print('SHARED_PAIR', 'writes/data', len(baseline[0]), 'decisions', len(baseline[1]) // 2,
          'signals', len(baseline[3]), 'fills', len(baseline[4]), 'trades', len(baseline[2]), paired[6])
