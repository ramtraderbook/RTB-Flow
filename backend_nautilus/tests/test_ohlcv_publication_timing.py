"""Regression tests for BUG-1 — OHLCVActor publication timing.

Root cause: ohlcv_close was never published.  Master publishes ohlcv_close ONLY when
a bar closes (on_period_close_sync:676, triggered by the aggregator's boundary check).
In the Nautilus harness the PeriodBoundaryTracker fires on_bar BEFORE on_trade_tick,
so the fix correctly detects bar closes inside on_trade_tick when the OHLCVCalculator
history grows.

Tests:
1. test_ohlcv_close_not_set_before_first_bar_close
       ohlcv_close must be None before ANY bar closes (mid-first-bar ticks).
2. test_ohlcv_close_set_at_first_5m_bar_close
       ohlcv_close must appear when on_trade_tick crosses the 5m boundary.
3. test_ohlcv_close_does_not_change_mid_bar
       After the first 5m bar closes, ohlcv_close must be FROZEN until the NEXT
       boundary — intermediate ticks must not update it.
4. test_ohlcv_close_updates_only_at_each_bar_close
       Send 3 bars worth of ticks; assert ohlcv_close only changes at bar-close
       boundaries, not between them.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from nautilus_trader.common.component import TestClock, MessageBus
from nautilus_trader.model.data import TradeTick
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


# ---------------------------------------------------------------------------
# Test 1: ohlcv_close not set before first bar closes
# ---------------------------------------------------------------------------

class TestOHLCVCloseNotSetBeforeFirstBarClose:
    def test_ohlcv_close_not_set_before_first_bar_close(self):
        """ohlcv_close must be None/unset before any bar close fires."""
        base_ms = 1_735_689_600_000  # 2025-01-01 00:00 UTC (exact 5m boundary)
        actor, registry = _make_actor(trader_id="TIMING-T1")

        # Feed multiple ticks strictly inside the first 5m bar (never crossing)
        for i in range(10):
            actor.on_trade_tick(_tick(base_ms + i * 100, price=68000.0 + i, tid=i + 1))

        assert registry.get("ohlcv_close") is None, (
            f"ohlcv_close should be None before any bar close, "
            f"got {registry.get('ohlcv_close')!r}"
        )


# ---------------------------------------------------------------------------
# Test 2: ohlcv_close set when first 5m bar closes
# ---------------------------------------------------------------------------

class TestOHLCVCloseSetAtBarClose:
    def test_ohlcv_close_set_at_first_5m_bar_close(self):
        """ohlcv_close must appear when on_trade_tick crosses the 5m boundary."""
        base_ms = 1_735_689_600_000  # exact 5m boundary
        actor, registry = _make_actor(trader_id="TIMING-T2")

        # Tick inside first bar — ohlcv_close still None
        actor.on_trade_tick(_tick(base_ms + 1000, price=68000.0, tid=1))
        assert registry.get("ohlcv_close") is None

        # Tick at bar[1] start — crosses the 5m boundary, closes bar[0]
        closing_price = 68000.0  # last close of bar[0] before crossing
        actor.on_trade_tick(_tick(base_ms + _5M_MS, price=68250.0, tid=2))

        val = registry.get("ohlcv_close")
        assert val is not None, "ohlcv_close should be set after 5m bar closes"
        # The closed bar[0] had close=68000.0 (last update before boundary crossing)
        assert abs(float(val) - closing_price) < 1e-9, (
            f"ohlcv_close={val!r} expected {closing_price} (bar[0] close)"
        )


# ---------------------------------------------------------------------------
# Test 3: ohlcv_close frozen mid-bar
# ---------------------------------------------------------------------------

class TestOHLCVCloseFrozenMidBar:
    def test_ohlcv_close_does_not_change_mid_bar(self):
        """After first bar close, ohlcv_close must be frozen until next bar close."""
        base_ms = 1_735_689_600_000
        actor, registry = _make_actor(trader_id="TIMING-T3")

        # Feed tick before first close (close of bar[0] = 68000.0)
        actor.on_trade_tick(_tick(base_ms + 1000, price=68000.0, tid=1))

        # Cross boundary — closes bar[0]
        actor.on_trade_tick(_tick(base_ms + _5M_MS, price=68100.0, tid=2))
        snap1 = registry.get("ohlcv_close")
        assert snap1 is not None, "ohlcv_close should be set after bar close"

        # Feed ticks inside second bar with drastically different prices
        bar2_base = base_ms + _5M_MS
        for i in range(5):
            actor.on_trade_tick(_tick(bar2_base + i * 100 + 1, price=69000.0 + i * 10, tid=10 + i))

        snap_mid = registry.get("ohlcv_close")
        assert snap_mid == snap1, (
            f"ohlcv_close changed mid-bar: was {snap1!r}, now {snap_mid!r}. "
            "ohlcv_close must not update between bar closes."
        )


# ---------------------------------------------------------------------------
# Test 4: ohlcv_close updates only at each bar close boundary
# ---------------------------------------------------------------------------

class TestOHLCVCloseOnlyAtBarClose:
    def test_ohlcv_close_updates_only_at_each_bar_close(self):
        """ohlcv_close must step exactly at bar-close boundaries, not between.

        Pattern: 3 bars, 5 ticks each, then 1 boundary-crossing tick.
        Check that ohlcv_close changes exactly at each boundary, stays frozen intra-bar.
        """
        base_ms = 1_735_689_600_000  # exact 5m boundary
        actor, registry = _make_actor(trader_id="TIMING-T4")

        n_bars = 3

        for bar_idx in range(n_bars):
            bar_start_ms = base_ms + bar_idx * _5M_MS

            # Feed 5 ticks mid-bar at diverse prices
            for j in range(5):
                mid_price = 68000.0 + bar_idx * 200 + j * 50
                actor.on_trade_tick(_tick(
                    bar_start_ms + j * 100 + 1,
                    price=mid_price,
                    tid=bar_idx * 10 + j,
                ))

            # Snapshot BEFORE bar close
            before_close = registry.get("ohlcv_close")
            if bar_idx == 0:
                assert before_close is None, (
                    f"bar {bar_idx}: ohlcv_close should be None before first close"
                )

            # The last mid-bar tick's price (this will be bar's close when boundary fires)
            last_mid_price = 68000.0 + bar_idx * 200 + 4 * 50

            # Fire bar close (boundary-crossing tick)
            boundary_ts = base_ms + (bar_idx + 1) * _5M_MS
            actor.on_trade_tick(_tick(boundary_ts, price=68999.0, tid=bar_idx * 10 + 99))

            after_close = registry.get("ohlcv_close")
            assert after_close is not None, f"bar {bar_idx}: ohlcv_close not set after close"
            # The closed bar's last close should be last_mid_price (last tick before boundary)
            assert abs(float(after_close) - last_mid_price) < 1e-9, (
                f"bar {bar_idx}: ohlcv_close={after_close!r} expected {last_mid_price} "
                "(last price before boundary crossing)"
            )
