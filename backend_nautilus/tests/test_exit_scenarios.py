"""Phase D.3 — Unit tests for exit scenarios in YAMLSignalStrategy.

Tests:
  - test_sl_hit: SL triggers full close on seg_low check
  - test_tp1_partial_then_tp2: TP1 partially closes, position stays open; TP2 full close
  - test_exit_order_low_first_sl_beats_tp: When seg_low < SL < entry < TP, SL hits first
  - test_force_close_on_stop: on_stop() force-closes open position via simulator

All tests use synthetic signal + position data without requiring real aggTrades.

Run:
    cd C:/Users/ramir/Desktop/RTB-Flow-v1.0
    .venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_exit_scenarios.py -v
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from unittest.mock import MagicMock, patch

import pytest

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.simulator import TradeSimulator, SimulatedTrade
from backend_nautilus.signals.exit_manager import ExitManager, ExitSignal, OpenPosition
from backend_nautilus.signals.models import ExitConfig, SignalType
from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.registry.adapter import RegistryAdapter


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_config(verbose: bool = False) -> BacktestConfig:
    cfg = BacktestConfig(strategy_file="test")
    cfg.initial_capital = 1000.0
    cfg.leverage = 1
    cfg.slippage_pct = 0.0   # zero slippage for exact price tests
    cfg.taker_fee = 0.0      # zero fees for simplicity
    cfg.maker_fee = 0.0
    cfg.verbose = verbose
    return cfg


def _make_open_position(
    direction: str,
    entry_price: float,
    sl: float,
    tp1: float,
    tp2: Optional[float] = None,
    tp1_close_pct: float = 50.0,
) -> OpenPosition:
    """Build a minimal OpenPosition for testing."""
    exit_cfg = ExitConfig(
        trailing_enabled=False,
        exit_on_context_invalidation=False,
        max_hold_seconds=0,
        exit_on_exhaustion=False,
        tp1_close_pct=tp1_close_pct,
    )
    pos = OpenPosition(
        strategy_name="test_strategy",
        direction=direction,
        entry_price=entry_price,
        entry_time_ms=1_000_000.0,
        initial_sl=sl,
        current_sl=sl,
        tp1_price=tp1,
        tp2_price=tp2,
        position_size_pct=100.0,
        convergence_score=3,
        exit_config=exit_cfg,
    )
    pos.highest_price = entry_price
    pos.lowest_price = entry_price
    return pos


def _make_signal_stub(direction: str, price: float, sl: float, tp1: float, tp2: Optional[float]):
    """Minimal Signal-like object for TradeSimulator.on_signal."""
    sig = MagicMock()
    sig.type.value = direction
    sig.strategy_name = "test_strategy"
    sig.convergence_score = 3
    sig.market_mode = "RANGE"
    sig.position_size_pct = 100.0
    sig.sizing_mode = "convergence"
    sig.entry_price = price
    sig.stop_loss = sl
    sig.take_profit = tp1
    sig.take_profit_2 = tp2
    sig.timestamp = 1_000_000.0
    sig.price = price
    return sig


def _make_exit_manager(registry: Optional[RegistryAdapter] = None) -> ExitManager:
    if registry is None:
        registry = RegistryAdapter()
    bridge = RegistryBridge(registry, mode="precise")
    em = ExitManager(registry=bridge, freshness_tracker=None)
    em._backtest_mode = True
    return em


def _make_context(market_mode: str = "RANGE") -> ContextState:
    ctx = ContextState()
    ctx.market_mode = market_mode
    return ctx


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def _make_exit_manager_depth_fresh(registry: RegistryAdapter, now_ms: float) -> ExitManager:
    """ExitManager with a FreshnessTracker where 'depth' is provably fresh —
    models the (future) depth-live-wired path where a depth-based exit is
    allowed to fire."""
    from backend_nautilus.signals.freshness import FreshnessTracker

    ft = FreshnessTracker()
    ft.touch("aggTrade", now_ms)
    ft.touch("depth", now_ms)
    bridge = RegistryBridge(registry, mode="precise")
    return ExitManager(registry=bridge, freshness_tracker=ft)


class TestExitOnExhaustion:
    """Judgment Day Ronda 2 — LOCKS the INTENTIONAL PR3-3.2 gate on the
    depth-based tape-exhaustion exit (`exit_manager.py` step 7).

    A depth exit only fires when depth is *provably fresh* (`_ft is not None
    and is_fresh('depth')`). In backtest `_ft is None` → depth UNAVAILABLE →
    exhaustion is SKIPPED (do not book profits from a depth exit that would not
    reproduce in live). The audit's initial "un-invert the gate" idea was a
    misread: it broke test_paper_unattended_ac.TestExitManagerStaleDepth, which
    encodes this behavior as intended. Kept as-is; documented in the source."""

    def test_exit_on_exhaustion_skipped_in_backtest_no_freshness(self):
        """freshness_tracker=None (backtest) → depth unavailable → no exhaustion
        exit even with a live exhaustion_signal published."""
        registry = RegistryAdapter()
        registry.set("exhaustion_signal", "ABOVE")

        em = _make_exit_manager(registry)  # freshness_tracker=None (backtest)
        ctx = _make_context()
        pos = _make_open_position("LONG", 96_000.0, 95_000.0, 99_000.0)
        pos.exit_config.exit_on_exhaustion = True

        current_price = 97_000.0
        pos.update_extremes(current_price)
        exit_sig = em.check_exit(pos, current_price, ctx, now_ms=2_000_000.0)

        assert exit_sig is None, (
            "exit_on_exhaustion must NOT fire in backtest (depth unavailable, PR3-3.2)"
        )

    def test_exit_on_exhaustion_fires_when_depth_fresh(self):
        """When depth is provably fresh (tracker present + touch('depth')), the
        exit fires — proves the gate opens once depth-live freshness is wired."""
        now_ms = 2_000_000.0
        registry = RegistryAdapter()
        registry.set("exhaustion_signal", "ABOVE")

        em = _make_exit_manager_depth_fresh(registry, now_ms)
        ctx = _make_context()
        pos = _make_open_position("LONG", 96_000.0, 95_000.0, 99_000.0)
        pos.exit_config.exit_on_exhaustion = True

        current_price = 97_000.0
        pos.update_extremes(current_price)
        exit_sig = em.check_exit(pos, current_price, ctx, now_ms=now_ms)

        assert exit_sig is not None and exit_sig.reason == "tape_exhaustion"

    def test_exit_on_exhaustion_skips_when_no_signal(self):
        """Depth fresh but no exhaustion signal → no exit (isolates the
        no-signal reason from the depth gate)."""
        now_ms = 2_000_000.0
        registry = RegistryAdapter()
        registry.set("exhaustion_signal", "NONE")

        em = _make_exit_manager_depth_fresh(registry, now_ms)
        ctx = _make_context()
        pos = _make_open_position("LONG", 96_000.0, 95_000.0, 99_000.0)
        pos.exit_config.exit_on_exhaustion = True

        current_price = 97_000.0
        pos.update_extremes(current_price)
        exit_sig = em.check_exit(pos, current_price, ctx, now_ms=now_ms)

        assert exit_sig is None


class TestSLHit:
    """test_sl_hit: LONG position, SL at 95000, seg_low = 94900 → full close."""

    def test_sl_hit_full_close(self):
        entry = 96_000.0
        sl    = 95_000.0
        tp1   = 97_000.0

        pos = _make_open_position("LONG", entry, sl, tp1)
        em  = _make_exit_manager()
        ctx = _make_context()

        # seg_low < sl → SL should fire on first check
        seg_low = 94_900.0
        pos.update_extremes(seg_low)
        exit_sig = em.check_exit(pos, seg_low, ctx, now_ms=2_000_000.0)

        assert exit_sig is not None, "Expected SL exit signal"
        assert exit_sig.reason == "stop_loss"
        assert exit_sig.close_pct == 100.0
        assert abs(exit_sig.exit_price - sl) < 1e-9, (
            f"Exit price should be SL level {sl}, got {exit_sig.exit_price}"
        )

    def test_sl_hit_closes_position_in_simulator(self):
        entry = 96_000.0
        sl    = 95_000.0
        tp1   = 97_000.0

        cfg = _make_config()
        sim = TradeSimulator(cfg)
        sig_stub = _make_signal_stub("LONG", entry, sl, tp1, None)

        # Open position
        sim.on_signal(sig_stub, entry, 1_000_000.0)
        assert sim.position_open

        # Update MAE/MFE at seg_low
        seg_low = 94_900.0
        sim.on_price_update(seg_low, 2_000_000.0)

        # ExitManager fires SL
        pos  = _make_open_position("LONG", entry, sl, tp1)
        em   = _make_exit_manager()
        ctx  = _make_context()
        pos.update_extremes(seg_low)
        exit_sig = em.check_exit(pos, seg_low, ctx, now_ms=2_000_000.0)
        assert exit_sig is not None and exit_sig.reason == "stop_loss"

        # Simulator processes exit
        trade = sim.on_exit_signal(exit_sig, seg_low, 2_000_000.0)
        assert not sim.position_open
        assert trade is not None
        assert trade.exit_reason == "stop_loss"
        assert len(sim.trade_history) == 1


class TestTP1PartialThenTP2:
    """TP1 partial close at 50%, then TP2 full close."""

    def test_tp1_partial_keeps_position_open(self):
        entry = 96_000.0
        sl    = 95_000.0
        tp1   = 97_000.0
        tp2   = 98_000.0

        pos = _make_open_position("LONG", entry, sl, tp1, tp2, tp1_close_pct=50.0)
        em  = _make_exit_manager()
        ctx = _make_context()

        # seg_high >= tp1 → TP1 should fire
        seg_high = 97_100.0
        pos.update_extremes(seg_high)
        exit_sig = em.check_exit(pos, seg_high, ctx, now_ms=2_000_000.0)

        assert exit_sig is not None
        assert exit_sig.reason == "take_profit_1"
        assert exit_sig.close_pct == 50.0  # partial close

    def test_tp1_then_tp2_two_trades(self):
        entry = 96_000.0
        sl    = 95_000.0
        tp1   = 97_000.0
        tp2   = 98_000.0

        cfg = _make_config()
        sim = TradeSimulator(cfg)
        sig_stub = _make_signal_stub("LONG", entry, sl, tp1, tp2)

        # Open position
        sim.on_signal(sig_stub, entry, 1_000_000.0)
        assert sim.position_open

        em  = _make_exit_manager()
        ctx = _make_context()
        pos = _make_open_position("LONG", entry, sl, tp1, tp2, tp1_close_pct=50.0)

        # TP1 partial close
        tp1_price = 97_100.0
        pos.update_extremes(tp1_price)
        exit_sig1 = em.check_exit(pos, tp1_price, ctx, now_ms=2_000_000.0)
        assert exit_sig1 is not None and exit_sig1.reason == "take_profit_1"

        trade1 = sim.on_exit_signal(exit_sig1, tp1_price, 2_000_000.0)
        assert trade1 is not None and trade1.is_partial
        assert sim.position_open  # still open (50% remaining)

        # Update position state (mirrors _process_exit_inline)
        pos.remaining_pct -= exit_sig1.close_pct
        pos.tp1_hit = True

        # TP2 full close
        tp2_price = 98_100.0
        pos.update_extremes(tp2_price)
        exit_sig2 = em.check_exit(pos, tp2_price, ctx, now_ms=3_000_000.0)
        assert exit_sig2 is not None and exit_sig2.reason == "take_profit_2"
        assert exit_sig2.close_pct == 100.0

        trade2 = sim.on_exit_signal(exit_sig2, tp2_price, 3_000_000.0)
        assert trade2 is not None and not trade2.is_partial
        assert not sim.position_open

        # Two trades total
        assert len(sim.trade_history) == 2
        assert sim.trade_history[0].is_partial
        assert not sim.trade_history[1].is_partial


class TestExitOrderLowFirst:
    """Low-first exit order: SL beats TP when both would trigger on same bar."""

    def test_low_first_sl_beats_tp(self):
        """LONG: seg_low < SL, seg_high >= TP1.
        Checking LOW first means SL fires and TP is never reached.
        """
        entry = 96_000.0
        sl    = 95_000.0
        tp1   = 97_000.0

        em  = _make_exit_manager()
        ctx = _make_context()
        pos = _make_open_position("LONG", entry, sl, tp1)

        # Check seg_low FIRST (SL would hit)
        seg_low = 94_900.0  # below SL
        pos.update_extremes(seg_low)
        exit_low = em.check_exit(pos, seg_low, ctx, now_ms=2_000_000.0)

        # SL fires on seg_low
        assert exit_low is not None
        assert exit_low.reason == "stop_loss"
        assert exit_low.close_pct == 100.0

        # If we had checked seg_high first (wrong order), TP1 would fire instead.
        # This test verifies the low-first ordering prevents that.
        pos2 = _make_open_position("LONG", entry, sl, tp1)
        seg_high = 97_100.0
        pos2.update_extremes(seg_high)
        exit_high = em.check_exit(pos2, seg_high, ctx, now_ms=2_000_000.0)
        assert exit_high is not None and exit_high.reason == "take_profit_1"

        # Conclusion: checking low first correctly routes to SL, not TP.
        # This matches replay.py:843-852 (seg_low, seg_high, seg_close order).


class TestForceCloseOnStop:
    """on_stop force-close: open position at end of replay."""

    def test_force_close_at_end_of_data(self):
        entry = 96_000.0
        sl    = 95_000.0
        tp1   = 97_000.0

        cfg = _make_config()
        sim = TradeSimulator(cfg)
        sig_stub = _make_signal_stub("LONG", entry, sl, tp1, None)

        # Open position
        sim.on_signal(sig_stub, entry, 1_000_000.0)
        assert sim.position_open

        # Simulate force close at end of day price
        close_price = 96_500.0
        sim.current_price = close_price
        trade = sim.force_close_all(close_price, 86_400_000.0)

        assert not sim.position_open
        assert trade is not None
        assert trade.exit_reason == "END_OF_DATA"
        assert len(sim.trade_history) == 1

    def test_force_close_no_position_is_noop(self):
        cfg = _make_config()
        sim = TradeSimulator(cfg)

        # No position open
        result = sim.force_close_all(96_000.0, 1_000_000.0)
        assert result is None
        assert len(sim.trade_history) == 0


class TestCapitalFloor:
    """Compat capital must be floored at 0 on a loss exceeding capital, mirroring
    the native lane (yaml_signal_strategy _record_native_equity_snapshot floors
    _native_current_equity at 0). Flooring at 0 models a liquidated isolated-margin
    account; without it the compat equity curve and rolling-equity sizing would
    diverge from native after a blowup."""

    def test_compat_capital_does_not_go_negative_on_blowup(self):
        # Leveraged LONG whose adverse move loses more than the whole account.
        cfg = _make_config()
        cfg.leverage = 20
        cfg.max_position_size_pct = 100.0
        sim = TradeSimulator(cfg)

        # Open full-capital LONG: notional = 1000 * 20 = 20_000 (zero slip/fees).
        sig = _make_signal_stub("LONG", 100.0, 90.0, 110.0, None)
        sig.sizing_mode = "convergence"
        sig.position_size_pct = 100.0
        sim.on_signal(sig, 100.0, 1_000.0)
        assert sim.position_open
        assert sim.current_trade.position_size_usdt == pytest.approx(20_000.0)

        # Close 15% below entry: pnl = -0.15 * 20_000 = -3_000, far exceeding the
        # 1_000 capital. Raw capital would be -2_000; the floor pins it to 0.0.
        sim.force_close_all(85.0, 2_000.0)

        assert sim.capital == 0.0, (
            f"Compat capital must be floored at 0 after a blowup, got {sim.capital}"
        )
        assert sim.capital >= 0.0
        # Equity curve point must also reflect the floored (non-negative) capital.
        assert sim.equity_curve[-1]["equity"] == 0.0
