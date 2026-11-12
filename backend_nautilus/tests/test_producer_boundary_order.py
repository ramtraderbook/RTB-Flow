from decimal import Decimal

import pandas as pd
import pytest
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.config import BacktestEngineConfig, LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.enums import AccountType, OmsType
from nautilus_trader.model.identifiers import TraderId, Venue
from nautilus_trader.model.objects import Money

from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
from backend_nautilus.backtest.cache_build_core import replay_one_day
from backend_nautilus.data.catalog_helpers import bars_from_df, make_instrument, trade_ticks_from_df
from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor
from backend_nautilus.registry.adapter import RegistryAdapter


def _df(base, offsets, quantities):
    return pd.DataFrame({"timestamp": [base + x for x in offsets], "price": [68000.0 + x / 1000 for x in offsets],
                         "quantity": quantities, "is_buyer_maker": [False] * len(offsets),
                         "agg_trade_id": list(range(1, len(offsets) + 1))})


def _engine(tmp_path):
    instrument = make_instrument()
    engine = BacktestEngine(config=BacktestEngineConfig(trader_id=TraderId("BOUNDARY-001"), logging=LoggingConfig(log_level="ERROR")))
    engine.add_venue(venue=Venue("BINANCE"), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
                     base_currency=USDT, starting_balances=[Money(10000, USDT)], default_leverage=Decimal("5"))
    engine.add_instrument(instrument)
    registry = RegistryAdapter()
    engine.add_actor(DeltaActor(registry, data_dir=tmp_path, strict_warmup=False))
    snap = BarSnapshotActor(registry, instrument.id)
    engine.add_actor(snap)
    return engine, instrument, snap


def _run(engine, instrument, snap, df, producer):
    if producer:
        outcome = replay_one_day(engine=engine, snapper=snap, instrument=instrument, df=df,
                                 trade_ticks_from_df=trade_ticks_from_df, bars_from_df=bars_from_df)
        assert outcome.ok, outcome.error
    else:
        engine.add_data(trade_ticks_from_df(df, instrument), sort=False)
        engine.add_data(bars_from_df(df, instrument), sort=False)
        engine.sort_data()
        engine.run(streaming=True)
        engine.clear_data()


def _assert_rows(rows, expected, prices):
    assert [row["values"]["delta_current_5m"] for row in rows] == expected
    assert [row["values"]["ohlcv_5m_volume"] for row in rows] == expected
    assert [(r["values"]["ohlcv_5m_open"], r["values"]["ohlcv_5m_high"],
             r["values"]["ohlcv_5m_low"], r["values"]["ohlcv_5m_close"]) for r in rows] == prices


@pytest.mark.parametrize("base,offsets,quantities,expected", [
    (1735689600000, [1, 300000, 300001], [1, 7, 2], [1, 9]),
    (1735775700000, [1, 300000, 300001], [1, 7, 2], [1, 9]),
    (1735689600000, [1, 299999, 300001], [1, 7, 2], [8, 2]),
])
@pytest.mark.parametrize("producer", [True, False])
def test_adjacent_bars_native_engine(tmp_path, base, offsets, quantities, expected, producer):
    engine, instrument, snap = _engine(tmp_path)
    _run(engine, instrument, snap, _df(base, offsets, quantities), producer)
    if expected == [1, 9]:
        prices = [(68000.0, 68000.0, 68000.0, 68000.0),
                  (68300.0, 68300.0, 68300.0, 68300.0)]
    else:
        prices = [(68000.0, 68300.0, 68000.0, 68300.0),
                  (68300.0, 68300.0, 68300.0, 68300.0)]
    _assert_rows(snap.snapshots, expected, prices)
    engine.end()


@pytest.mark.parametrize("producer", [True, False])
def test_midnight_separate_daily_streams(tmp_path, producer):
    engine, instrument, snap = _engine(tmp_path)
    base = 1735775700000  # 23:55 UTC
    _run(engine, instrument, snap, _df(base, [1], [1]), producer)
    first = list(snap.snapshots)
    if not producer:
        snap.clear()
    _run(engine, instrument, snap, _df(base, [300000, 300001], [7, 2]), producer)
    _assert_rows(first + list(snap.snapshots), [1, 9],
                 [(68000.0, 68000.0, 68000.0, 68000.0),
                  (68300.0, 68300.0, 68300.0, 68300.0)])
    engine.end()
