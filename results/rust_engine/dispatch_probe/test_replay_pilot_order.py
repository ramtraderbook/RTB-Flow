"""Registered synthetic pilot dispatch; no fanout or operational input."""
from collections import Counter
from copy import deepcopy
import hashlib
import importlib.util
from importlib.machinery import ExtensionFileLoader
import os
import pickle
from types import SimpleNamespace
from decimal import Decimal
from fnmatch import fnmatchcase
from pathlib import Path
import sys
import struct

import pytest
from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import Bar, BarType, TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money
from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS, plan_for_strategies
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy, _canonical_actor_name
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor, CVDSnapshot
from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor, DeltaSnapshot
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.tests._venue_helpers import add_fidelity_venue
from backend_nautilus.tests.rust_engine_oracle.recorder import canonical

ROOT = Path(__file__).resolve().parents[3]
STRATEGY = '05142026_test_generator_manual_vah_position_only'
STAGE = ROOT / 'backend/signals/strategies'
TOPIC = 'data.trades.BINANCE.BTCUSDT-PERP'
START = 1785542400000000000


def fusion_eligible(bus, adjacent):
    """No closed subscription lifecycle is enforced by this harness.

    An ordinary MessageBus permits mutations and nested publishes after startup;
    adjacency and caller-supplied assertions cannot establish exclusive authority.
    Live additionally needs lifecycle and cross-thread ownership enforcement.
    """
    return False


def run_lane(monkeypatch, native):
    monkeypatch.setenv('RTB_NATIVE_ENGINE', ','.join(sorted(SUPPORTED_NATIVE_SLOTS)) if native else '')
    loaded = load_strategies(str(STAGE), strategy_name=STRATEGY, strict=True)
    assert list(loaded) == [STRATEGY]
    plan = plan_for_strategies(loaded.values(), mode='precise')
    assert not plan.unsupported and len(plan.actors) == 8
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    config = BacktestConfig(strategy_file=str(STAGE / (STRATEGY + '.yaml')), strategy_name=STRATEGY,
                            date_from='2026-08-01', date_to='2026-08-01', mode='precise',
                            initial_capital=500, leverage=5, execution_mode='nautilus_trade_fill')
    # Deliberately nonexistent synthetic data root: no historical seed inputs.
    data_root = ROOT / 'results/rust_engine/dispatch_probe/nonexistent_synthetic_input'
    assert not data_root.exists()
    actors, strategy = build_raw_actors_and_strategy(RegistryAdapter(), data_root, instrument.id, START // 1000000,
                                                     str(STAGE), config, actor_plan=plan)
    names = [_canonical_actor_name(a) for a in actors]
    assert names == plan.actors
    labels = {id(a): name for a, name in zip(actors, names)}
    labels[id(strategy)] = 'strategy'
    slots = {name: a._native_slot for a, name in zip(actors, names) if isinstance(a, NativeEngineActor)}
    assert len(slots) == (8 if native else 0)
    engine = BacktestEngine(config=BacktestEngineConfig(trader_id=TraderId('PILOT-PROBE-001'), logging=LoggingConfig(bypass_logging=True)))
    add_fidelity_venue(engine, venue=Venue('BINANCE'), oms_type=OmsType.NETTING,
                       account_type=AccountType.MARGIN, base_currency=USDT,
                       starting_balances=[Money(500, USDT)], default_leverage=Decimal('5'))
    engine.add_instrument(instrument)
    for actor in actors:
        engine.add_actor(actor)
    engine.add_strategy(strategy)
    def tick(name, offset):
        return TradeTick(instrument.id, instrument.make_price(68000), instrument.make_qty(0.1),
                         AggressorSide.BUYER, TradeId(name), START + offset, START + offset)
    trace = []
    old = sys.getprofile()
    def profile(frame, event, arg):
        if event != 'call' or frame.f_code.co_name != 'on_trade_tick':
            return
        owner = frame.f_locals.get('self')
        label = labels.get(id(owner))
        value = frame.f_locals.get('tick')
        if label and value is not None and str(value.trade_id) in ('one', 'two'):
            trace.append((str(value.trade_id), label))
    try:
        engine.add_data([tick('warmup', 0)])
        engine.run(streaming=True)
        assert list(strategy._strategies) == [STRATEGY]
        bus = actors[0].msgbus
        subs = [s for s in bus.subscriptions() if fnmatchcase(TOPIC, s.topic)]
        described = [(s.topic, s.priority, labels.get(id(getattr(s.handler, '__self__', None)),
                      type(getattr(s.handler, '__self__', None)).__name__), getattr(s.handler, '__name__', repr(s.handler))) for s in subs]
        print('LANE', 'native' if native else 'python', 'PLAN', names, 'SLOTS', slots, 'SUBSCRIPTIONS', described)
        sys.setprofile(profile)
        bus.publish(TOPIC, tick('one', 1000000000))
        bus.publish(TOPIC, tick('two', 2000000000))
    finally:
        sys.setprofile(old)
        engine.end()
        engine.dispose()
    orders = [[label for tick_id, label in trace if tick_id == t] for t in ('one', 'two')]
    print('ORDERS', orders, 'COUNTS', [dict(Counter(order)) for order in orders])
    return names, slots, described, orders


@pytest.mark.skipif(os.environ.get('SHARED_DISPATCH_TEST') != '1', reason='isolated scratch engine opt-in')
def test_replay_shared_pair_checkpoint(monkeypatch, with_bar=False, process_lane=None,
                                       ordered=False, interposed=False, dynamic=False):
    from backend_nautilus.indicators.native_engine_actor import _calendar_day_ms

    path = Path(os.environ['SHARED_DISPATCH_PYD']).resolve(strict=True)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == os.environ['SHARED_DISPATCH_SHA256'].lower()
    loader = ExtensionFileLoader('rtb_indicator_engine', str(path))
    spec = importlib.util.spec_from_file_location(loader.name, path, loader=loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    cls = module.IndicatorEngine
    method = ('experimental_ordered_trade_dispatch' if ordered
              else 'experimental_cvd_delta_dispatch')
    assert hasattr(cls, method)

    def lane(paired):
        monkeypatch.setenv('RTB_NATIVE_ENGINE', ','.join(sorted(SUPPORTED_NATIVE_SLOTS)))
        loaded = load_strategies(str(STAGE), strategy_name=STRATEGY, strict=True)
        plan = plan_for_strategies(loaded.values(), mode='precise')
        assert not plan.unsupported and len(plan.actors) == 8
        instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
        config = BacktestConfig(strategy_file=str(STAGE / (STRATEGY + '.yaml')), strategy_name=STRATEGY,
                                date_from='2026-08-01', date_to='2026-08-01', mode='precise',
                                initial_capital=500, leverage=5, execution_mode='nautilus_trade_fill')
        data_root = ROOT / 'results/rust_engine/dispatch_probe/nonexistent_synthetic_input'
        assert not data_root.exists()
        with monkeypatch.context() as construction:
            construction.setattr('backend_nautilus.indicators.native_engine_actor.load_native',
                                 lambda *_: SimpleNamespace(IndicatorEngine=cls))
            actors, strategy = build_raw_actors_and_strategy(RegistryAdapter(), data_root, instrument.id,
                START // 1000000, str(STAGE), config, actor_plan=plan)
        assert [_canonical_actor_name(a) for a in actors] == plan.actors
        hosts = {a._native_slot: a for a in actors if isinstance(a, NativeEngineActor)}
        assert len(hosts) == 8 and hosts['cvd']._engine is hosts['delta']._engine
        shared = hosts['cvd']._engine
        engine = BacktestEngine(config=BacktestEngineConfig(trader_id=TraderId('PAIR-PROBE-001'), logging=LoggingConfig(bypass_logging=True)))
        add_fidelity_venue(engine, venue=Venue('BINANCE'), oms_type=OmsType.NETTING,
                           account_type=AccountType.MARGIN, base_currency=USDT,
                           starting_balances=[Money(500, USDT)], default_leverage=Decimal('5'))
        engine.add_instrument(instrument)
        original_start = NativeEngineActor.on_start
        events = []
        trade_order = []
        observer_states = []
        def float_bits(value):
            if isinstance(value, float):
                return struct.pack('>d', value).hex()
            if isinstance(value, dict):
                return [(float_bits(k), float_bits(v)) for k, v in value.items()]
            if isinstance(value, (tuple, list)):
                return [float_bits(v) for v in value]
            return None
        def observe(data):
            if type(data) in (CVDSnapshot, DeltaSnapshot):
                assert vars(data)
                if type(data) is DeltaSnapshot:
                    assert data.indicators
                events.append((type(data), data.timeframe, canonical(data), float_bits(vars(data))))
        def extract(tick, slot):
            if sys.getprofile() is profile:
                trade_order.append((str(tick.trade_id), slot))
            if str(tick.trade_id).startswith('NATIVE-CLOSE-'):
                return None
            return (_calendar_day_ms(tick.ts_event), float(tick.price), float(tick.size),
                    tick.aggressor_side == AggressorSide.SELLER)
        def deliver(slot, effects):
            assert slot == 'delta'
            for key, value in effects:
                hosts['delta']._registry.set(key, value)
        def receive(tick):
            if ordered:
                shared.experimental_ordered_trade_dispatch(
                    ['cvd', 'delta'], tick.ts_event, tick.ts_init, float(tick.price),
                    float(tick.size), tick.aggressor_side == AggressorSide.SELLER,
                    tick, extract, deliver, lambda _: None)
            else:
                shared.experimental_cvd_delta_dispatch(tick, extract, deliver)
        def between(tick):
            trade_order.append((str(tick.trade_id), 'observer'))
            observer_states.append(pickle.loads(shared.__getstate__()))
        def dynamic_observer(tick):
            trade_order.append((str(tick.trade_id), 'dynamic_observer'))
            registry = hosts['cvd']._registry
            observer_states.append((pickle.loads(shared.__getstate__()),
                                    deepcopy({key: registry.get(key) for key in registry._store})))
        def trigger(tick):
            trade_order.append((str(tick.trade_id), 'trigger'))
            if str(tick.trade_id) == 'one':
                hosts['cvd'].msgbus.subscribe(TOPIC, dynamic_observer, priority=2)
                hosts['cvd'].msgbus.publish(TOPIC, tick_for_nested())
        def start_host(self):
            original_start(self)
            if with_bar and self._native_slot == 'cvd':
                self.msgbus.subscribe('data.CVDSnapshot*', observe)
                self.msgbus.subscribe('data.DeltaSnapshot*', observe)
            if interposed and self._native_slot == 'cvd':
                self.msgbus.subscribe(TOPIC, between, priority=0)
            if paired and self._native_slot == 'delta':
                subs = [s for s in self.msgbus.subscriptions() if fnmatchcase(TOPIC, s.topic)]
                owners = [getattr(s.handler, '__self__', None) for s in subs]
                cvd_indexes = [i for i, owner in enumerate(owners) if owner is hosts['cvd']]
                delta_indexes = [i for i, owner in enumerate(owners) if owner is hosts['delta']]
                assert len(cvd_indexes) == len(delta_indexes) == 1
                c, d = cvd_indexes[0], delta_indexes[0]
                assert c < d
                pair = [subs[c], subs[d]]
                assert all(s.topic == TOPIC and s.priority == 0 and
                           getattr(s.handler, '__name__', '') == 'handle_trade_tick' for s in pair)
                adjacent = d == c + 1
                if not adjacent:
                    assert interposed and d == c + 2 and subs[c + 1].handler == between
                if fusion_eligible(self.msgbus, adjacent):
                    for sub in pair:
                        self.msgbus.unsubscribe(sub.topic, sub.handler)
                    self.msgbus.subscribe(TOPIC, receive, priority=0)
        def tick(name, offset):
            return TradeTick(instrument.id, instrument.make_price(68000), instrument.make_qty(0.1),
                             AggressorSide.BUYER, TradeId(name), START + offset, START + offset)
        def tick_for_nested():
            return tick('nested', 1500000000)
        counts = Counter()
        old = sys.getprofile()
        def profile(frame, event, arg):
            if event == 'c_call' and getattr(arg, '__self__', None) is shared:
                counts[getattr(arg, '__name__', '?')] += 1
            if event == 'call' and frame.f_code.co_name == 'on_trade_tick':
                owner = frame.f_locals.get('self')
                tick = frame.f_locals.get('tick')
                for slot in ('cvd', 'delta'):
                    if owner is hosts[slot] and tick is not None:
                        trade_order.append((str(tick.trade_id), slot))
        with monkeypatch.context() as patch:
            patch.setattr(NativeEngineActor, 'on_start', start_host)
            for actor in actors:
                engine.add_actor(actor)
            engine.add_strategy(strategy)
            engine.add_data([tick('warmup', 0)])
            if with_bar:
                engine.add_data([tick('one', 1000000000), tick('two', 2000000000)])
                bt = BarType.from_str('BTCUSDT-PERP.BINANCE-5-MINUTE-LAST-EXTERNAL')
                at = START + 300_000_000_000
                p, q = instrument.make_price(68000), instrument.make_qty(1.0)
                engine.add_data([Bar(bt, p, p, p, p, q, at, at)])
            try:
                if with_bar:
                    sys.setprofile(profile)
                engine.run(streaming=True)
                if not with_bar:
                    bus = hosts['cvd'].msgbus
                    if dynamic:
                        bus.subscribe(TOPIC, trigger, priority=1)
                    sys.setprofile(profile)
                    bus.publish(TOPIC, tick('one', 1000000000))
                    bus.publish(TOPIC, tick('two', 2000000000))
                sys.setprofile(old)
            finally:
                sys.setprofile(old)
                engine.end()
            try:
                state = pickle.loads(shared.__getstate__())
                public_registry = hosts['cvd']._registry
                registry = deepcopy({key: public_registry.get(key) for key in public_registry._store})
                selection = list(strategy._strategies)
            finally:
                engine.dispose()
        return counts, state, events, registry, selection, trade_order, observer_states

    if process_lane is not None:
        return lane(process_lane)
    baseline = lane(False)
    assert baseline[0][method] == 0  # Ordinary subscriptions are the RED control.
    candidate = lane(True)
    assert candidate[0][method] == 0, candidate[0]
    assert candidate[1] == baseline[1]
    assert candidate[3:] == baseline[3:]
    ids = ['warmup', 'one', 'two'] if with_bar else ['one', 'two']
    if not dynamic:
        assert baseline[5] == [(name, slot) for name in ids for slot in
                               (('cvd', 'observer', 'delta') if interposed else ('cvd', 'delta'))]
    else:
        assert baseline[5] == [('one', 'trigger'), ('nested', 'dynamic_observer'),
                               ('nested', 'trigger'), ('nested', 'cvd'), ('nested', 'delta'),
                               ('one', 'cvd'), ('one', 'delta'), ('two', 'dynamic_observer'),
                               ('two', 'trigger'), ('two', 'cvd'), ('two', 'delta')]
    if with_bar:
        print('ORDERED_DELIVERIES', baseline[2])
        assert [event[0] for event in baseline[2]] == [CVDSnapshot, DeltaSnapshot]
        assert baseline[2] == candidate[2]
        assert [event[1] for event in baseline[2]] == ['5m', '5m']
        changed = deepcopy(candidate[2])
        fields = changed[0][2][2][1]
        timeframe = next(pair for pair in fields if pair[0] == canonical('timeframe'))
        timeframe[1] = canonical('15m')
        with pytest.raises(AssertionError):
            assert changed == baseline[2]


@pytest.mark.skipif(os.environ.get('SHARED_DISPATCH_TEST') != '1', reason='isolated scratch engine opt-in')
def test_replay_shared_pair_bar_deliveries(monkeypatch):
    test_replay_shared_pair_checkpoint(monkeypatch, with_bar=True)


@pytest.mark.skipif(os.environ.get('SHARED_DISPATCH_TEST') != '1', reason='isolated scratch engine opt-in')
def test_replay_ordered_pair_bar_deliveries(monkeypatch):
    test_replay_shared_pair_checkpoint(monkeypatch, with_bar=True, ordered=True)


@pytest.mark.skipif(os.environ.get('SHARED_DISPATCH_TEST') != '1', reason='isolated scratch engine opt-in')
def test_replay_ordered_pair_interposed_falls_back(monkeypatch):
    test_replay_shared_pair_checkpoint(monkeypatch, with_bar=True, ordered=True, interposed=True)


@pytest.mark.skipif(os.environ.get('SHARED_DISPATCH_TEST') != '1', reason='isolated scratch engine opt-in')
def test_replay_dynamic_subscription_falls_back(monkeypatch):
    test_replay_shared_pair_checkpoint(monkeypatch, ordered=True, dynamic=True)


def test_replay_pilot_bar_deliveries(monkeypatch):
    monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    loaded = load_strategies(str(STAGE), strategy_name=STRATEGY, strict=True)
    plan = plan_for_strategies(loaded.values(), mode='precise')
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    config = BacktestConfig(strategy_file=str(STAGE / (STRATEGY + '.yaml')), strategy_name=STRATEGY,
                            date_from='2026-08-01', date_to='2026-08-01', mode='precise',
                            initial_capital=500, leverage=5, execution_mode='nautilus_trade_fill')
    data_root = ROOT / 'results/rust_engine/dispatch_probe/nonexistent_synthetic_input'
    assert not data_root.exists()
    actors, strategy = build_raw_actors_and_strategy(RegistryAdapter(), data_root, instrument.id,
        START // 1000000, str(STAGE), config, actor_plan=plan)
    hosts = [a for a in actors if isinstance(a, (CVDActor, DeltaActor))]
    assert len(hosts) == 2
    events, callbacks, subscriptions = [], Counter(), []
    original_start = CVDActor.on_start
    def observe(data):
        if isinstance(data, (CVDSnapshot, DeltaSnapshot)):
            events.append((type(data).__name__, data.timeframe))
    def start(self):
        original_start(self)
        self.msgbus.subscribe('data.*', observe)
    old = sys.getprofile()
    def profile(frame, event, arg):
        if event == 'call' and frame.f_code.co_name == 'on_bar':
            owner = frame.f_locals.get('self')
            if any(owner is host for host in hosts):
                callbacks[type(owner).__name__] += 1
    engine = BacktestEngine(config=BacktestEngineConfig(trader_id=TraderId('BAR-PROBE-001'), logging=LoggingConfig(bypass_logging=True)))
    add_fidelity_venue(engine, venue=Venue('BINANCE'), oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN, base_currency=USDT,
        starting_balances=[Money(500, USDT)], default_leverage=Decimal('5'))
    engine.add_instrument(instrument)
    monkeypatch.setattr(CVDActor, 'on_start', start)
    for actor in actors:
        engine.add_actor(actor)
    engine.add_strategy(strategy)
    tick = TradeTick(instrument.id, instrument.make_price(68000), instrument.make_qty(0.1),
        AggressorSide.BUYER, TradeId('one'), START, START)
    bt = BarType.from_str('BTCUSDT-PERP.BINANCE-5-MINUTE-LAST-EXTERNAL')
    at = START + 300_000_000_000
    p, q = instrument.make_price(68000), instrument.make_qty(1.0)
    bar = Bar(bt, p, p, p, p, q, at, at)
    try:
        engine.add_data([tick])
        engine.add_data([bar])
        sys.setprofile(profile)
        engine.run(streaming=True)
        subscriptions = [(s.topic, getattr(s.handler, '__name__', '')) for s in hosts[0].msgbus.subscriptions()
                         if 'bars' in s.topic or fnmatchcase('data.CVDSnapshot.tf=5m', s.topic)
                         or fnmatchcase('data.DeltaSnapshot.tf=5m', s.topic)]
    finally:
        sys.setprofile(old)
        engine.end()
        engine.dispose()
    print('BAR_DELIVERIES', events, 'CALLBACKS', dict(callbacks), 'SUBSCRIPTIONS', subscriptions)
    assert Counter(events) == Counter({('CVDSnapshot', '5m'): 1, ('DeltaSnapshot', '5m'): 1}), (events, callbacks, subscriptions)


def assert_trace(orders, expected):
    assert orders == [expected, expected]
    assert Counter(expected) == Counter(set(expected))


def test_replay_pilot_order(monkeypatch):
    off = run_lane(monkeypatch, False)
    on = run_lane(monkeypatch, True)
    assert off[0] == on[0]
    assert off[3] == on[3]
    expected = ['VWAPActor', 'OHLCVActor', 'BarStatsActor', 'GeneralAccumulatorsActor',
                'VolumeProfileActor', 'CVDActor', 'DeltaActor', 'OISignalsActor', 'strategy']
    assert off[0] == expected[:-1]
    expected_subs = [(TOPIC, 0, label, 'handle_trade_tick') for label in expected]
    assert off[2] == on[2] == expected_subs
    assert on[1] == dict(zip(expected[:-1], ['vwap', 'ohlcv', 'bar_stats', 'general_accumulators',
                                            'volume_profile', 'cvd', 'delta', 'oi_signals']))
    assert_trace(off[3], expected)
    assert_trace(on[3], expected)
    swapped = expected.copy()
    swapped[0], swapped[1] = swapped[1], swapped[0]
    with pytest.raises(AssertionError):
        assert_trace([swapped, expected], expected)
    with pytest.raises(AssertionError):
        assert_trace([expected[:-1], expected], expected)
