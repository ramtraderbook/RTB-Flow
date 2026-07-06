"""Delta/CVD forensic-audit hardening tests.

Covers two audit findings:
- #2  DeltaActor seed must not leak future klines on the live on_start path
      (replay_start_ms=None) — mirrors CVDActor's `< now_ms` guard.
- #4  CVD daily-reset timer must be idempotent vs the day-crossing fallback, so
      a late timer does not re-zero the CVD accumulated after the fallback reset.
"""
from __future__ import annotations

import datetime as _dt

import pandas as pd
import pytest

from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.model.data import Bar, TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TradeId, TraderId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.base_accumulator_actor import _make_bar_type
from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor
from backend_nautilus.indicators.orderflow.delta import TIMEFRAMES
from backend_nautilus.indicators.orderflow.delta_actor import DeltaActor
from backend_nautilus.registry.adapter import RegistryAdapter

INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

DAY1_OPEN_MS = 1735689600000          # 2025-01-01 00:00:00 UTC
DAY2_OPEN_MS = DAY1_OPEN_MS + 86_400_000  # 2025-01-02 00:00:00 UTC


def _make_delta_actor(data_dir: str, initial_time_ns: int):
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId("DELTA-AUDIT-001"), clock=clock)
    registry = RegistryAdapter()
    actor = DeltaActor(registry=registry, data_dir=data_dir, strict_warmup=False)
    actor.register_base(
        portfolio=TestComponentStubs.portfolio(),
        msgbus=msgbus,
        cache=TestComponentStubs.cache(),
        clock=clock,
    )
    return actor, registry, clock


def _make_cvd_actor(data_dir: str, initial_time_ns: int):
    clock = TestClock()
    if initial_time_ns > 0:
        clock.set_time(initial_time_ns)
    msgbus = MessageBus(trader_id=TraderId("CVD-AUDIT-001"), clock=clock)
    registry = RegistryAdapter()
    actor = CVDActor(registry=registry, data_dir=data_dir, strict_warmup=False)
    actor.register_base(
        portfolio=TestComponentStubs.portfolio(),
        msgbus=msgbus,
        cache=TestComponentStubs.cache(),
        clock=clock,
    )
    return actor, registry, clock


def _make_tick(ts_ns: int, *, size: float, buyer_aggressive: bool, trade_id: int) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str("68000.0"),
        size=Quantity.from_str(str(round(size, 8))),
        aggressor_side=AggressorSide.BUYER if buyer_aggressive else AggressorSide.SELLER,
        trade_id=TradeId(str(trade_id)),
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


class _Evt:
    def __init__(self, ts_event_ns: int) -> None:
        self.ts_event = ts_event_ns


def _write_full_day_klines(tmp_path, day_open_ms: int, date_str: str) -> None:
    klines_dir = tmp_path / "btcusdt" / "klines_1m"
    klines_dir.mkdir(parents=True, exist_ok=True)
    n = 1440
    times = [day_open_ms + i * 60_000 for i in range(n)]
    df = pd.DataFrame({
        "open_time": times,
        "open": [68000.0] * n,
        "high": [68100.0] * n,
        "low": [67900.0] * n,
        "close": [68050.0] * n,
        "volume": [1.0] * n,
        "close_time": [t + 59999 for t in times],
        "quote_volume": [68000.0] * n,
        "trades": [100] * n,
        "taker_buy_volume": [0.7] * n,
        "taker_buy_quote_volume": [47600.0] * n,
    })
    df.to_parquet(klines_dir / f"{date_str}.parquet", index=False)


# ---------------------------------------------------------------------------
# #2 — Delta seed must not leak future klines on the live on_start path
# ---------------------------------------------------------------------------

def test_delta_seed_excludes_future_klines_on_live_start(tmp_path):
    """`_seed_all(None)` (live on_start) must bound klines by the clock.

    Without the `< now_ms` guard the seed force-loads the whole parquet and the
    5m deque keeps the LATEST bars — i.e. bars from AFTER the clock (look-ahead).
    """
    _write_full_day_klines(tmp_path, DAY2_OPEN_MS, "2025-01-02")

    now_ms = DAY2_OPEN_MS + 360 * 60_000  # 2025-01-02 06:00 UTC; later bars are future
    actor, _, _ = _make_delta_actor(str(tmp_path), initial_time_ns=now_ms * 1_000_000)
    for tf in TIMEFRAMES:
        actor._bar_types[tf] = _make_bar_type(actor._instrument_id, tf)

    actor._seed_all(None)  # live lifecycle path: replay_start_ms is None

    hist = actor._delta_calc.get_history("5m")
    assert hist, "expected seeded 5m history"
    assert max(b["timestamp"] for b in hist) < now_ms, (
        "Delta seed leaked klines at/after the clock (look-ahead risk on live start)"
    )


def test_delta_seed_bounded_by_replay_start_in_backtest(tmp_path):
    """In backtest (replay_start_ms set) the bound is the sim start — no leak."""
    _write_full_day_klines(tmp_path, DAY2_OPEN_MS, "2025-01-02")

    replay_start_ms = DAY2_OPEN_MS + 180 * 60_000  # 03:00 UTC
    actor, _, _ = _make_delta_actor(str(tmp_path), initial_time_ns=replay_start_ms * 1_000_000)
    for tf in TIMEFRAMES:
        actor._bar_types[tf] = _make_bar_type(actor._instrument_id, tf)

    actor._seed_all(replay_start_ms)

    hist = actor._delta_calc.get_history("5m")
    assert hist
    assert max(b["timestamp"] for b in hist) < replay_start_ms


# ---------------------------------------------------------------------------
# #4 — CVD daily-reset timer idempotency vs day-crossing fallback
# ---------------------------------------------------------------------------

def test_cvd_daily_timer_idempotent_after_fallback(tmp_path):
    """Live edge: a post-midnight tick resets via the fallback; the LATE timer
    for the same UTC day must NOT re-zero the CVD accumulated since then."""
    just_after_mid_ns = (DAY2_OPEN_MS + 30_000) * 1_000_000  # 00:00:30
    actor, _, _ = _make_cvd_actor(str(tmp_path), initial_time_ns=just_after_mid_ns)
    for tf in TIMEFRAMES:
        actor._bar_types[tf] = _make_bar_type(actor._instrument_id, tf)
        actor._is_warmed_up[tf] = True
    actor._schedule_resets()  # init alert-seq counters used by reschedule
    actor._last_date = _dt.date(2025, 1, 1)  # last processed day = Jan-1

    # Post-midnight tick → fallback resets for Jan-2, then accumulates +0.5.
    actor.on_trade_tick(_make_tick(just_after_mid_ns, size=0.5, buyer_aggressive=True, trade_id=1))
    assert actor._last_date == _dt.date(2025, 1, 2)
    assert actor._cvd_calc._cvd["5m"] == pytest.approx(0.5)

    # Late UTC-midnight timer for Jan-2 fires AFTER the tick — must be a no-op.
    actor._on_daily_reset_timer(_Evt(DAY2_OPEN_MS * 1_000_000))
    assert actor._cvd_calc._cvd["5m"] == pytest.approx(0.5), (
        "daily timer double-reset after fallback, discarding post-midnight CVD"
    )


def test_cvd_daily_timer_resets_normally_when_it_fires_first(tmp_path):
    """Backtest ordering (timer fires before the post-midnight tick): the timer
    must still perform the reset exactly once — determinism preserved."""
    # Clock at end of Jan-1; accumulate day-1 flow, then fire the Jan-2 timer.
    late_day1_ns = (DAY2_OPEN_MS - 30_000) * 1_000_000  # 2025-01-01 23:59:30
    actor, _, _ = _make_cvd_actor(str(tmp_path), initial_time_ns=late_day1_ns)
    for tf in TIMEFRAMES:
        actor._bar_types[tf] = _make_bar_type(actor._instrument_id, tf)
        actor._is_warmed_up[tf] = True
    actor._schedule_resets()  # init alert-seq counters used by reschedule
    actor._last_date = _dt.date(2025, 1, 1)

    actor.on_trade_tick(_make_tick(late_day1_ns, size=0.5, buyer_aggressive=True, trade_id=1))
    assert actor._cvd_calc._cvd["5m"] == pytest.approx(0.5)

    # Timer for Jan-2 fires first (before any post-midnight tick): _last_date is
    # still Jan-1, so the reset proceeds.
    actor._on_daily_reset_timer(_Evt(DAY2_OPEN_MS * 1_000_000))
    assert actor._cvd_calc._cvd["5m"] == pytest.approx(0.0), "timer must reset when it fires first"
    assert actor._last_date == _dt.date(2025, 1, 2)
