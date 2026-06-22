"""Regression tests for BUG-1 — OHLCVActor publication timing.

History: the original bug was that `ohlcv_close` was never published in
`on_bar` at all. A subsequent (now-removed) workaround republished it one tick
late, inside `on_trade_tick`, by detecting `OHLCVCalculator._history` growth —
that masked the symptom in this unit-test harness (which drives `on_trade_tick`
directly and never calls `on_bar`) but did NOT fix the real bug: in the real
Nautilus engine, `on_bar` for ALL actors fires strictly after `on_trade_tick`
for every tick belonging to that bar (see
test_ohlcv_close_source_fix.py for the empirical proof against a real
BacktestEngine, and test_actor_order_c1.py for the actor-registration-order
citation) — so a strategy reading `ohlcv_close` inside its own `on_bar` was
reading data published one 5m bar earlier (the on_trade_tick workaround,
firing on the NEXT tick after the strategy already evaluated).

SOURCE FIX (current): `OHLCVActor.on_bar` now publishes `ohlcv_close` directly
from `on_period_close(tf)`, before any downstream actor's `on_bar` for the
same dispatch cycle. `on_trade_tick` no longer touches `ohlcv_close` at all —
it only publishes the per-TF suffixed keys (`ohlcv_5m_close`, etc.).

These tests were rewritten to call `actor.on_bar(...)` explicitly to drive the
close-publication path, matching the actual fixed code path instead of the old
(now nonexistent) on_trade_tick workaround.

Tests:
1. test_ohlcv_close_not_set_before_first_bar_close
       ohlcv_close must be None before ANY bar closes (mid-first-bar ticks,
       no on_bar call yet).
2. test_ohlcv_close_set_at_first_5m_bar_close
       ohlcv_close must appear immediately when on_bar fires for the first
       closed 5m bar.
3. test_ohlcv_close_does_not_change_mid_bar
       After the first 5m bar closes, ohlcv_close must be FROZEN until the
       NEXT on_bar call — intermediate ticks must not update it.
4. test_ohlcv_close_updates_only_at_each_bar_close
       Send 3 bars worth of ticks + on_bar calls; assert ohlcv_close only
       changes at each on_bar (bar-close) call, not between.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.model.data import Bar, TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId, TraderId, TradeId
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.test_kit.stubs.component import TestComponentStubs

from backend_nautilus.indicators.base_accumulator_actor import TIMEFRAMES, _make_bar_type
from backend_nautilus.indicators.general.ohlcv_actor import OHLCVActor
from backend_nautilus.registry.adapter import RegistryAdapter

MASTER_DATA = Path("C:/Users/ramir/Desktop/RTB-Flow-v1.0/data")
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

# 5m duration in ms
_5M_MS = TIMEFRAMES["5m"] * 1000  # 300_000 ms


# ---------------------------------------------------------------------------
# Harness helpers
# ---------------------------------------------------------------------------

def _make_actor(trader_id: str = "TIMING-001") -> tuple[OHLCVActor, RegistryAdapter]:
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = OHLCVActor(registry=registry, data_dir=MASTER_DATA, strict_warmup=False)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    # Minimal setup (skip subscribe to avoid kernel dependency)
    for tf in TIMEFRAMES:
        actor._bar_types[tf] = _make_bar_type(INSTRUMENT_ID, tf)
        actor._is_warmed_up[tf] = True
    return actor, registry


def _tick(ts_ms: int, price: float, tid: int = 1) -> TradeTick:
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(f"{price:.2f}"),
        size=Quantity.from_str("0.10000000"),
        aggressor_side=AggressorSide.BUYER,
        trade_id=TradeId(str(tid)),
        ts_event=ts_ms * 1_000_000,
        ts_init=ts_ms * 1_000_000,
    )


def _bar_5m(actor: OHLCVActor, ts_ms: int) -> Bar:
    """Build a minimal Bar object of the actor's 5m bar_type to drive on_bar.
    OHLCVActor.on_bar only reads bar.bar_type (to resolve tf) and
    bar.ts_event/ts_init for the published snapshot — OHLC values come from
    OHLCVCalculator.on_period_close(tf), not from the Bar object itself."""
    bar_type = actor._bar_types["5m"]
    price = Price.from_str("1.00")
    qty = Quantity.from_str("1.00000000")
    return Bar(
        bar_type=bar_type,
        open=price,
        high=price,
        low=price,
        close=price,
        volume=qty,
        ts_event=ts_ms * 1_000_000,
        ts_init=ts_ms * 1_000_000,
    )


# ---------------------------------------------------------------------------
# Test 1: ohlcv_close not set before first bar closes
# ---------------------------------------------------------------------------

class TestOHLCVCloseNotSetBeforeFirstBarClose:
    def test_ohlcv_close_not_set_before_first_bar_close(self):
        """ohlcv_close must be None/unset before any bar close fires."""
        base_ms = 1_735_689_600_000  # 2025-01-01 00:00 UTC (exact 5m boundary)
        actor, registry = _make_actor(trader_id="TIMING-T1")

        # Feed multiple ticks strictly inside the first 5m bar (never crossing,
        # no on_bar call).
        for i in range(10):
            actor.on_trade_tick(_tick(base_ms + i * 100, price=68000.0 + i, tid=i + 1))

        assert registry.get("ohlcv_close") is None, (
            f"ohlcv_close should be None before any bar close, "
            f"got {registry.get('ohlcv_close')!r}"
        )


# ---------------------------------------------------------------------------
# Test 2: ohlcv_close set when first 5m bar closes (on_bar fires)
# ---------------------------------------------------------------------------

class TestOHLCVCloseSetAtBarClose:
    def test_ohlcv_close_set_at_first_5m_bar_close(self):
        """ohlcv_close must appear as soon as on_bar fires for the first closed
        bar — BEFORE any further tick, matching production ordering where
        on_bar for bar N fires after all of bar N's ticks have already been
        processed via on_trade_tick (see test_ohlcv_close_source_fix.py)."""
        base_ms = 1_735_689_600_000  # exact 5m boundary
        actor, registry = _make_actor(trader_id="TIMING-T2")

        closing_price = 68000.0
        # Tick inside bar[0].
        actor.on_trade_tick(_tick(base_ms + 1000, price=closing_price, tid=1))
        assert registry.get("ohlcv_close") is None

        # OHLCVCalculator only rolls bar[0] into _history lazily, on the
        # FIRST TICK of bar[1] (see ohlcv.py update()) — in the real engine
        # this next-period tick always arrives before on_bar(bar[0]) fires
        # (see test_ohlcv_close_source_fix.py for the empirical proof), so we
        # replicate that ordering here explicitly.
        actor.on_trade_tick(_tick(base_ms + _5M_MS, price=68250.0, tid=2))

        # on_bar fires for bar[0] AFTER its last tick AND bar[1]'s first tick
        # (production ordering).
        actor.on_bar(_bar_5m(actor, base_ms + _5M_MS))

        val = registry.get("ohlcv_close")
        assert val is not None, "ohlcv_close should be set once on_bar fires for the closed bar"
        assert abs(float(val) - closing_price) < 1e-9, (
            f"ohlcv_close={val!r} expected {closing_price} (bar[0] close)"
        )


# ---------------------------------------------------------------------------
# Test 3: ohlcv_close frozen mid-bar (between on_bar calls)
# ---------------------------------------------------------------------------

class TestOHLCVCloseFrozenMidBar:
    def test_ohlcv_close_does_not_change_mid_bar(self):
        """After the first bar's on_bar fires, ohlcv_close must be frozen
        until the NEXT on_bar call — intermediate ticks must not update it."""
        base_ms = 1_735_689_600_000
        actor, registry = _make_actor(trader_id="TIMING-T3")

        # Tick inside bar[0], then bar[1]'s first tick (rolls bar[0] into
        # history — see comment in test 2 above), then on_bar closes bar[0].
        actor.on_trade_tick(_tick(base_ms + 1000, price=68000.0, tid=1))
        bar2_base = base_ms + _5M_MS
        actor.on_trade_tick(_tick(bar2_base, price=68100.0, tid=2))
        actor.on_bar(_bar_5m(actor, bar2_base))
        snap1 = registry.get("ohlcv_close")
        assert snap1 is not None, "ohlcv_close should be set after on_bar fires"

        # Feed more ticks inside the SECOND bar with drastically different
        # prices — no on_bar call yet, so ohlcv_close must stay frozen on
        # bar[0]'s close.
        for i in range(1, 6):
            actor.on_trade_tick(_tick(bar2_base + i * 100 + 1, price=69000.0 + i * 10, tid=10 + i))

        snap_mid = registry.get("ohlcv_close")
        assert snap_mid == snap1, (
            f"ohlcv_close changed mid-bar: was {snap1!r}, now {snap_mid!r}. "
            "ohlcv_close must not update between on_bar calls."
        )


# ---------------------------------------------------------------------------
# Test 4: ohlcv_close updates only when on_bar fires, once per closed bar
# ---------------------------------------------------------------------------

class TestOHLCVCloseOnlyAtBarClose:
    def test_ohlcv_close_updates_only_at_each_bar_close(self):
        """ohlcv_close must step exactly when on_bar fires for each closed
        bar, and stay frozen for all ticks in between.

        Pattern per bar: 5 mid-bar ticks (on_trade_tick only, ohlcv_close
        frozen), then on_bar(closed bar) — ohlcv_close must immediately equal
        that bar's true close (the last mid-bar tick's price).
        """
        base_ms = 1_735_689_600_000  # exact 5m boundary
        actor, registry = _make_actor(trader_id="TIMING-T4")

        n_bars = 3

        for bar_idx in range(n_bars):
            bar_start_ms = base_ms + bar_idx * _5M_MS

            # Feed 5 ticks mid-bar at diverse prices — on_bar not called yet.
            for j in range(5):
                mid_price = 68000.0 + bar_idx * 200 + j * 50
                actor.on_trade_tick(_tick(
                    bar_start_ms + j * 100 + 1,
                    price=mid_price,
                    tid=bar_idx * 10 + j,
                ))

            # Snapshot BEFORE on_bar fires for this bar.
            before_close = registry.get("ohlcv_close")
            if bar_idx == 0:
                assert before_close is None, (
                    f"bar {bar_idx}: ohlcv_close should be None before the first on_bar call"
                )
            else:
                assert before_close is not None, (
                    f"bar {bar_idx}: ohlcv_close should still hold the PREVIOUS "
                    "bar's close (frozen) before this bar's on_bar fires"
                )

            # The last mid-bar tick's price is this bar's true close.
            last_mid_price = 68000.0 + bar_idx * 200 + 4 * 50

            # OHLCVCalculator only rolls THIS bar into _history lazily, on the
            # FIRST TICK of the NEXT bar (see ohlcv.py update()) — feed that
            # tick before on_bar, matching the real engine's tick-then-bar
            # ordering (see test_ohlcv_close_source_fix.py).
            boundary_ts = base_ms + (bar_idx + 1) * _5M_MS
            actor.on_trade_tick(_tick(boundary_ts, price=68999.0, tid=bar_idx * 10 + 99))

            # on_bar fires for THIS bar (production ordering: after all its
            # own ticks AND the next bar's first tick have already been
            # processed via on_trade_tick).
            actor.on_bar(_bar_5m(actor, boundary_ts))

            after_close = registry.get("ohlcv_close")
            assert after_close is not None, f"bar {bar_idx}: ohlcv_close not set after on_bar"
            assert abs(float(after_close) - last_mid_price) < 1e-9, (
                f"bar {bar_idx}: ohlcv_close={after_close!r} expected {last_mid_price} "
                "(this bar's true close, the last tick before on_bar fired)"
            )
