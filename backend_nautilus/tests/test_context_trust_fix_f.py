"""FIX F — context_invalidation must fail-SAFE on an untrustworthy ContextState.

``_check_context_invalidation`` must consult ``ContextState.is_stale()`` /
``is_valid()`` and return ``None`` when the cached 4H regime is stale or invalid,
so a position is never closed on a possibly outdated macro mode. A freshly
evaluated context (carrying evaluated_at/valid_until) still invalidates normally.

Determinism/fidelity: staleness is measured against sim-time (now_ms) — no
wall-clock. Backtest and live evaluate identically.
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
    registry.get.return_value = None
    return ExitManager(registry=registry, freshness_tracker=None)


def _fresh_ctx(mode: str) -> ContextState:
    ctx = ContextState()
    ctx.market_mode = mode
    ctx.evaluated_at = _NOW_MS
    ctx.valid_until = _NOW_MS + _4H_MS
    return ctx


def _make_ctx_position(allowed_market_modes) -> OpenPosition:
    cfg = ExitConfig(
        trailing_enabled=False,
        exit_on_context_invalidation=True,
        exit_on_exhaustion=False,
        max_hold_seconds=0,
    )
    pos = OpenPosition(
        strategy_name="ctx_trust", direction="LONG",
        entry_price=100_000.0, entry_time_ms=_NOW_MS,
        initial_sl=90_000.0, current_sl=90_000.0,
        tp1_price=200_000.0, tp2_price=None,
        exit_config=cfg, allowed_market_modes=list(allowed_market_modes),
    )
    pos.highest_price = pos.entry_price
    pos.lowest_price = pos.entry_price
    return pos


def test_stale_context_does_not_invalidate():
    """A stale ContextState (evaluated far in the past) → no context_invalidation."""
    em = _make_exit_manager()
    pos = _make_ctx_position(["TRENDING_BULLISH", "RANGE"])
    stale = ContextState()
    stale.market_mode = "TRENDING_BEARISH"  # would be OUTSIDE allowed
    stale.evaluated_at = _NOW_MS - (_4H_MS * 10)  # ancient
    stale.valid_until = _NOW_MS - _4H_MS          # long expired
    r = em.check_exit(position=pos, current_price=100_500.0, context=stale, now_ms=_NOW_MS)
    assert r is None, "must NOT close on a stale/outdated 4H regime"


def test_invalid_context_does_not_invalidate():
    """An invalid ContextState (valid_until never set) → no context_invalidation."""
    em = _make_exit_manager()
    pos = _make_ctx_position(["TRENDING_BULLISH", "RANGE"])
    invalid = ContextState()
    invalid.market_mode = "TRENDING_BEARISH"
    invalid.evaluated_at = _NOW_MS      # fresh...
    invalid.valid_until = 0.0           # ...but never validated (is_valid False)
    r = em.check_exit(position=pos, current_price=100_500.0, context=invalid, now_ms=_NOW_MS)
    assert r is None, "must NOT close on a never-validated context"


def test_fresh_valid_context_still_invalidates_outside_allowed():
    """A trustworthy (fresh + valid) context outside allowed set STILL closes."""
    em = _make_exit_manager()
    pos = _make_ctx_position(["TRENDING_BULLISH", "RANGE"])
    r = em.check_exit(position=pos, current_price=100_500.0,
                      context=_fresh_ctx("TRENDING_BEARISH"), now_ms=_NOW_MS)
    assert r is not None
    assert r.reason == "context_invalidation"
