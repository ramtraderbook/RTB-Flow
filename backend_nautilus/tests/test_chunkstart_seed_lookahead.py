"""Replay-start seeds must never consume unfinished candles."""

import pandas as pd
import pytest
from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import Bar, TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TradeId, TraderId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.data.klines import clear_klines_cache
from backend_nautilus.indicators.base_accumulator_actor import _make_bar_type
from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor
from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor
from backend_nautilus.indicators.orderflow.footprint_actor import FootprintActor
from backend_nautilus.registry.adapter import RegistryAdapter

START = 1_743_465_600_000  # 2025-04-01 00:00 UTC
INSTRUMENT = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")


def _write_klines(path, future_volume):
    directory = path / "btcusdt" / "klines_1m"
    directory.mkdir(parents=True, exist_ok=True)
    rows = [{"open_time": START + i * 60_000, "open": 100.0, "high": 100.0,
             "low": 100.0, "close": 100.0, "volume": future_volume,
             "taker_buy_volume": future_volume} for i in range(1440)]
    pd.DataFrame(rows).to_parquet(directory / "2025-04-01.parquet")
    clear_klines_cache()


def _actor(cls, path, start, clock_ms=None):
    clock = TestClock()
    clock.set_time((clock_ms if clock_ms is not None else start) * 1_000_000)
    registry = RegistryAdapter()
    kwargs = {"registry": registry, "data_dir": path}
    kwargs["replay_start_ms"] = start
    actor = cls(**kwargs)
    actor.register_base(portfolio=TestComponentStubs.portfolio(),
                        msgbus=MessageBus(trader_id=TraderId("SEED-001"), clock=clock),
                        cache=TestComponentStubs.cache(), clock=clock)
    actor.on_start()
    return actor, registry


def _tick(ts_ms):
    return TradeTick(instrument_id=INSTRUMENT, price=Price.from_str("100"),
                     size=Quantity.from_str("1"), aggressor_side=AggressorSide.BUYER,
                     trade_id=TradeId("1"), ts_event=ts_ms * 1_000_000,
                     ts_init=ts_ms * 1_000_000)


def _bar(tf, end_ms):
    return Bar(bar_type=_make_bar_type(INSTRUMENT, tf), open=Price.from_str("100"),
               high=Price.from_str("100"), low=Price.from_str("100"),
               close=Price.from_str("100"), volume=Quantity.from_str("1"),
               ts_event=end_ms * 1_000_000, ts_init=end_ms * 1_000_000)


def _published(path, future_volume):
    _write_klines(path, future_volume)
    # Native engine clocks can be initialized after replay start; the explicit
    # start, not that clock, is the seed authority.
    cvd, cr = _actor(CVDActor, path, START, clock_ms=START + 86_400_001)
    delta, dr = _actor(DeltaActor, path, START, clock_ms=START + 86_400_001)
    cvd.on_trade_tick(_tick(START + 1))
    delta.on_trade_tick(_tick(START + 1))
    for tf, duration in (("4h", 14_400_000), ("1D", 86_400_000)):
        cvd.on_bar(_bar(tf, START + duration))
        delta.on_bar(_bar(tf, START + duration))
    return cr, dr


def test_midnight_tick_does_not_seed_forming_candles(tmp_path):
    cr, dr = _published(tmp_path, 12.5)
    assert cr.get("cvd_4h") == pytest.approx(1.0)
    assert cr.get("cvd_1D") == pytest.approx(1.0)
    assert dr.get("delta_accum_24bars_4h") == pytest.approx(1.0)


def test_future_klines_do_not_change_published_values(tmp_path):
    first_cvd, first_delta = _published(tmp_path / "first", 12.5)
    second_cvd, second_delta = _published(tmp_path / "second", 25.0)
    for tf in ("4h", "1D"):
        assert first_cvd.get(f"cvd_{tf}") == second_cvd.get(f"cvd_{tf}")
        assert first_delta.get(f"delta_history_{tf}") == second_delta.get(f"delta_history_{tf}")


def test_closed_four_hour_bar_is_seeded_but_current_day_is_not(tmp_path):
    _write_klines(tmp_path, 12.5)
    start = START + 14_400_000 + 30_000
    cvd, cr = _actor(CVDActor, tmp_path, start, clock_ms=start + 86_400_000)
    delta, dr = _actor(DeltaActor, tmp_path, start, clock_ms=start + 86_400_000)
    cvd.on_trade_tick(_tick(start + 1))
    delta.on_trade_tick(_tick(start + 1))
    for tf, end in (("4h", START + 28_800_000), ("1D", START + 86_400_000)):
        cvd.on_bar(_bar(tf, end))
        delta.on_bar(_bar(tf, end))
    assert cr.get("cvd_4h") == pytest.approx(3001.0)
    assert cr.get("cvd_1D") == pytest.approx(1.0)
    assert dr.get("delta_accum_24bars_4h") == pytest.approx(3001.0)


def test_delta_published_history_has_no_duplicate_periods(tmp_path):
    _, registry = _published(tmp_path, 12.5)
    for tf in ("4h", "1D"):
        times = [row["timestamp"] for row in registry.get(f"delta_history_{tf}")]
        assert len(times) == len(set(times))


def test_footprint_excludes_forming_minute_public_actor(tmp_path):
    directory = tmp_path / "btcusdt" / "klines_1m"
    directory.mkdir(parents=True)
    pd.DataFrame([
        {"open_time": START, "low": 100, "high": 100, "volume": 1, "taker_buy_volume": 1},
        {"open_time": START + 60_000, "low": 200, "high": 200, "volume": 100, "taker_buy_volume": 100},
    ]).to_parquet(directory / "2025-04-01.parquet")
    clear_klines_cache()
    actor, registry = _actor(FootprintActor, tmp_path, START + 90_000)
    actor.on_trade_tick(_tick(START + 90_000))
    assert registry.get("footprint_live_total_vol_1h") == 2.0
    assert registry.get("footprint_live_vpoc_1h") == 100.0
