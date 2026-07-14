"""Group D fast-follow — max_hold_time must fire even under a stale aggTrade stream.

In live-native the ExitManager is the ONLY exit mechanism. The step-0 freshness gate
early-returns when aggTrade is stale (price-based exits are untrustworthy), but MAX
HOLD TIME (step 6) is purely TIME-based and needs no fresh price. Without evaluating it
under the stale branch, a stale stream (e.g. a WS reconnect) could trap a live position
open past its max_hold. This locks the fix.

FIDELITY: in backtest ExitManager is always constructed with freshness_tracker=None,
so `_price_fresh = (_ft is None or ...)` is True → the stale branch is NEVER taken in
backtest. These tests are LIVE-path only and do not alter backtest determinism.

Run:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
        -m pytest backend_nautilus/tests/test_max_hold_under_stale.py -v
"""
from __future__ import annotations

from typing import Optional

from backend_nautilus.signals.exit_manager import ExitManager, OpenPosition
from backend_nautilus.signals.models import ExitConfig
from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.registry.adapter import RegistryAdapter


# ---------------------------------------------------------------------------
# Fakes / helpers
# ---------------------------------------------------------------------------

class _StaleAggTradeTracker:
    """FreshnessTracker double: aggTrade is stale, everything else stale too."""

    def is_fresh(self, source: str, now_ms: float) -> bool:  # noqa: ARG002
        return False


class _FreshAggTradeTracker:
    """FreshnessTracker double: aggTrade fresh, depth stale (live-normal)."""

    def is_fresh(self, source: str, now_ms: float) -> bool:  # noqa: ARG002
        return source == "aggTrade"


def _make_position(
    *,
    entry_time_ms: float,
    max_hold_seconds: int,
    allowed_market_modes: Optional[list] = None,
    context_invalidation: bool = True,
) -> OpenPosition:
    cfg = ExitConfig(
        trailing_enabled=False,
        exit_on_context_invalidation=context_invalidation,
        max_hold_seconds=max_hold_seconds,
        exit_on_exhaustion=False,
    )
    pos = OpenPosition(
        strategy_name="stale_test",
        direction="LONG",
        entry_price=100_000.0,
        entry_time_ms=entry_time_ms,
        initial_sl=99_000.0,
        current_sl=99_000.0,
        tp1_price=102_000.0,
        tp2_price=None,
        position_size_pct=100.0,
        convergence_score=3,
        exit_config=cfg,
        allowed_market_modes=list(allowed_market_modes) if allowed_market_modes else [],
    )
    pos.highest_price = 100_000.0
    pos.lowest_price = 100_000.0
    return pos


def _make_em(freshness_tracker) -> ExitManager:
    bridge = RegistryBridge(RegistryAdapter(), mode="precise")
    return ExitManager(registry=bridge, freshness_tracker=freshness_tracker)


def _ctx(market_mode: str = "RANGE", *, now_ms: Optional[float] = None) -> ContextState:
    """Build a ContextState double.

    When ``now_ms`` is supplied the state is stamped as a FRESHLY-EVALUATED,
    still-VALID 4H context (evaluated_at=now_ms, valid_until in the future) —
    exactly what ``context_evaluator.evaluate`` always produces in live. This is
    required to exercise ``exit_on_context_invalidation``: the ExitManager FIX F
    trust guard (``is_stale``/``is_valid``) deliberately refuses to close a
    position on an UNVERIFIABLE regime, so a bare, never-evaluated ContextState
    (evaluated_at=0, valid_until=0) is treated as untrustworthy and never
    invalidates — that is a capital-safety feature, not a bug. Callers that only
    need the mode (and rely on the "allowed" / empty-restriction short-circuit)
    may omit ``now_ms``.
    """
    c = ContextState()
    c.market_mode = market_mode
    if now_ms is not None:
        c.evaluated_at = now_ms
        c.valid_until = now_ms + 24 * 3600 * 1000.0
    return c


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_max_hold_fires_under_stale_price():
    """Stale aggTrade + position past entry+max_hold → max_hold_time exit fires."""
    em = _make_em(_StaleAggTradeTracker())
    entry = 1_000_000.0
    max_hold = 60  # seconds
    pos = _make_position(entry_time_ms=entry, max_hold_seconds=max_hold)
    # now = entry + 120s → well past the 60s max hold
    now_ms = entry + 120_000.0

    exit_sig = em.check_exit(pos, current_price=100_000.0, context=_ctx(), now_ms=now_ms)

    assert exit_sig is not None, "max_hold must fire even when aggTrade price is stale"
    assert exit_sig.reason == "max_hold_time"


def test_context_invalidation_takes_priority_over_max_hold_under_stale():
    """When BOTH context_invalidation and max_hold would fire under stale, context wins."""
    em = _make_em(_StaleAggTradeTracker())
    entry = 1_000_000.0
    # allowed only RANGE; current 4H mode = TRENDING_BEARISH → context invalidates.
    pos = _make_position(
        entry_time_ms=entry,
        max_hold_seconds=60,
        allowed_market_modes=["RANGE"],
        context_invalidation=True,
    )
    now_ms = entry + 120_000.0  # also past max_hold

    exit_sig = em.check_exit(
        pos, current_price=100_000.0,
        context=_ctx("TRENDING_BEARISH", now_ms=now_ms), now_ms=now_ms
    )

    assert exit_sig is not None
    assert exit_sig.reason == "context_invalidation", (
        "context_invalidation must take macro priority over max_hold under stale"
    )


def test_no_price_exit_leaks_under_stale_before_max_hold():
    """Under stale, a position NOT past max_hold and with no context invalidation
    returns None — no SL/TP/trailing/exhaustion (price-based) exit may leak."""
    em = _make_em(_StaleAggTradeTracker())
    entry = 1_000_000.0
    pos = _make_position(
        entry_time_ms=entry,
        max_hold_seconds=600,  # 10 min, not reached
        allowed_market_modes=["RANGE"],  # RANGE context → no invalidation
        context_invalidation=True,
    )
    now_ms = entry + 30_000.0  # only 30s in

    # Push price hard through the SL (99_000) — under stale this must NOT trigger a
    # stop_loss exit, proving no price-based exit leaks.
    exit_sig = em.check_exit(
        pos, current_price=90_000.0, context=_ctx("RANGE"), now_ms=now_ms
    )

    assert exit_sig is None, "no price-based exit may fire while aggTrade is stale"


def test_fresh_price_regression_unchanged():
    """Fresh aggTrade → normal behavior: max_hold still fires by step 6 when past hold,
    and a price-based exit (SL) fires when price crosses the level (no regression)."""
    # (a) Past max_hold with fresh price → max_hold_time.
    em = _make_em(_FreshAggTradeTracker())
    entry = 1_000_000.0
    pos = _make_position(entry_time_ms=entry, max_hold_seconds=60)
    now_ms = entry + 120_000.0
    exit_sig = em.check_exit(pos, current_price=100_500.0, context=_ctx(), now_ms=now_ms)
    assert exit_sig is not None and exit_sig.reason == "max_hold_time"

    # (b) Fresh price crossing the SL before max_hold → stop_loss (price exit works).
    pos2 = _make_position(entry_time_ms=entry, max_hold_seconds=600)
    now_ms2 = entry + 30_000.0
    exit_sig2 = em.check_exit(pos2, current_price=90_000.0, context=_ctx(), now_ms=now_ms2)
    assert exit_sig2 is not None and exit_sig2.reason == "stop_loss"


def test_max_hold_exact_boundary_fires_stale_and_fresh():
    """R3-001: lock the exact `>=` boundary of the shared `_check_max_hold` helper.

    At now_ms == entry_time_ms + max_hold_seconds*1000 (hold_s == max_hold_seconds
    exactly) the exit MUST fire — under BOTH the stale branch and the fresh step-6
    path. This is the single highest-value edge for the shared helper: it guards
    against a future `<`↔`<=` off-by-one that would silently diverge the two call
    sites the refactor exists to keep identical.
    """
    entry = 1_000_000.0
    max_hold = 60
    exact = entry + max_hold * 1000.0  # hold_s == max_hold_seconds exactly

    # Stale branch (live-only): fires at the exact boundary.
    em_stale = _make_em(_StaleAggTradeTracker())
    pos_stale = _make_position(entry_time_ms=entry, max_hold_seconds=max_hold)
    sig_stale = em_stale.check_exit(
        pos_stale, current_price=100_000.0, context=_ctx(), now_ms=exact
    )
    assert sig_stale is not None and sig_stale.reason == "max_hold_time", (
        "max_hold must fire at the exact >= boundary under stale"
    )

    # Fresh path (step 6): fires at the exact boundary too (helper is shared).
    em_fresh = _make_em(_FreshAggTradeTracker())
    pos_fresh = _make_position(entry_time_ms=entry, max_hold_seconds=max_hold)
    sig_fresh = em_fresh.check_exit(
        pos_fresh, current_price=100_500.0, context=_ctx(), now_ms=exact
    )
    assert sig_fresh is not None and sig_fresh.reason == "max_hold_time", (
        "max_hold must fire at the exact >= boundary under fresh price"
    )

    # One millisecond BEFORE the boundary → no max_hold exit (proves >=, not >).
    pos_before = _make_position(entry_time_ms=entry, max_hold_seconds=max_hold)
    sig_before = em_fresh.check_exit(
        pos_before, current_price=100_500.0, context=_ctx(), now_ms=exact - 1.0
    )
    assert sig_before is None, "max_hold must NOT fire one ms before the boundary"
