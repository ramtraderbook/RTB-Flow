"""Synthetic Cribado streaming lifecycle probe, not a financial Replay."""
from decimal import Decimal
from fnmatch import fnmatchcase
import sys

import pytest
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


def run_lifecycle(root, monkeypatch, replace):
    monkeypatch.setenv('RTB_NATIVE_ENGINE', ','.join(sorted(SUPPORTED_NATIVE_SLOTS)))
    instrument = make_instrument()
    registry = RegistryAdapter()
    actors, strategy = build_raw_actors_and_strategy(
        registry, root, instrument.id, 1785542400000, str(root),
        BacktestConfig(strategy_file=''), actor_plan=full_actor_plan(), cache_build=True)
    hosts = [a for a in actors if isinstance(a, NativeEngineActor)]
    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId('LIFECYCLE-001'), logging=LoggingConfig(log_level='ERROR')))
    engine.add_venue(venue=Venue('BINANCE'), oms_type=OmsType.NETTING,
                     account_type=AccountType.MARGIN, base_currency=USDT,
                     starting_balances=[Money(500.0, USDT)], default_leverage=Decimal('5'))
    engine.add_instrument(instrument)
    for actor in actors:
        engine.add_actor(actor)
    engine.add_actor(BarSnapshotActor(registry, instrument.id))
    engine.add_strategy(strategy)
    start = 1785542400000000000
    def tick(name, offset):
        return TradeTick(instrument.id, instrument.make_price(68000), instrument.make_qty(0.1),
                         AggressorSide.BUYER, TradeId(name), start + offset, start + offset)
    trace = []
    def old(value):
        trace.append((str(value.trade_id), 'old'))
    def new(value):
        trace.append((str(value.trade_id), 'new'))
    def subscriptions(bus):
        return [s for s in bus.subscriptions() if fnmatchcase(TOPIC, s.topic)]
    try:
        engine.add_data([tick('first', 0)])
        engine.run(streaming=True)
        bus = hosts[0].msgbus
        # Query only the documented/public object surface; this is not a global API audit.
        public = [name for name in dir(bus) if not name.startswith('_')]
        named_hooks = [name for name in public if any(word in name.lower()
                       for word in ('generation', 'revision', 'freeze', 'invalidat'))]
        bus.subscribe(TOPIC, old)
        before = subscriptions(bus)
        assert any(s.handler is old for s in before)
        engine.clear_data()
        assert all(any(a is host for a in actors) for host in hosts)
        if replace:
            bus.unsubscribe(TOPIC, old)
            bus.subscribe(TOPIC, new)
        after = subscriptions(bus)
        # Identities use object identity, avoiding Cython handler equality semantics.
        def identity(sub):
            handler = sub.handler
            if handler is old: return 'old'
            if handler is new: return 'new'
            owner = getattr(handler, '__self__', None)
            return (getattr(owner, '_native_slot', type(owner).__name__),
                    getattr(handler, '__name__', type(handler).__name__), sub.topic, sub.priority)
        before_ids, after_ids = list(map(identity, before)), list(map(identity, after))
        delivered = []
        host_code = NativeEngineActor.on_trade_tick.__code__
        strategy_code = type(strategy).on_trade_tick.__code__
        def profile(frame, event, arg):
            if event == 'call' and frame.f_code is host_code:
                delivered.append(frame.f_locals['self']._native_slot)
            elif event == 'call' and frame.f_code is strategy_code:
                delivered.append('strategy')
        expected = [getattr(getattr(s.handler, '__self__', None), '_native_slot', 'strategy')
                    for s in after if s.handler is not old and s.handler is not new]
        engine.add_data([tick('next', 1_000_000_000)])
        previous_profile = sys.getprofile()
        try:
            sys.setprofile(profile)
            engine.run(streaming=True)
        finally:
            sys.setprofile(previous_profile)
        assert delivered == expected, (delivered, expected)
        print('ordered actor deliveries:', delivered)
        # A count-only guard would reuse the original topology in both cases.
        count_guard_accepts = len(before) == len(after)
        # No proven freeze/invalidation guarantee: conservative candidate eligibility.
        candidate_eligible = False
        print('public hook-name matches:', named_hooks)
        print('before:', before_ids, 'after:', after_ids, 'trace:', trace)
        return before_ids, after_ids, trace, count_guard_accepts, candidate_eligible, named_hooks
    finally:
        engine.end()


@pytest.mark.parametrize('replace', [False, True], ids=['no-op-control', 'same-count-replacement'])
def test_streaming_subscription_lifecycle(tmp_path, monkeypatch, replace):
    before, after, trace, count_guard, eligible, hooks = run_lifecycle(tmp_path, monkeypatch, replace)
    assert count_guard and not eligible
    assert hooks == []  # bounded name inspection, not proof about undocumented mechanisms
    assert ('old' in before) and ('new' not in before)
    if replace:
        assert before != after and 'old' not in after and 'new' in after
        assert trace == [('next', 'new')]
    else:
        assert before == after
        assert trace == [('next', 'old')]
