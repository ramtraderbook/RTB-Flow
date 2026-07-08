"""FIX 3 — warmup invariant, pinned with the REAL classifier/evaluator.

The A1 fail-closed guard ``if not mode or mode == "UNKNOWN"`` never fires against
a REAL warmup value: ``MarketModeClassifier`` seeds ``current_mode = RANGE`` and
RETURNS RANGE (not UNKNOWN) during warmup (< 6 4h bars). What actually protects
warmup is ENTRY-GATE SYMMETRY: a position can only be open in a mode the strategy
allows; warmup presents as RANGE (a real mode). This module pins that invariant
with the real ``MarketModeClassifier`` + ``ContextEvaluator`` under insufficient
bar_history (no ``bar_stats_4h_history`` → warmup).
"""
from __future__ import annotations

from unittest.mock import MagicMock

from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.signals.context_evaluator import ContextEvaluator
from backend_nautilus.signals.exit_manager import ExitManager, OpenPosition
from backend_nautilus.signals.market_mode import MarketModeClassifier
from backend_nautilus.signals.models import (
    ExitConfig,
    SignalCondition,
    StopLossConfig,
    Strategy,
)
from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator


_NOW_MS = 1_700_000_000_000.0


def _warmup_context() -> tuple[RegistryBridge, "ContextState"]:
    """Real ContextEvaluator over an EMPTY registry (no bar_stats_4h_history) →
    classifier returns its RANGE seed (warmup)."""
    adapter = RegistryAdapter()
    adapter.set("ohlcv_close", 100_000.0)  # price present, but no 4h bar history
    bridge = RegistryBridge(adapter, mode="precise")
    classifier = MarketModeClassifier(bridge)
    evaluator = ContextEvaluator(bridge, classifier)
    ctx = evaluator.evaluate(_NOW_MS, ContextEvaluator.next_4h_close_ms(_NOW_MS))
    return bridge, ctx


def test_warmup_presents_as_range_not_unknown():
    """The real classifier returns RANGE (a real mode) during warmup — the
    UNKNOWN sentinel the guard checks for never occurs against real state."""
    _, ctx = _warmup_context()
    assert ctx.market_mode == "RANGE"


def test_warmup_range_allowing_position_not_spuriously_closed():
    """A RANGE-allowing strategy's position is NOT closed during warmup (mode is
    RANGE, which is inside its allowed set) — the real invariant."""
    _, ctx = _warmup_context()
    pos = OpenPosition(
        strategy_name="range_ok",
        direction="LONG",
        entry_price=100_000.0,
        entry_time_ms=_NOW_MS,
        initial_sl=90_000.0,
        current_sl=90_000.0,
        tp1_price=200_000.0,
        exit_config=ExitConfig(
            trailing_enabled=False,
            exit_on_context_invalidation=True,
            exit_on_exhaustion=False,
            max_hold_seconds=0,
        ),
        allowed_market_modes=["RANGE"],
    )
    pos.highest_price = pos.entry_price
    pos.lowest_price = pos.entry_price

    em = ExitManager(registry=MagicMock(), freshness_tracker=None)
    em.registry.get.return_value = None
    result = em.check_exit(
        position=pos, current_price=100_500.0, context=ctx, now_ms=_NOW_MS
    )
    assert result is None, "warmup RANGE must not close a RANGE-allowing position"


def test_warmup_range_excluding_strategy_cannot_open():
    """Entry-gate symmetry: a RANGE-EXCLUDING strategy could never OPEN a position
    during warmup — the entry evaluator returns HOLD because RANGE is not in its
    allowed_market_modes. So the exit guard is never even reached for such a
    strategy (the invariant that makes the UNKNOWN guard moot)."""
    bridge, ctx = _warmup_context()
    te = TriggerEvaluator(bridge, freshness_tracker=None)
    te._backtest_mode = True
    te._backtest_mode_str = "precise"

    strategy = Strategy(
        name="range_excluded",
        version="2.0",
        description="",
        direction="LONG",
        required_conditions=[
            SignalCondition(
                module="general",
                indicator="ohlcv_close",
                operator=">",
                value=0.0,
                description="price positive",
            )
        ],
        optional_conditions=None,
        stop_loss=StopLossConfig(type="fixed_pct", value=0.5),
        allowed_market_modes=["TRENDING_BULLISH"],  # excludes RANGE
    )
    result = te.evaluate_strategy(strategy, ctx, _NOW_MS)
    assert result.signal == "HOLD", (
        "a RANGE-excluding strategy must NOT open a position during warmup RANGE"
    )
