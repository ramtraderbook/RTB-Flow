"""Backtest builder's ordered registry writes with synthetic historical seeds."""
from collections.abc import MutableMapping
import hashlib
import sys
from pathlib import Path
import time

import numpy as np
import pandas as pd
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS
from backend_nautilus.backtest import engine_runner
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.engine_runner import build_registry_and_actors, build_strategy, run_replay_loop
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.registry.adapter import RegistryAdapter
from results.rust_engine.registry_write_observer import _encode
from results.rust_engine.offline_live_bus_parity import offline_fence, register_order_guards, _assert_isolated
from nautilus_trader.cache.cache import Cache
from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.data.engine import DataEngine
from nautilus_trader.model.identifiers import TraderId
from nautilus_trader.test_kit.stubs.component import TestComponentStubs
from backend_nautilus.data.catalog_helpers import make_instrument, trade_ticks_from_df, bars_from_df
import scripts.run_live_nautilus as live


DAY = pd.Timestamp('2026-08-03', tz='UTC')


class _Store(MutableMapping):
    def __init__(self):
        self.data = {}
        self.hash = hashlib.sha256()
        self.count = 0
        self.non_none = set()

    def __getitem__(self, key): return self.data[key]
    def __iter__(self): return iter(self.data)
    def __len__(self): return len(self.data)
    def __delitem__(self, key): del self.data[key]
    def copy(self): return self.data.copy()

    def __setitem__(self, key, value):
        self.hash.update(_encode((key, value)))
        self.data[key] = value
        self.count += 1
        if value is not None:
            self.non_none.add(key)


def _seeds(root, perturb=False):
    for days_before in (2, 1):
        day = DAY - pd.Timedelta(days=days_before)
        start = int(day.timestamp() * 1000)
        i = np.arange(1440, dtype='int64')
        close = 68000.0 + i * 0.01
        if perturb and days_before == 1:
            close[-1] += 10.0
        frame = pd.DataFrame({
            'open_time': start + i * 60000, 'open': 68000.0 + i * 0.01,
            'high': 68020.0 + i * 0.01, 'low': 67980.0 + i * 0.01,
            'close': close, 'volume': np.full(1440, 2.0),
            'close_time': start + i * 60000 + 59999,
            'quote_volume': np.full(1440, 136000.0),
            'trades': np.full(1440, 20, dtype='int64'),
            'taker_buy_volume': np.full(1440, 1.2),
            'taker_buy_quote_volume': np.full(1440, 81600.0),
        })
        oi = pd.DataFrame({'timestamp': start + np.arange(288, dtype='int64') * 300000,
                           'sum_open_interest': 1000.0 + np.arange(288, dtype='float64')})
        for family, data in (('klines_1m', frame), ('oi_history', oi)):
            folder = root / 'btcusdt' / family
            folder.mkdir(parents=True, exist_ok=True)
            data.to_parquet(folder / f'{day.date()}.parquet', index=False)

    start = int(DAY.timestamp() * 1000)
    i = np.arange(2000, dtype='int64')
    trades = pd.DataFrame({
        'agg_trade_id': i, 'price': 68000.0 + (i % 100) * 0.1,
        'quantity': np.full(2000, 0.01), 'first_trade_id': i,
        'last_trade_id': i, 'timestamp': start + i * 700,
        'is_buyer_maker': i % 2 == 0,
    })
    folder = root / 'btcusdt' / 'aggTrades'
    folder.mkdir(parents=True, exist_ok=True)
    trades.to_parquet(folder / f'{DAY.date()}.parquet', index=False)
    oi = pd.DataFrame({'timestamp': start + np.arange(288, dtype='int64') * 300000,
                       'sum_open_interest': 1300.0 + np.arange(288, dtype='float64')})
    oi.to_parquet(root / 'btcusdt' / 'oi_history' / f'{DAY.date()}.parquet', index=False)


def _lane(monkeypatch, root, native):
    if native:
        monkeypatch.setenv('RTB_NATIVE_ENGINE', ','.join(sorted(SUPPORTED_NATIVE_SLOTS)))
    else:
        monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    original_init = RegistryAdapter.__init__
    stores = []
    def observed_init(instance):
        original_init(instance)
        instance._store = _Store()
        stores.append(instance._store)
    flow_actors = []
    original_flow = engine_runner._make_flow_ema_actor
    def observed_flow(*args, **kwargs):
        actor = original_flow(*args, **kwargs)
        flow_actors.append(actor)
        return actor
    with monkeypatch.context() as patch:
        patch.setattr(RegistryAdapter, '__init__', observed_init)
        patch.setattr(engine_runner, '_make_flow_ema_actor', observed_flow)
        registry, bars, ticks = build_registry_and_actors(
            data_dir=root, replay_start_ms=int(DAY.timestamp() * 1000),
            instrument_id=InstrumentId.from_str('BTCUSDT-PERP.BINANCE'),
            trader_id='SEEDPAR-001', verbose=False)
    assert stores == [registry._store]
    actors = {id(actor): actor for actor in bars + ticks + flow_actors}
    slots = {actor._native_slot for actor in actors.values() if isinstance(actor, NativeEngineActor)}
    if native:
        assert slots == set(SUPPORTED_NATIVE_SLOTS) and len(slots) == 27
    else:
        assert not slots
    strategies = Path(__file__).resolve().parents[2] / 'backend' / 'signals' / 'strategies'
    config = BacktestConfig(strategy_file=str(strategies),
                            strategy_name='05152026_diagnostic_vwap_tap_fidelity',
                            execution_mode='compat_fixed_slippage')
    instrument = InstrumentId.from_str('BTCUSDT-PERP.BINANCE')
    build_strategy(registry=registry, instrument_id=instrument,
                   strategies_dir=str(strategies), backtest_config=config,
                   actors_with_bar=bars, actors_tick=ticks)
    run_replay_loop(df_trades=pd.read_parquet(root / 'btcusdt' / 'aggTrades' / f'{DAY.date()}.parquet'),
                    actors_with_bar=bars, actors_tick=ticks, instrument_id=instrument,
                    strategy=ticks[-1], verbose=False)
    return stores[0]


def test_seeded_builder_ordered_writes_match(monkeypatch, tmp_path):
    started = time.perf_counter()
    _seeds(tmp_path)
    python = _lane(monkeypatch, tmp_path, False)
    native = _lane(monkeypatch, tmp_path, True)
    assert python.count > 0 and python.count == native.count, (python.count, native.count)
    assert python.hash.hexdigest() == native.hash.hexdigest(), (python.hash.hexdigest(), native.hash.hexdigest())
    for lane in (python, native):
        assert 'oi_current' in lane.non_none, (lane.count, sorted(lane.non_none))
        assert 'volume_1h' in lane.non_none
    print(f'parity writes={python.count}/{native.count} seconds={time.perf_counter() - started:.2f}', file=sys.__stdout__)


def test_seeded_builder_perturbed_close_changes_digest(monkeypatch, tmp_path):
    started = time.perf_counter()
    _seeds(tmp_path / 'python')
    _seeds(tmp_path / 'native', perturb=True)
    python = _lane(monkeypatch, tmp_path / 'python', False)
    native = _lane(monkeypatch, tmp_path / 'native', True)
    assert python.hash.hexdigest() != native.hash.hexdigest()
    print(f'negative writes={python.count}/{native.count} seconds={time.perf_counter() - started:.2f}', file=sys.__stdout__)


def _live_lane(monkeypatch, root, native):
    if native:
        monkeypatch.setenv('RTB_NATIVE_ENGINE', ','.join(sorted(SUPPORTED_NATIVE_SLOTS)))
    else:
        monkeypatch.delenv('RTB_NATIVE_ENGINE', raising=False)
    instrument = make_instrument()
    start = int(DAY.timestamp() * 1000)
    strategies = root / 'strategies'
    strategies.mkdir()
    registry = RegistryAdapter()
    store = _Store()
    registry._store = store
    clock = TestClock()
    clock.set_time(start * 1_000_000)
    bus = MessageBus(trader_id=TraderId('SEEDLIVE-001'), clock=clock)
    register_order_guards(bus)
    cache = Cache()
    data_engine = DataEngine(msgbus=bus, cache=cache, clock=clock)
    portfolio = TestComponentStubs.portfolio()
    config = BacktestConfig(strategy_file='', data_dir=str(root), output_dir=str(root),
                            imbalance_warmup_enabled=False)
    actors, strategy = live._build_actors_and_strategy(
        registry=registry, data_dir=root, instrument_id=instrument.id, now_ms=start,
        strategies_dir=str(strategies), sim_config=config)
    assert strategy._config.live_mode is True
    _assert_isolated(bus, data_engine, strategy)
    if native:
        assert len(actors) == 27 and all(type(a) is NativeEngineActor for a in actors)
        assert {a._native_slot for a in actors} == set(SUPPORTED_NATIVE_SLOTS)
        assert len({id(a._engine) for a in actors}) == 1
    else:
        assert not any(isinstance(a, NativeEngineActor) for a in actors)
    df = pd.read_parquet(root / 'btcusdt' / 'aggTrades' / f'{DAY.date()}.parquet')
    ticks = trade_ticks_from_df(df, instrument)
    bars = [bar for bar in bars_from_df(df, instrument, window_end_ms=int(df.timestamp.max()) + 1)
            if str(bar.bar_type).endswith('-5-MINUTE-LAST-EXTERNAL')]
    assert len(bars) >= 4 and all(b.ts_init == b.ts_event - 1 for b in bars)
    events = sorted([*ticks, *bars], key=lambda event: event.ts_init)
    started = []
    try:
        for actor in actors:
            actor.register_base(portfolio=portfolio, msgbus=bus, cache=cache, clock=clock)
            actor.start()
            started.append(actor)
        _assert_isolated(bus, data_engine, strategy)
        for event in events:
            for handler in clock.advance_time(event.ts_event):
                handler.handle()
            data_engine.process(event)
        _assert_isolated(bus, data_engine, strategy)
    finally:
        for actor in reversed(started):
            actor.stop()
        _assert_isolated(bus, data_engine, strategy)
    return store


def test_seeded_live_builder_ordered_writes_match(monkeypatch, tmp_path):
    started = time.perf_counter()
    _seeds(tmp_path / 'python')
    _seeds(tmp_path / 'native')
    with offline_fence(monkeypatch) as guard:
        python = _live_lane(guard, tmp_path / 'python', False)
        native = _live_lane(guard, tmp_path / 'native', True)
    assert python.count > 0 and python.count == native.count, (python.count, native.count)
    assert python.hash.hexdigest() == native.hash.hexdigest(), (python.hash.hexdigest(), native.hash.hexdigest())
    for lane in (python, native):
        assert {'oi_current', 'volume_1h'} <= lane.non_none, sorted(lane.non_none)
    print(f'live parity writes={python.count}/{native.count} seconds={time.perf_counter() - started:.2f}', file=sys.__stdout__)


def test_seeded_live_builder_perturbed_close_changes_digest(monkeypatch, tmp_path):
    started = time.perf_counter()
    _seeds(tmp_path / 'python')
    _seeds(tmp_path / 'native', perturb=True)
    with offline_fence(monkeypatch) as guard:
        python = _live_lane(guard, tmp_path / 'python', False)
        native = _live_lane(guard, tmp_path / 'native', True)
    assert python.hash.hexdigest() != native.hash.hexdigest()
    print(f'live negative writes={python.count}/{native.count} seconds={time.perf_counter() - started:.2f}', file=sys.__stdout__)
