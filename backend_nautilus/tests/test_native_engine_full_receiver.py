"""Test-owned closed composition; not a production dispatch path."""
import pytest
import sys
import warnings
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
    tick_hosts = [a for a in hosts if a._native_slot not in ('technical', 'flow_ema')]
    receiver = tick_hosts[0]
    original_trade = NativeEngineActor.on_trade_tick
    original_start = NativeEngineActor.on_start
    original_publish = NativeEngineActor.publish_data
    def publish(self, data_type, data, *args, **kwargs):
        events.append(('publish', canonical([data_type.type.__module__ + '.' + data_type.type.__qualname__, data_type.metadata]), canonical(data)))
        return original_publish(self, data_type, data, *args, **kwargs)
    monkeypatch.setattr(NativeEngineActor, 'publish_data', publish)
    if paired:
        def on_start(self):
            original_start(self)
            if self in tick_hosts and self is not receiver:
                self.unsubscribe_trade_ticks(self._instrument_id)
        def on_trade(self, tick):
            original_trade(self, tick)
            if self is receiver:
                for host in tick_hosts[1:]:
                    host.handle_trade_tick(tick)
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


def test_full_receiver_characterization(tmp_path, monkeypatch):
    with monkeypatch.context() as m:
        baseline = _full_composition(tmp_path / 'baseline', m, False)
    left = baseline[3]
    native = [i for i, sub in enumerate(left) if sub[0] in SUPPORTED_NATIVE_SLOTS]
    assert len(native) == 25, left
    assert native == list(range(native[0], native[-1] + 1)), (
        'interposed subscriber prevents consolidation: ' + repr(left[native[0]:native[-1] + 1]))
    with monkeypatch.context() as m:
        combined = _full_composition(tmp_path / 'combined', m, True)
    right = combined[3]
    assert right == left[:native[0] + 1] + left[native[-1] + 1:]
    for label, expected, actual in zip(('ordered writes/publications', 'native entries', 'strategy delivery'), baseline[:3], combined[:3]):
        for i, (a, b) in enumerate(zip(expected, actual)):
            assert a == b, f'{label} first mismatch at {i}: {a!r} != {b!r}'
        assert len(expected) == len(actual), f'{label}: {len(expected)} != {len(actual)}'
    assert len(baseline[1]) == 25 * 1800
    assert [slot for _, slot in baseline[1][:25]] == [left[i][0] for i in native]
    assert sum(e[0] == 'on_trade_tick' for e in baseline[2]) == 1800
    counts = {kind: sum(e[0] == kind for e in baseline[0]) for kind in ('write', 'publish')}
    assert all(counts.values())
    warnings.warn(f'FULL_RECEIVER_COUNTS {counts} host_calls={len(baseline[1])} '
                  f'strategy_deliveries={len(baseline[2])} bus_receivers={len(left)}->{len(right)}')
