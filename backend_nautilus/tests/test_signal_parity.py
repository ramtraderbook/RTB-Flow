"""Unit tests for YAMLSignalStrategy — Phase D.1.

Tests:
  1. test_wall_clock_not_used          — time.time raises → no crash (FR-SS-1)
  2. test_5m_bar_triggers_evaluate     — on_bar(5min) calls _evaluate (FR-SS-CADENCE)
  3. test_tick_does_not_trigger_evaluate — on_trade_tick does NOT call _evaluate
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
    _5M_STEP,
    _5M_AGG,
    _4H_STEP,
    _4H_AGG,
)

# ── Helpers ───────────────────────────────────────────────────────────────────

MASTER_DIR = str(Path(__file__).resolve().parents[2] / "backend" / "signals" / "strategies")


def _make_wired_strategy(
    strategies_dir: str = MASTER_DIR,
    backtest_mode: str = "precise",
    extra_strategies: Optional[dict] = None,
) -> YAMLSignalStrategy:
    """Build a YAMLSignalStrategy with sub-components wired manually (no Nautilus kernel)."""
    from nautilus_trader.model.data import BarType, BarSpecification
    from nautilus_trader.model.identifiers import InstrumentId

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

    # Wire bar types (normally set in on_start)
    from nautilus_trader.model.enums import BarAggregation, PriceType
    instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    strat._bar_type_5m = BarType(instrument_id, BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST))
    strat._bar_type_4h = BarType(instrument_id, BarSpecification(_4H_STEP, _4H_AGG, PriceType.LAST))

    return strat


def _make_5m_bar(ts_event_ns: int, price: float = 50000.0) -> object:
    """Create a 5-min Bar at ts_event_ns for routing to on_bar."""
    from nautilus_trader.model.data import Bar, BarType, BarSpecification
    from nautilus_trader.model.enums import BarAggregation, PriceType
    from nautilus_trader.model.identifiers import InstrumentId
    from nautilus_trader.model.objects import Price, Quantity

    instrument_id = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    spec = BarSpecification(_5M_STEP, _5M_AGG, PriceType.LAST)
    bar_type = BarType(instrument_id, spec)
    p = Price.from_str(f"{price:.2f}")
    q = Quantity.from_str("1.0")
    return Bar(
        bar_type=bar_type,
        open=p, high=p, low=p, close=p,
        volume=q,
        ts_event=ts_event_ns,
        ts_init=ts_event_ns,
    )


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


# ── Test 2: 5min bar triggers evaluate ───────────────────────────────────────

def test_5m_bar_triggers_evaluate():
    """Spec FR-SS-CADENCE: on_bar(5min) calls _evaluate when ohlcv_close is set."""
    strat = _make_wired_strategy()
    strat._bridge._adapter.set("ohlcv_close", 50000.0)

    evaluate_calls = []
    original_evaluate = strat._evaluate

    def mock_evaluate(now_ms: float) -> None:
        evaluate_calls.append(now_ms)
        original_evaluate(now_ms)

    strat._evaluate = mock_evaluate

    # Deliver a 5min bar — should trigger _evaluate
    bar_ns = 1_700_000_300_000_000_000  # arbitrary 5-min boundary in ns
    strat.on_bar(_make_5m_bar(bar_ns))

    assert len(evaluate_calls) == 1, (
        f"Expected 1 evaluate call from on_bar(5min), got {len(evaluate_calls)}"
    )
    # now_ms passed to _evaluate must equal bar.ts_event // 1_000_000
    assert evaluate_calls[0] == bar_ns // 1_000_000, (
        f"Expected eval at {bar_ns // 1_000_000}, got {evaluate_calls[0]}"
    )


# ── Test 3: on_trade_tick does NOT trigger evaluate ───────────────────────────

def test_tick_does_not_trigger_evaluate():
    """Spec FR-SS-CADENCE: on_trade_tick must NOT call _evaluate (eval is in on_bar)."""
    strat = _make_wired_strategy()
    strat._bridge._adapter.set("ohlcv_close", 50000.0)
    assert strat._freshness_tracker is None

    evaluate_calls = []
    strat._evaluate = lambda now_ms: evaluate_calls.append(now_ms)

    # Send multiple ticks — none should trigger _evaluate
    base_ns = 1_700_000_000_000_000_000
    for offset_s in range(10):
        strat.on_trade_tick(_make_trade_tick(base_ns + offset_s * 1_000_000_000))

    assert len(evaluate_calls) == 0, (
        f"on_trade_tick must NOT call _evaluate; got {len(evaluate_calls)} call(s)"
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


def test_5m_bar_without_ohlcv_close_skips_evaluate():
    """Spec FR-SS-CADENCE: on_bar(5min) skips _evaluate if ohlcv_close is not set (startup guard)."""
    strat = _make_wired_strategy()
    # ohlcv_close NOT set in registry

    evaluate_calls = []
    strat._evaluate = lambda now_ms: evaluate_calls.append(now_ms)

    bar_ns = 1_700_000_300_000_000_000
    strat.on_bar(_make_5m_bar(bar_ns))

    assert len(evaluate_calls) == 0, (
        "on_bar(5min) must not call _evaluate when ohlcv_close is absent"
    )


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
