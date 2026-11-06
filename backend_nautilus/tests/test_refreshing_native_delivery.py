"""Real Replay delivery versus the private observation callback path, synthetic only."""
import asyncio
from copy import deepcopy
from decimal import Decimal

import pytest
from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.actor import Actor
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import DataType, TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money

from backend_nautilus.backtest.actor_planner import plan_for_strategies
from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.data_loader import DataLoader
from backend_nautilus.backtest.engine_runner import build_raw_actors_and_strategy, feed_raw_l2_for_day_if_active
from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.live.refreshing_observer import RefreshingObserver
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.test_actor_planner_layering import _cond, _strategy
from backend_nautilus.tests.test_pulling_actor import snapshot
from backend_nautilus.tests.test_refreshing_actor import EMPTY, UNKNOWN, values

BASE_MS = 1_785_542_400_000


def sample_events(instrument, sides):
    def book(ms, bid=10, ask=10, **flags):
        return snapshot(BASE_MS + ms, bids=((100, bid),), asks=((101, ask),),
                        instrument=instrument.id, **flags)
    def trade(ms, side, *, arrival=None):
        return TradeTick(instrument.id, instrument.make_price(100 if side == 'bid' else 101),
                         instrument.make_qty(1),
                         AggressorSide.SELLER if side == 'bid' else AggressorSide.BUYER,
                         TradeId(f'{ms}-{side}'), (BASE_MS + ms) * 1_000_000,
                         (BASE_MS + (ms if arrival is None else arrival)) * 1_000_000)
    for start in (1000, 7000):
        yield book(start)
        for offset in (1000, 2000, 3000):
            ms = start + offset
            for side in sides:
                yield trade(ms - 1, side)
            yield book(ms, bid=9 if 'bid' in sides else 10, ask=9 if 'ask' in sides else 10)
            yield book(ms + 100)
        if start == 1000:
            yield book(5000, gap=True)
            yield book(6000)
            yield book(6100)
    # Exchange timestamp equals the last snapshot, but arrives afterwards.
    yield trade(10100, 'bid', arrival=10105)
    yield book(10110)
    yield book(10120)


class Probe(Actor):
    def __init__(self, registry, instrument_id):
        super().__init__()
        self.registry, self.instrument_id = registry, instrument_id
        self.rows = []

    def on_start(self):
        self.subscribe_data(DataType(RawL2Snapshot), instrument_id=self.instrument_id)

    def on_data(self, data):
        self.rows.append((data.ts_event, deepcopy(values(self.registry))))

    def on_stop(self):
        self.unsubscribe_data(DataType(RawL2Snapshot), instrument_id=self.instrument_id)


def replay(tmp_path, monkeypatch, sides, chunk_size):
    instrument, registry = make_instrument(), RegistryAdapter()
    plan = plan_for_strategies([_strategy(_cond('depth', 'refreshing_active'))], include_context=False)
    actors, _ = build_raw_actors_and_strategy(
        registry, tmp_path, instrument.id, BASE_MS, str(tmp_path),
        BacktestConfig(strategy_file='', execution_mode='nautilus_trade_fill'), actor_plan=plan)
    assert [type(actor).__name__ for actor in actors] == ['RefreshingActor']
    assert plan.is_promotable is False
    engine = BacktestEngine(config=BacktestEngineConfig(
        trader_id=TraderId('REFRESHING-PROBE-001'), logging=LoggingConfig(bypass_logging=True)))
    probe = Probe(registry, instrument.id)
    inputs = list(sample_events(instrument, sides))
    books = [event for event in inputs if isinstance(event, RawL2Snapshot)]
    trades = [event for event in inputs if isinstance(event, TradeTick)]
    try:
        engine.add_venue(venue=Venue('BINANCE'), oms_type=OmsType.NETTING,
                         account_type=AccountType.MARGIN, base_currency=USDT,
                         starting_balances=[Money(500, USDT)], default_leverage=Decimal('5'))
        engine.add_instrument(instrument)
        for actor in [*actors, probe]: engine.add_actor(actor)
        previous = 0
        for start in range(0, len(books), chunk_size):
            chunk = books[start:start + chunk_size]
            monkeypatch.setattr(DataLoader, 'iter_raw_l2', lambda *a, **k: iter(chunk))
            selected = [t for t in trades if previous < t.ts_init <= chunk[-1].ts_init]
            if selected: engine.add_data(selected, sort=False)
            assert feed_raw_l2_for_day_if_active(engine, True, str(tmp_path), 'btcusdt', '2026-08-01') == len(chunk)
            engine.sort_data()
            engine.run(streaming=True)
            engine.clear_data()
            previous = chunk[-1].ts_init
        assert len(probe.rows) == len(books)
        assert engine.cache.orders() == [] and engine.cache.positions() == []
        engine.end()
        assert values(registry) == UNKNOWN
        return probe.rows
    finally:
        engine.dispose()


async def observe(sides):
    instrument = make_instrument()
    observer = RefreshingObserver(asyncio.get_running_loop(), instrument.id)
    rows = []
    for event in sample_events(instrument, sides):
        depth = isinstance(event, RawL2Snapshot)
        assert (observer.submit_snapshot if depth else observer.submit_trade)(event)
        await asyncio.sleep(0)
        if depth: rows.append((event.ts_event, observer.get_indicators()))
    observer.close()
    assert observer.get_indicators() == UNKNOWN
    return rows


@pytest.mark.parametrize('sides', [('bid',), ('ask',), ('bid', 'ask')])
def test_native_and_observation_sequence_match_with_chunking_and_late_events(tmp_path, monkeypatch, sides):
    baseline = replay(tmp_path, monkeypatch, sides, 100)
    assert replay(tmp_path, monkeypatch, sides, 1) == baseline
    assert replay(tmp_path, monkeypatch, sides, 3) == baseline
    assert asyncio.run(observe(sides)) == baseline
    result = dict(baseline)
    at = lambda ms: result[(BASE_MS + ms) * 1_000_000]
    levels = [dict(price=100 if side == 'bid' else 101, side=side, count=3,
                   last_seen=(BASE_MS + 4100) / 1000) for side in sorted(sides)]
    assert at(4100) == dict(refreshing_levels=levels, refreshing_active=True,
                            refreshing_side=sides[0].upper() if len(sides) == 1 else None)
    assert at(5000) == at(6000) == at(10110) == UNKNOWN
    assert at(6100) == at(10120) == EMPTY
    assert at(10100)['refreshing_active'] is True
