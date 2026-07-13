"""FIX G — exit-reason label parity for a trailing-RAISED stop.

A stop the trailing logic MOVED, when hit at step 1 of ``ExitManager.check_exit``,
must be labeled ``reason="trailing_stop"`` (matching the step-4 trailing branch and
the native bracket breach-exit), NOT ``stop_loss``. Otherwise per-reason WR
breakdowns diverge between the two lanes for the same economic event. Label-only:
exit_price/close_pct/pnl are unchanged.

Determinism/fidelity: ExitManager reads only the passed ContextState + sim-time
(now_ms) — no wall-clock.
"""
from __future__ import annotations

from unittest.mock import MagicMock

from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.exit_manager import ExitManager, OpenPosition
from backend_nautilus.signals.models import ExitConfig


_NOW_MS = 1_700_000_000_000.0
_4H_MS = 4 * 3600 * 1000


def _make_exit_manager() -> ExitManager:
    registry = MagicMock()
    registry.get.return_value = None  # no exhaustion signal
    return ExitManager(registry=registry, freshness_tracker=None)


def _fresh_ctx(mode: str) -> ContextState:
    ctx = ContextState()
    ctx.market_mode = mode
    ctx.evaluated_at = _NOW_MS
    ctx.valid_until = _NOW_MS + _4H_MS
    return ctx


def _make_trailing_long() -> OpenPosition:
    cfg = ExitConfig(
        trailing_enabled=True,
        trailing_type="breakeven",
        trailing_activation_rr=1.0,
        exit_on_context_invalidation=False,
        exit_on_exhaustion=False,
        max_hold_seconds=0,
    )
    pos = OpenPosition(
        strategy_name="trail_test",
        direction="LONG",
        entry_price=100_000.0,
        entry_time_ms=_NOW_MS,
        initial_sl=90_000.0,   # risk R = 10_000
        current_sl=90_000.0,
        tp1_price=500_000.0,   # far above → never hit
        tp2_price=None,
        position_size_pct=100.0,
        exit_config=cfg,
    )
    pos.highest_price = pos.entry_price
    pos.lowest_price = pos.entry_price
    return pos


def test_trailing_raised_sl_hit_labeled_trailing_stop_at_step1():
    """A breakeven-raised SL, when later hit, books as trailing_stop (not stop_loss)."""
    em = _make_exit_manager()
    pos = _make_trailing_long()
    ctx = _fresh_ctx("TRENDING_BULLISH")

    # Call 1: price at RR=1 → activates trailing, breakeven moves current_sl to entry.
    r1 = em.check_exit(position=pos, current_price=110_000.0, context=ctx, now_ms=_NOW_MS)
    assert r1 is None, "no exit should fire while price is above the raised SL"
    assert pos.trailing_activated is True
    assert pos.current_sl == pos.entry_price  # breakeven moved SL up from initial_sl
    assert pos.current_sl != pos.initial_sl

    # Call 2: price drops to the raised SL → step 1 catches it.
    r2 = em.check_exit(position=pos, current_price=100_000.0, context=ctx, now_ms=_NOW_MS + 1000)
    assert r2 is not None, "SL hit must produce an exit"
    assert r2.reason == "trailing_stop", (
        f"a trailing-raised SL must label trailing_stop, got {r2.reason}"
    )
    assert r2.exit_price == pos.current_sl
    assert r2.close_pct == 100.0


def test_non_trailing_sl_hit_still_labeled_stop_loss():
    """A genuine initial-SL hit (trailing never moved it) stays stop_loss."""
    em = _make_exit_manager()
    cfg = ExitConfig(trailing_enabled=False, exit_on_context_invalidation=False,
                     exit_on_exhaustion=False, max_hold_seconds=0)
    pos = OpenPosition(
        strategy_name="sl_test", direction="LONG",
        entry_price=100_000.0, entry_time_ms=_NOW_MS,
        initial_sl=99_000.0, current_sl=99_000.0,
        tp1_price=500_000.0, tp2_price=None, exit_config=cfg,
    )
    pos.highest_price = pos.entry_price
    pos.lowest_price = pos.entry_price
    r = em.check_exit(position=pos, current_price=99_000.0,
                      context=_fresh_ctx("TRENDING_BULLISH"), now_ms=_NOW_MS)
    assert r is not None
    assert r.reason == "stop_loss", f"initial SL must stay stop_loss, got {r.reason}"
