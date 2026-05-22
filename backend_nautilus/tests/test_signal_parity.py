"""Unit tests for YAMLSignalStrategy — Phase D.1.

Tests:
  1. test_wall_clock_not_used          — time.time raises → no crash (FR-SS-1)
  2. test_throttle_suppresses_within_5s — second tick within <5s → _evaluate not called
  3. test_throttle_fires_at_boundary    — tick exactly at 5s boundary → _evaluate fires
  4. test_daily_reset_at_utc_midnight   — crossing midnight resets _daily_count (FR-SS-4)
  5. test_depth_strategy_raises_in_precise — depth module → BacktestInvalidStrategyError (FR-TE-1)
  6. test_4h_bar_triggers_context_refresh — on_bar 4H calls _update_context (FR-SS-2)

These tests bypass the Nautilus lifecycle (no kernel required):
  - YAMLSignalStrategy._on_start() is not called.
  - Sub-components are wired manually in fixtures.
  - Internal methods (_evaluate, _maybe_daily_reset, etc.) are called directly.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Optional
from unittest.mock import MagicMock, patch

import pytest

from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.signals.context_evaluator import ContextEvaluator
from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.market_mode import MarketModeClassifier
from backend_nautilus.signals.models import (
    BacktestInvalidStrategyError,
    ExitConfig,
    OptionalConditionsConfig,
    PositionSizeConfig,
    SignalCondition,
    SignalType,
    Strategy as SignalStrategy,
)
from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
    _EVAL_THROTTLE_MS,
)

# ── Helpers ───────────────────────────────────────────────────────────────────

MASTER_DIR = "C:/Users/ramir/Desktop/RTB-Flow-v1.0/backend/signals/strategies"


def _make_wired_strategy(
    strategies_dir: str = MASTER_DIR,
    backtest_mode: str = "precise",
    extra_strategies: Optional[dict] = None,
) -> YAMLSignalStrategy:
    """Build a YAMLSignalStrategy with sub-components wired manually (no Nautilus kernel)."""
    adapter = RegistryAdapter()
    config = YAMLSignalStrategyConfig(
        strategies_dir=strategies_dir,
        registry=adapter,
        backtest_mode=backtest_mode,
    )
    strat = YAMLSignalStrategy(config)

    # Wire sub-components (normally done in on_start)
    strat._bridge = RegistryBridge(adapter, mode=backtest_mode)

    mm = MarketModeClassifier(strat._bridge)
    mm._backtest_mode = True
    strat._market_mode = mm

    ce = ContextEvaluator(strat._bridge, mm)
    ce._backtest_mode = True
    strat._context_evaluator = ce

    te = TriggerEvaluator(strat._bridge, freshness_tracker=None)
    te._backtest_mode = True
    te._backtest_mode_str = backtest_mode
    strat._trigger_evaluator = te

    # Load real strategies from disk
    from backend_nautilus.signals.strategy_loader import load_strategies
    strat._strategies = load_strategies(strategies_dir)

    # Inject additional test strategies (depth-only, etc.)
    if extra_strategies:
        strat._strategies.update(extra_strategies)

    return strat


def _make_valid_context(now_ms: float) -> ContextState:
    """Return a valid ContextState for now_ms."""
    ctx = ContextState()
    ctx.evaluated_at = now_ms
    ctx.valid_until = now_ms + 4 * 3600 * 1000  # valid for 4h
    ctx.market_mode = "RANGE"
    ctx.long_context_allowed = True
    ctx.short_context_allowed = True
    return ctx


def _make_depth_strategy() -> SignalStrategy:
    """Build a minimal strategy with a depth-module condition."""
    cond = SignalCondition(
        module="depth",
        indicator="spoofing_detected",
        operator="==",
        value=True,
        description="spoofing test",
    )
    return SignalStrategy(
        name="test_depth_strategy",
        version="1.0",
        description="depth only",
        direction="LONG",
        enabled=True,
        required_conditions=[cond],
        optional_conditions=None,
        position_size=PositionSizeConfig(),
        allowed_market_modes=["RANGE", "TRENDING_BULLISH", "TRENDING_BEARISH", "TRANSITION"],
        cooldown_seconds=0,
        max_daily_trades=100,
        exit_config=ExitConfig(),
    )


# ── Test 1: Wall-clock not used ───────────────────────────────────────────────

def test_wall_clock_not_used():
    """Spec FR-SS-1: time.time() must never be called in the trade tick path."""
    strat = _make_wired_strategy()

    # Inject a valid price + context so evaluation doesn't short-circuit
    strat._bridge._adapter.set("ohlcv_close", 50000.0)
    now_ms: float = 1_000_000.0  # arbitrary sim-time
    strat._context = _make_valid_context(now_ms)

    def _raise(*args, **kwargs):
        raise AssertionError("time.time() was called — wall-clock leak!")

    with patch("time.time", side_effect=_raise):
        # Should not raise — no wall-clock in this path
        strat.on_trade_tick(_make_trade_tick(now_ms))


# ── Test 2: Throttle suppresses within 5s ────────────────────────────────────

def test_throttle_suppresses_within_5s():
    """Spec FR-SS-1: second tick within <5s window skips _evaluate."""
    strat = _make_wired_strategy()
    strat._bridge._adapter.set("ohlcv_close", 50000.0)

    base_ns = 1_700_000_000_000_000_000  # some reference ns timestamp
    evaluate_calls = []

    original_evaluate = strat._evaluate

    def mock_evaluate(now_ms: float) -> None:
        evaluate_calls.append(now_ms)
        original_evaluate(now_ms)

    strat._evaluate = mock_evaluate

    # Tick 1 — fires evaluate
    strat.on_trade_tick(_make_trade_tick(base_ns))
    # Tick 2 — 1s later (< 5s threshold) — should be suppressed
    strat.on_trade_tick(_make_trade_tick(base_ns + 1_000_000_000))  # +1s in ns

    assert len(evaluate_calls) == 1, (
        f"Expected 1 evaluate call, got {len(evaluate_calls)}: {evaluate_calls}"
    )


# ── Test 3: Throttle fires at 5s boundary ────────────────────────────────────

def test_throttle_fires_at_boundary():
    """Spec FR-SS-1: tick at exactly 5000ms since last eval fires _evaluate."""
    strat = _make_wired_strategy()
    strat._bridge._adapter.set("ohlcv_close", 50000.0)

    base_ns = 1_700_000_000_000_000_000
    evaluate_calls = []

    original_evaluate = strat._evaluate

    def mock_evaluate(now_ms: float) -> None:
        evaluate_calls.append(now_ms)
        original_evaluate(now_ms)

    strat._evaluate = mock_evaluate

    # Tick 1
    strat.on_trade_tick(_make_trade_tick(base_ns))
    assert len(evaluate_calls) == 1

    # Tick 2 — exactly 5000ms later (5_000_000_000 ns)
    strat.on_trade_tick(_make_trade_tick(base_ns + 5_000_000_000))
    assert len(evaluate_calls) == 2, (
        f"Expected 2 evaluate calls at boundary, got {len(evaluate_calls)}"
    )


# ── Test 4: Daily reset at UTC midnight ──────────────────────────────────────

def test_daily_reset_at_utc_midnight():
    """Spec FR-SS-4: _daily_count resets when crossing UTC midnight."""
    strat = _make_wired_strategy()

    # Seed a count for some strategy
    strat._daily_count["some_strategy"] = 5

    # Just before midnight: 2025-03-15 23:59:59 UTC → ms
    # day_index = ms // 86_400_000
    # 2025-03-15 00:00:00 UTC = 1742083200000 ms → day_index = 20163
    day_15_end_ms = (20163 * 86_400_000) + 86_399_999  # last ms of day 15

    # Initialize the strategy at end of day 15
    strat._maybe_daily_reset(float(day_15_end_ms))
    assert strat._daily_count.get("some_strategy") == 5  # no reset yet

    # Cross midnight: day 16 = day_index 20164
    day_16_start_ms = 20164 * 86_400_000

    strat._maybe_daily_reset(float(day_16_start_ms))
    assert strat._daily_count.get("some_strategy", 0) == 0, (
        "daily_count should be 0 after midnight crossing"
    )


def test_no_reset_mid_day():
    """Spec FR-SS-4: no reset when same UTC day."""
    strat = _make_wired_strategy()
    strat._daily_count["x"] = 3

    day_ms = 20163 * 86_400_000
    strat._maybe_daily_reset(float(day_ms))          # init
    strat._maybe_daily_reset(float(day_ms + 3600_000))  # +1h same day

    assert strat._daily_count.get("x") == 3, "no reset within same day"


# ── Test 5: Depth strategy raises in precise ─────────────────────────────────

def test_depth_strategy_raises_in_precise():
    """Spec FR-TE-1: depth module condition raises BacktestInvalidStrategyError in precise."""
    depth_strat = _make_depth_strategy()
    strat = _make_wired_strategy(extra_strategies={"test_depth_strategy": depth_strat})

    # Set a valid context + price
    now_ms = 1_000_000.0
    strat._context = _make_valid_context(now_ms)
    strat._bridge._adapter.set("ohlcv_close", 50000.0)

    with pytest.raises(BacktestInvalidStrategyError):
        strat._evaluate(now_ms)


# ── Test 6: 4H bar triggers context refresh ──────────────────────────────────

def test_4h_bar_triggers_context_refresh():
    """Spec FR-SS-2: on_bar for 4H calls _update_context."""
    from nautilus_trader.model.data import Bar, BarType, BarSpecification
    from nautilus_trader.model.enums import BarAggregation, PriceType
    from nautilus_trader.model.identifiers import InstrumentId
    from nautilus_trader.model.objects import Price, Quantity

    strat = _make_wired_strategy()

    # Wire the bar_type_4h (normally set in on_start)
    instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    spec_4h = BarSpecification(4, BarAggregation.HOUR, PriceType.LAST)
    strat._bar_type_4h = BarType(instrument_id, spec_4h)

    context_updates = []
    original_update = strat._update_context

    def mock_update(now_ms: float) -> None:
        context_updates.append(now_ms)
        original_update(now_ms)

    strat._update_context = mock_update

    # Build a 4H bar
    bar = Bar(
        bar_type=strat._bar_type_4h,
        open=Price.from_str("50000.0"),
        high=Price.from_str("51000.0"),
        low=Price.from_str("49000.0"),
        close=Price.from_str("50500.0"),
        volume=Quantity.from_str("100.0"),
        ts_event=1_700_000_000_000_000_000,
        ts_init=1_700_000_000_000_000_000,
    )

    strat.on_bar(bar)

    assert len(context_updates) == 1, (
        f"Expected 1 context update on 4H bar, got {len(context_updates)}"
    )


def test_non_4h_bar_skips_context_refresh():
    """Spec FR-SS-2: non-4H bar does NOT refresh context."""
    from nautilus_trader.model.data import Bar, BarType, BarSpecification
    from nautilus_trader.model.enums import BarAggregation, PriceType
    from nautilus_trader.model.identifiers import InstrumentId
    from nautilus_trader.model.objects import Price, Quantity

    strat = _make_wired_strategy()

    instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    spec_4h = BarSpecification(4, BarAggregation.HOUR, PriceType.LAST)
    strat._bar_type_4h = BarType(instrument_id, spec_4h)

    context_updates = []
    strat._update_context = lambda now_ms: context_updates.append(now_ms)

    # Build a 5m bar (NOT 4H)
    spec_5m = BarSpecification(5, BarAggregation.MINUTE, PriceType.LAST)
    bar_type_5m = BarType(instrument_id, spec_5m)
    bar = Bar(
        bar_type=bar_type_5m,
        open=Price.from_str("50000.0"),
        high=Price.from_str("51000.0"),
        low=Price.from_str("49000.0"),
        close=Price.from_str("50500.0"),
        volume=Quantity.from_str("100.0"),
        ts_event=1_700_000_000_000_000_000,
        ts_init=1_700_000_000_000_000_000,
    )

    strat.on_bar(bar)

    assert len(context_updates) == 0, "5m bar must NOT trigger context refresh"


# ── Trade tick helper ─────────────────────────────────────────────────────────

def _make_trade_tick(ts_event_ns: int, price: float = 50000.0) -> object:
    """Create a minimal TradeTick-like object for unit testing.

    Used in tests that call on_trade_tick directly (no Nautilus kernel).
    Only ts_event is required — price is never read from tick in strategy.
    """
    from nautilus_trader.model.data import TradeTick
    from nautilus_trader.model.identifiers import InstrumentId, TradeId
    from nautilus_trader.model.enums import AggressorSide
    from nautilus_trader.model.objects import Price, Quantity

    return TradeTick(
        instrument_id=InstrumentId.from_str("BTCUSDT-PERP.BINANCE"),
        price=Price.from_str(str(price)),
        size=Quantity.from_str("0.001"),
        aggressor_side=AggressorSide.BUYER,
        trade_id=TradeId(str(ts_event_ns)),
        ts_event=ts_event_ns,
        ts_init=ts_event_ns,
    )
