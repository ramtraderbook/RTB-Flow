"""A1 — context_invalidation macro safety net (regime-flip close).

Regression tests for the LOTE B fix: `exit_config.context_invalidation: true`
used to be a NO-OP because the exit-side permission was computed with ALL four
market modes (context_evaluator._DEFAULT_ALLOWED_MODES). It now closes a position
when the current 4H market_mode is a REAL mode outside the STRATEGY's own
`allowed_market_modes` (persisted on the position at entry).

Behavioral contract verified here:
  - LONG opened by a [TRENDING_BULLISH, RANGE] strategy + context_invalidation
    → CLOSES on a flip to TRENDING_BEARISH (ExitSignal reason=context_invalidation).
  - Same position, mode stays TRENDING_BULLISH → NOT closed.
  - Mode = UNKNOWN (warmup, unclassified) → NOT closed (fail-closed on warmup).
  - Strategy with no allowed_market_modes restriction (empty set) → NOT closed on
    any mode (nothing to invalidate against).

Determinism/fidelity: ExitManager reads only the passed ContextState + sim-time
(now_ms) — no wall-clock. Backtest and live evaluate identically.
"""
from __future__ import annotations

from unittest.mock import MagicMock

from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.exit_manager import ExitManager, OpenPosition
from backend_nautilus.signals.models import ExitConfig


_NOW_MS = 1_700_000_000_000.0


def _make_exit_manager() -> ExitManager:
    registry = MagicMock()
    registry.get.return_value = None  # no exhaustion signal
    return ExitManager(registry=registry, freshness_tracker=None)


def _make_long_position(allowed_market_modes) -> OpenPosition:
    """LONG position with context_invalidation enabled and SL/TP far away so the
    ONLY exit that can fire is context_invalidation."""
    cfg = ExitConfig(
        trailing_enabled=False,
        exit_on_context_invalidation=True,
        exit_on_exhaustion=False,
        max_hold_seconds=0,
    )
    pos = OpenPosition(
        strategy_name="ctx_test",
        direction="LONG",
        entry_price=100_000.0,
        entry_time_ms=_NOW_MS,
        initial_sl=90_000.0,     # far below → never hit at 100_500
        current_sl=90_000.0,
        tp1_price=200_000.0,     # far above → never hit
        tp2_price=None,
        position_size_pct=100.0,
        exit_config=cfg,
        allowed_market_modes=list(allowed_market_modes),
    )
    pos.highest_price = pos.entry_price
    pos.lowest_price = pos.entry_price
    return pos


def _make_short_position(allowed_market_modes) -> OpenPosition:
    """SHORT position with context_invalidation enabled and SL/TP far away so the
    ONLY exit that can fire is context_invalidation."""
    cfg = ExitConfig(
        trailing_enabled=False,
        exit_on_context_invalidation=True,
        exit_on_exhaustion=False,
        max_hold_seconds=0,
    )
    pos = OpenPosition(
        strategy_name="ctx_test_short",
        direction="SHORT",
        entry_price=100_000.0,
        entry_time_ms=_NOW_MS,
        initial_sl=110_000.0,    # far above → never hit at 99_500
        current_sl=110_000.0,
        tp1_price=50_000.0,      # far below → never hit
        tp2_price=None,
        position_size_pct=100.0,
        exit_config=cfg,
        allowed_market_modes=list(allowed_market_modes),
    )
    pos.highest_price = pos.entry_price
    pos.lowest_price = pos.entry_price
    return pos


def _ctx(mode: str) -> ContextState:
    # A REAL evaluated context always carries evaluated_at/valid_until (see
    # context_evaluator.evaluate). Set them so the FIX F trust guard sees a
    # FRESH + VALID regime — otherwise a bare ContextState (valid_until=0) is
    # treated as untrustworthy and context_invalidation fails-safe to None.
    ctx = ContextState()
    ctx.market_mode = mode
    ctx.evaluated_at = _NOW_MS
    ctx.valid_until = _NOW_MS + 4 * 3600 * 1000
    return ctx


def test_regime_flip_outside_allowed_closes_position():
    """LONG allowed only in [TRENDING_BULLISH, RANGE] → closes on TRENDING_BEARISH."""
    em = _make_exit_manager()
    pos = _make_long_position(["TRENDING_BULLISH", "RANGE"])

    result = em.check_exit(
        position=pos,
        current_price=100_500.0,
        context=_ctx("TRENDING_BEARISH"),
        now_ms=_NOW_MS,
    )

    assert result is not None, "regime flip outside allowed set must close the position"
    assert result.reason == "context_invalidation", (
        f"expected context_invalidation, got {result.reason}"
    )
    assert result.close_pct == 100.0


def test_mode_inside_allowed_does_not_close():
    """Same position, mode stays TRENDING_BULLISH (in allowed set) → NOT closed."""
    em = _make_exit_manager()
    pos = _make_long_position(["TRENDING_BULLISH", "RANGE"])

    result = em.check_exit(
        position=pos,
        current_price=100_500.0,
        context=_ctx("TRENDING_BULLISH"),
        now_ms=_NOW_MS,
    )

    assert result is None, "mode inside allowed set must NOT trigger context_invalidation"


def test_unknown_mode_warmup_does_not_close():
    """UNKNOWN market_mode (warmup, unclassified) → NOT closed (fail-closed)."""
    em = _make_exit_manager()
    pos = _make_long_position(["TRENDING_BULLISH", "RANGE"])

    result = em.check_exit(
        position=pos,
        current_price=100_500.0,
        context=_ctx("UNKNOWN"),
        now_ms=_NOW_MS,
    )

    assert result is None, "UNKNOWN mode must NOT close (mode not yet classified)"


def test_no_restriction_never_closes_on_mode():
    """Strategy with empty allowed_market_modes → never invalidated on any mode."""
    em = _make_exit_manager()
    pos = _make_long_position([])  # no restriction

    for mode in ("TRENDING_BEARISH", "TRENDING_BULLISH", "RANGE", "TRANSITION", "UNKNOWN"):
        result = em.check_exit(
            position=pos,
            current_price=100_500.0,
            context=_ctx(mode),
            now_ms=_NOW_MS,
        )
        assert result is None, (
            f"empty allowed_market_modes must never close on mode={mode}"
        )


def test_all_four_modes_allowed_never_closes():
    """A strategy that allows all four modes behaves like 'no restriction'."""
    em = _make_exit_manager()
    pos = _make_long_position(
        ["TRENDING_BULLISH", "TRENDING_BEARISH", "RANGE", "TRANSITION"]
    )
    for mode in ("TRENDING_BEARISH", "TRENDING_BULLISH", "RANGE", "TRANSITION"):
        result = em.check_exit(
            position=pos,
            current_price=100_500.0,
            context=_ctx(mode),
            now_ms=_NOW_MS,
        )
        assert result is None, f"all-modes-allowed must not close on real mode={mode}"


def test_short_regime_flip_outside_allowed_closes_position():
    """FIX 6c: the impl is direction-agnostic — pin it for SHORT. SHORT allowed
    only in [TRENDING_BEARISH, RANGE] → closes on a flip to TRENDING_BULLISH."""
    em = _make_exit_manager()
    pos = _make_short_position(["TRENDING_BEARISH", "RANGE"])

    result = em.check_exit(
        position=pos,
        current_price=99_500.0,
        context=_ctx("TRENDING_BULLISH"),
        now_ms=_NOW_MS,
    )
    assert result is not None, "SHORT: regime flip outside allowed set must close"
    assert result.reason == "context_invalidation"
    assert result.close_pct == 100.0


def test_short_mode_inside_allowed_does_not_close():
    """FIX 6c: SHORT position, mode inside allowed set → NOT closed."""
    em = _make_exit_manager()
    pos = _make_short_position(["TRENDING_BEARISH", "RANGE"])

    result = em.check_exit(
        position=pos,
        current_price=99_500.0,
        context=_ctx("TRENDING_BEARISH"),
        now_ms=_NOW_MS,
    )
    assert result is None, "SHORT: mode inside allowed set must NOT close"


def test_from_signal_persists_allowed_market_modes():
    """OpenPosition.from_signal copies the strategy's allowed_market_modes."""
    from backend_nautilus.signals.models import Signal, SignalType

    sig = Signal(
        type=SignalType.LONG,
        strategy_name="s",
        timestamp=_NOW_MS,
        price=100_000.0,
        entry_price=100_000.0,
        stop_loss=99_000.0,
        take_profit=101_000.0,
    )
    pos = OpenPosition.from_signal(
        sig, ExitConfig(), allowed_market_modes=["RANGE"]
    )
    assert pos.allowed_market_modes == ["RANGE"]

    # None/omitted → empty (no restriction)
    pos_none = OpenPosition.from_signal(sig, ExitConfig())
    assert pos_none.allowed_market_modes == []
