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

MASTER_DATA = Path(str(Path(__file__).resolve().parents[2] / "data"))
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


def _bar_5m(actor: OHLCVActor, ts_ms: int, close_price: float = 100_000.0) -> Bar:
    """Build a 5m Bar object for use in on_bar tests.

    After the bar-event fix, OHLCVActor.on_bar reads bar.close directly for
    the ohlcv_close registry key — NOT from OHLCVCalculator.on_period_close().
    Pass the expected just-closed bar price as close_price so tests assert the
    correct value is published.

    bar.ts_event/ts_init are used for the OHLCVSnapshot timestamp.
    """
    bar_type = actor._bar_types["5m"]
    close = Price.from_str(f"{close_price:.2f}")
    qty = Quantity.from_str("1.00000000")
    return Bar(
        bar_type=bar_type,
        open=close,
        high=close,
        low=close,
        close=close,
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
        processed via on_trade_tick (see test_ohlcv_close_source_fix.py).

        After the bar-event fix, ohlcv_close comes from bar.close (the Nautilus
        Bar event field) — NOT from OHLCVCalculator.on_period_close(). The
        boundary tick below is still kept for the OHLCVSnapshot path (which still
        uses on_period_close), but ohlcv_close no longer depends on it."""
        base_ms = 1_735_689_600_000  # exact 5m boundary
        actor, registry = _make_actor(trader_id="TIMING-T2")

        closing_price = 68000.0
        # Tick inside bar[0].
        actor.on_trade_tick(_tick(base_ms + 1000, price=closing_price, tid=1))
        assert registry.get("ohlcv_close") is None

        # Feed boundary tick to roll bar[0] into _history (needed for
        # OHLCVSnapshot; ohlcv_close itself comes from bar.close now).
        actor.on_trade_tick(_tick(base_ms + _5M_MS, price=68250.0, tid=2))

        # on_bar fires for bar[0] with the correct bar.close = closing_price.
        actor.on_bar(_bar_5m(actor, base_ms + _5M_MS, close_price=closing_price))

        val = registry.get("ohlcv_close")
        assert val is not None, "ohlcv_close should be set once on_bar fires for the closed bar"
        assert abs(float(val) - closing_price) < 1e-9, (
            f"ohlcv_close={val!r} expected {closing_price} (bar[0] close from bar.close)"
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
        # bar[0]'s true close is 68000.0 (last tick before the boundary).
        actor.on_bar(_bar_5m(actor, bar2_base, close_price=68000.0))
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

            # Feed the boundary tick to roll THIS bar into _history (needed for
            # OHLCVSnapshot; ohlcv_close itself comes from bar.close now).
            boundary_ts = base_ms + (bar_idx + 1) * _5M_MS
            actor.on_trade_tick(_tick(boundary_ts, price=68999.0, tid=bar_idx * 10 + 99))

            # on_bar fires for THIS bar with bar.close = last_mid_price.
            actor.on_bar(_bar_5m(actor, boundary_ts, close_price=last_mid_price))

            after_close = registry.get("ohlcv_close")
            assert after_close is not None, f"bar {bar_idx}: ohlcv_close not set after on_bar"
            assert abs(float(after_close) - last_mid_price) < 1e-9, (
                f"bar {bar_idx}: ohlcv_close={after_close!r} expected {last_mid_price} "
                "(this bar's true close, the last tick before on_bar fired)"
            )


# ---------------------------------------------------------------------------
# Test 5: bar.close beats on_period_close in non-boundary case (regression
#         guard for the specific bug where on_period_close returned stale data)
# ---------------------------------------------------------------------------

class TestOHLCVCloseUsesBarCloseNotOnPeriodClose:
    def test_bar_close_wins_over_on_period_close_in_non_boundary_case(self):
        """Prove on_bar uses bar.close (NOT on_period_close) for ohlcv_close.

        This is the specific regression the bar-event fix targets: in production
        the first tick of period N+1 often arrives AFTER the bar event for period
        N (bar event ts_event = period_end; next tick ts_event > period_end). At
        that moment on_period_close("5m") returns bar N-1 (one bar stale) because
        bar N was not yet pushed to _history.

        Setup: feed bar[0], close it. Then feed mid-bar[1] ticks WITHOUT a
        next-period tick — so on_period_close("5m") still returns bar[0] (the
        PREVIOUS bar). Call on_bar with a bar.close that is DELIBERATELY DIFFERENT
        from bar[0]'s close. Assert ohlcv_close == bar.close, not bar[0].
        """
        base_ms = 1_735_689_600_000
        actor, registry = _make_actor(trader_id="TIMING-T5")

        bar0_close = 68000.0
        bar1_close = 69_500.0  # what we put in bar.close — differs from bar0

        # Close bar[0] (with boundary tick to push bar[0] into history).
        actor.on_trade_tick(_tick(base_ms + 1000, price=bar0_close, tid=1))
        boundary0 = base_ms + _5M_MS
        actor.on_trade_tick(_tick(boundary0, price=68100.0, tid=2))  # starts bar[1] in calculator
        actor.on_bar(_bar_5m(actor, boundary0, close_price=bar0_close))
        assert abs(float(registry.get("ohlcv_close")) - bar0_close) < 1e-9

        # Feed mid-bar[1] ticks — no next-period tick yet.
        # on_period_close("5m") at this point returns bar[0] (history = [bar0]).
        # bar[1] is in _bars["5m"] but NOT yet in _history["5m"].
        actor.on_trade_tick(_tick(boundary0 + 1000, price=68200.0, tid=3))
        actor.on_trade_tick(_tick(boundary0 + 2000, price=68300.0, tid=4))

        # on_bar fires for bar[1] WITHOUT a boundary tick.
        # on_period_close("5m") would return bar[0] (stale, bar0_close).
        # bar.close is bar1_close (the correct just-closed price).
        boundary1 = base_ms + 2 * _5M_MS
        actor.on_bar(_bar_5m(actor, boundary1, close_price=bar1_close))

        val = registry.get("ohlcv_close")
        assert val is not None
        assert abs(float(val) - bar1_close) < 1e-9, (
            f"Expected ohlcv_close={bar1_close!r} (from bar.close), "
            f"got {val!r}. If this value is {bar0_close!r}, on_period_close "
            "stale behavior is being used instead of bar.close — regression."
        )
        assert abs(float(val) - bar0_close) > 1.0, (
            f"ohlcv_close={val!r} matches bar[0]'s stale close={bar0_close!r}: "
            "on_period_close behavior leaked into the bar-event path."
        )
