"""Test-owned closed composition; not a production dispatch path."""
import pytest
import sys
from decimal import Decimal
from fnmatch import fnmatchcase

import pandas as pd
from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money
from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS, FULL_ACTOR_ORDER, full_actor_plan
from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
from backend_nautilus.tests.rust_engine_oracle.tapes import generate_tape
from backend_nautilus.tests.rust_engine_oracle.recorder import canonical
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

from results.rust_engine.test_paired_receiver_experiment import run_pair
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.registry.adapter import RegistryAdapter


@pytest.fixture(scope='session', autouse=True)
def _nautilus_logging_guard():
    # The preceding standalone experiment has already initialized logging.
    # If run alone, BacktestEngine initializes it normally.
    yield


def _full_composition(tmp_path, monkeypatch, paired):
    monkeypatch.setenv('RTB_NATIVE_ENGINE', ','.join(sorted(SUPPORTED_NATIVE_SLOTS)))
    days = generate_tape(tmp_path, 'boundaries')
    frame = pd.read_parquet(tmp_path / 'btcusdt' / 'aggTrades' / (days[0] + '.parquet'))
    assert len(frame) == 1800
    instrument = make_instrument()
    registry = RegistryAdapter()
    events, entries, strategy_events = [], [], []
    class Store(dict):
        def __setitem__(self, key, value):
            events.append(('write', canonical(key), canonical(value)))
            super().__setitem__(key, value)
    registry._store = Store()
    start = int(frame.timestamp.iloc[0] // 86400000 * 86400000)
    actors, strategy = build_raw_actors_and_strategy(
        registry, tmp_path, instrument.id, start, str(tmp_path),
        BacktestConfig(strategy_file=''), actor_plan=full_actor_plan(), cache_build=True)
    from backend_nautilus.backtest.engine_runner import _canonical_actor_name
    assert [_canonical_actor_name(a) for a in actors] == list(FULL_ACTOR_ORDER)
    assert isinstance(strategy, YAMLSignalStrategy)
    hosts = [a for a in actors if isinstance(a, NativeEngineActor)]
    extras = next(a for a in hosts if a._native_slot == 'extras')
    velocity = next(a for a in hosts if a._native_slot == 'velocity')
    original_trade = NativeEngineActor.on_trade_tick
    original_start = NativeEngineActor.on_start
    original_publish = NativeEngineActor.publish_data
    def publish(self, data_type, data, *args, **kwargs):
        events.append(('publish', canonical([data_type.type.__module__ + '.' + data_type.type.__qualname__, data_type.metadata]), canonical(data)))
        return original_publish(self, data_type, data, *args, **kwargs)
    monkeypatch.setattr(NativeEngineActor, 'publish_data', publish)
    if paired:
        def on_start(self):
            if self is not velocity:
                return original_start(self)
        def on_trade(self, tick):
            original_trade(self, tick)
            if self is extras:
                velocity.handle_trade_tick(tick)
        monkeypatch.setattr(NativeEngineActor, 'on_start', on_start)
        monkeypatch.setattr(NativeEngineActor, 'on_trade_tick', on_trade)
    engine = BacktestEngine(BacktestEngineConfig(trader_id=TraderId('FULL-PAIR-001'), logging=LoggingConfig(log_level='ERROR')))
    engine.add_venue(venue=Venue('BINANCE'), oms_type=OmsType.NETTING,
                     account_type=AccountType.MARGIN, base_currency=USDT,
                     starting_balances=[Money(500.0, USDT)], default_leverage=Decimal('5'))
    engine.add_instrument(instrument)
    for actor in actors:
        engine.add_actor(actor)
    engine.add_actor(BarSnapshotActor(registry, instrument.id))
    engine.add_strategy(strategy)
    ticks = [TradeTick(instrument_id=instrument.id, price=instrument.make_price(row.price),
                       size=instrument.make_qty(row.quantity), aggressor_side=AggressorSide.SELLER if row.is_buyer_maker else AggressorSide.BUYER,
                       trade_id=TradeId(str(row.agg_trade_id)), ts_event=int(row.timestamp) * 1000000,
                       ts_init=int(row.timestamp) * 1000000) for row in frame.itertuples()]
    seen_subs = []
    strategy_codes = {getattr(YAMLSignalStrategy, name).__code__: name for name in ('on_trade_tick', 'on_bar')}
    topic = 'data.trades.BINANCE.BTCUSDT-PERP'
    old_profile = sys.getprofile()
    def profile(frame, event, arg):
        if event != 'call':
            return
        if frame.f_code is original_trade.__code__:
            actor, tick = frame.f_locals['self'], frame.f_locals['tick']
            entries.append((str(tick.trade_id), actor._native_slot))
            if not seen_subs:
                for sub in actor.msgbus.subscriptions():
                    if fnmatchcase(topic, sub.topic):
                        owner = getattr(sub.handler, '__self__', None)
                        seen_subs.append((getattr(owner, '_native_slot', type(owner).__name__), sub.topic,
                                          getattr(sub.handler, '__name__', ''), sub.priority))
        elif frame.f_code in strategy_codes:
            strategy_events.append((strategy_codes[frame.f_code], canonical(dict(registry._store))))
    try:
        engine.add_data(ticks)
        sys.setprofile(profile)
        engine.run(streaming=True)
    finally:
        sys.setprofile(old_profile)
        engine.end()
    return events, entries, strategy_events, seen_subs


def test_full_registered_synthetic_cribado_pair(tmp_path, monkeypatch):
    with monkeypatch.context() as m:
        baseline = _full_composition(tmp_path / 'baseline', m, False)
    with monkeypatch.context() as m:
        paired = _full_composition(tmp_path / 'paired', m, True)
    left, right = baseline[3], paired[3]
    assert len(left) == 26 and len(right) == 25
    velocity_index = next(i for i, sub in enumerate(left) if sub[0] == 'velocity')
    assert left[velocity_index - 1][0] == 'extras'
    assert left[:velocity_index] + left[velocity_index + 1:] == right
    for label, expected, actual in zip(('joint stream', 'host entries', 'strategy observations'), baseline[:3], paired[:3]):
        for index, (a, b) in enumerate(zip(expected, actual)):
            assert a == b, f'{label} first difference at {index}: {a!r} != {b!r}'
        assert len(expected) == len(actual), f'{label} length: {len(expected)} != {len(actual)}'
    for result in (baseline, paired):
        assert sum(entry[1] == 'extras' for entry in result[1]) == 1800
        assert sum(entry[1] == 'velocity' for entry in result[1]) == 1800
        assert sum(event[0] == 'on_trade_tick' for event in result[2]) == 1800
    counts = {kind: sum(event[0] == kind for event in baseline[0]) for kind in ('write', 'publish')}
    assert counts['write'] and counts['publish']
    print('FULL_PAIR_COUNTS', counts, 'host_entries', len(baseline[1]),
          'strategy_entries', len(baseline[2]), 'receivers', len(left), len(right))


@pytest.mark.parametrize('scenario', ['normal', 'nested', 'error'])
def test_closed_builder_differential(tmp_path, monkeypatch, scenario):
    baseline = run_pair(tmp_path, monkeypatch, False, scenario)
    paired = run_pair(tmp_path, monkeypatch, 'closed', scenario)
    assert baseline[1:] == paired[1:]
    assert paired[0] == [('pair', 'outer')] + ([('pair', 'inner')] if scenario == 'nested' else [])
    assert paired[4]


def test_closed_checkpoint_continuity(tmp_path, monkeypatch):
    baseline = run_pair(tmp_path, monkeypatch, False, 'normal', checkpoint=True)
    paired = run_pair(tmp_path, monkeypatch, 'closed', 'normal', checkpoint=True)
    assert baseline[1:] == paired[1:]
    assert paired[4]


@pytest.mark.parametrize('selector, expected', [('', []), ('extras', ['extras']),
                                              ('velocity', ['velocity'])])
def test_default_and_mixed_builder_remain_ungrouped(tmp_path, monkeypatch, selector, expected):
    monkeypatch.setenv('RTB_NATIVE_ENGINE', selector)
    instrument = make_instrument()
    actors, _ = build_raw_actors_and_strategy(
        RegistryAdapter(), tmp_path, instrument.id, 1785542400000, str(tmp_path),
        BacktestConfig(strategy_file=''))
    native = [a._native_slot for a in actors if isinstance(a, NativeEngineActor)
              and a._native_slot in ('extras', 'velocity')]
    assert native == expected
    names = [a.__class__.__name__ for a in actors]
    if 'extras' not in expected:
        assert 'AggTradeOrderFlowExtrasActor' in names
    if 'velocity' not in expected:
        assert 'TradeVelocityActor' in names
