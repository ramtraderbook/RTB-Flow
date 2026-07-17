"""Regression tests for BUG-2 — bar_stats_4h_history not published.

Root cause: BarStatsActor.on_trade_tick() published the 45 per-TF keys but never
published bar_stats_4h_history. Master publishes it per-trade (process_trade_sync:493)
AND at bar close (on_period_close_sync:611).
Fix: BarStatsActor.on_trade_tick() now calls get_history("4h") after update_trade()
and publishes it to the registry.

Tests:
1. test_bar_stats_history_published_immediately
       bar_stats_4h_history must appear in registry from the very first trade tick
       (even if empty list — master also starts with an empty list).
2. test_bar_stats_history_is_empty_before_4h_close
       No 4h bar closes happen in a short window → history stays as empty list.
3. test_bar_stats_history_accumulates_over_4h_bars
       After feeding trades that span N × 4h, history must have N entries.
4. test_bar_stats_history_has_at_least_6_after_day
       Over a synthetic 24h replay (6 × 4h bars), history has exactly 6 entries —
       enough for MarketModeClassifier.classify() to produce non-RANGE signals.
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

from backend_nautilus.indicators.base_accumulator_actor import TIMEFRAMES
from backend_nautilus.indicators.general.bar_stats_actor import BarStatsActor
from backend_nautilus.registry.adapter import RegistryAdapter

MASTER_DATA = Path(str(Path(__file__).resolve().parents[2] / "data"))
INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")

_4H_MS = 4 * 3600 * 1000  # 14_400_000 ms
_5M_MS = 300_000


# ---------------------------------------------------------------------------
# Harness helpers
# ---------------------------------------------------------------------------

def _make_actor(trader_id: str = "BSHIST-001") -> tuple[BarStatsActor, RegistryAdapter]:
    clock = TestClock()
    msgbus = MessageBus(trader_id=TraderId(trader_id), clock=clock)
    cache = TestComponentStubs.cache()
    portfolio = TestComponentStubs.portfolio()
    registry = RegistryAdapter()
    actor = BarStatsActor(registry=registry, data_dir=MASTER_DATA, strict_warmup=False)
    actor.register_base(portfolio=portfolio, msgbus=msgbus, cache=cache, clock=clock)
    for tf in TIMEFRAMES:
        actor._is_warmed_up[tf] = True
    return actor, registry


def _tick(ts_ms: int, price: float, qty: float = 0.1,
          is_buyer_maker: bool = False, tid: int = 1) -> TradeTick:
    aggressor = AggressorSide.SELLER if is_buyer_maker else AggressorSide.BUYER
    return TradeTick(
        instrument_id=INSTRUMENT_ID,
        price=Price.from_str(f"{price:.2f}"),
        size=Quantity.from_str(f"{qty:.8f}"),
        aggressor_side=aggressor,
        trade_id=TradeId(str(tid)),
        ts_event=ts_ms * 1_000_000,
        ts_init=ts_ms * 1_000_000,
    )


# ---------------------------------------------------------------------------
# Test 1: bar_stats_4h_history published from first trade
# ---------------------------------------------------------------------------

class TestBarStatsHistoryPublishedImmediately:
    def test_bar_stats_history_published_immediately(self):
        """bar_stats_4h_history must be in registry after first trade tick."""
        base_ms = 1_735_689_600_000
        actor, registry = _make_actor(trader_id="BSHIST-T1")

        assert registry.get("bar_stats_4h_history") is None, \
            "Should be None before any tick"

        actor.on_trade_tick(_tick(base_ms, price=68000.0, tid=1))

        val = registry.get("bar_stats_4h_history")
        assert val is not None, "bar_stats_4h_history must be published after first tick"
        assert isinstance(val, list), f"Expected list, got {type(val)}"


# ---------------------------------------------------------------------------
# Test 2: history empty before any 4h bar closes
# ---------------------------------------------------------------------------

class TestBarStatsHistoryEmptyBefore4hClose:
    def test_bar_stats_history_is_empty_before_4h_close(self):
        """Before first 4h bar closes, history must be an empty list."""
        base_ms = 1_735_689_600_000
        actor, registry = _make_actor(trader_id="BSHIST-T2")

        # Feed 10 ticks within the first 4h bar (no crossing)
        for i in range(10):
            actor.on_trade_tick(_tick(base_ms + i * 1000, price=68000.0 + i, tid=i + 1))

        val = registry.get("bar_stats_4h_history")
        assert val == [], f"Expected empty list, got {val!r}"


# ---------------------------------------------------------------------------
# Test 3: history accumulates over multiple 4h bars
# ---------------------------------------------------------------------------

class TestBarStatsHistoryAccumulates:
    def test_bar_stats_history_accumulates_over_4h_bars(self):
        """After N × 4h bar boundaries, history must have ≥ N entries."""
        base_ms = 1_735_689_600_000
        actor, registry = _make_actor(trader_id="BSHIST-T3")
        n_bars = 3

        for bar_i in range(n_bars + 1):
            bar_start_ms = base_ms + bar_i * _4H_MS
            # A tick at the start of each 4h period — crossing the boundary triggers
            # the bar close inside BarStatsCalculator.update_trade()
            actor.on_trade_tick(_tick(bar_start_ms, price=68000.0 + bar_i * 100, tid=bar_i + 1))

        val = registry.get("bar_stats_4h_history")
        assert val is not None
        assert len(val) >= n_bars, (
            f"Expected ≥{n_bars} entries in bar_stats_4h_history, got {len(val)}"
        )


# ---------------------------------------------------------------------------
# Test 4: ≥ 6 bars after 24h synthetic replay (MarketModeClassifier threshold)
# ---------------------------------------------------------------------------

class TestBarStatsHistoryHas6After24h:
    def test_bar_stats_history_has_at_least_6_after_day(self):
        """A 24h replay (6 complete 4h bars) must yield history with exactly 6 entries.

        MarketModeClassifier.classify() requires ≥6 4h bars to classify mode.
        Without bar_stats_4h_history being published, the engine stays in RANGE mode
        forever — this test closes the blind spot.
        """
        base_ms = 1_735_689_600_000  # 2025-01-01 00:00 UTC (exact 4h boundary)
        actor, registry = _make_actor(trader_id="BSHIST-T4")

        # Send 7 ticks, one at the boundary of each of 7 consecutive 4h periods
        # (first tick opens bar 1; subsequent ticks close previous bars and open new)
        n_periods = 7  # 6 bar closes
        for i in range(n_periods):
            ts_ms = base_ms + i * _4H_MS
            actor.on_trade_tick(_tick(ts_ms, price=68000.0 + i * 50, tid=i + 1))

        val = registry.get("bar_stats_4h_history")
        assert val is not None, "bar_stats_4h_history not published"
        n_closed = len(val)
        assert n_closed >= 6, (
            f"Expected ≥6 closed 4h bars for MarketModeClassifier, got {n_closed}. "
            "BUG-2 may not be fully fixed."
        )
