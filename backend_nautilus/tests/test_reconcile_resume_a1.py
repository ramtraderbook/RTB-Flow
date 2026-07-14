"""FIX 2 — live-resume must thread allowed_market_modes (A1 macro safety net).

reconcile_resume used to rebuild the resumed OpenPosition WITHOUT
allowed_market_modes → after a live restart, A1's context_invalidation was
silently disabled for the resumed position, while a backtest over the same window
WOULD close it on a regime flip → backtest↔live divergence.

FIX 2 re-derives allowed_market_modes AND exit_config from the LOADED strategy
(by strategy_name) so the resumed position carries the SAME macro safety net a
fresh entry would.
"""
from __future__ import annotations

from unittest.mock import MagicMock

from backend_nautilus.signals.context_state import ContextState
from backend_nautilus.signals.exit_manager import ExitManager
from backend_nautilus.signals.strategy_loader import (
    parse_strategy_dict,
)
from backend_nautilus.signals.strategy_validator import validate_and_normalize_strategy
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy


_NOW_MS = 1_700_000_000_000.0


def _real_strategy(allowed_modes):
    d = {
        "name": "resume_strat",
        "direction": "LONG",
        "required_conditions": [
            {
                "module": "general",
                "indicator": "ohlcv_close",
                "operator": ">",
                "value": 1.0,
                "description": "d",
            }
        ],
        "stop_loss": {"type": "fixed_pct", "value": 0.5},
        "allowed_market_modes": list(allowed_modes),
        "exit_config": {"context_invalidation": True, "max_hold_seconds": 0},
    }
    parsed = parse_strategy_dict(d, source="resume_strat")
    return validate_and_normalize_strategy(parsed, d, source="resume_strat")


def _bare_strategy(loaded_strategy) -> YAMLSignalStrategy:
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._strategies = {loaded_strategy.name: loaded_strategy}
    strat._current_position = None
    strat._pending_native_exit = None
    strat._pending_native_exit_reason = None
    return strat


def _position_payload() -> dict:
    return {
        "strategy_name": "resume_strat",
        "side": "LONG",
        "entry_price": 100_000.0,
        "entry_time_ms": _NOW_MS,
        "initial_sl": 90_000.0,
        "current_sl": 90_000.0,
        "tp1_price": 200_000.0,
        "tp2_price": None,
        "position_size_pct": 100.0,
    }


def _ctx(mode: str, *, now_ms: float | None = None) -> ContextState:
    """Build a ContextState double.

    When ``now_ms`` is supplied the state is a FRESHLY-EVALUATED, still-VALID 4H
    context (as ``context_evaluator.evaluate`` always produces in live). The
    ExitManager FIX F trust guard refuses to close a position on an unverifiable
    regime, so a bare ContextState (evaluated_at=0/valid_until=0) never
    invalidates — a capital-safety feature. Pass ``now_ms`` to exercise
    context_invalidation; omit it when the mode is inside the allowed set (the
    result is None either way).
    """
    ctx = ContextState()
    ctx.market_mode = mode
    if now_ms is not None:
        ctx.evaluated_at = now_ms
        ctx.valid_until = now_ms + 24 * 3600 * 1000.0
    return ctx


def test_resume_carries_allowed_market_modes():
    """The resumed position re-derives allowed_market_modes from the strategy."""
    strat = _bare_strategy(_real_strategy(["TRENDING_BULLISH", "RANGE"]))
    strat.reconcile_resume(_position_payload())
    assert strat._current_position is not None
    assert strat._current_position.allowed_market_modes == ["TRENDING_BULLISH", "RANGE"]
    # exit_config is also threaded (A1 requires exit_on_context_invalidation=True).
    assert strat._current_position.exit_config is not None
    assert strat._current_position.exit_config.exit_on_context_invalidation is True


def test_resumed_position_closes_on_disallowed_mode():
    """A1 closes the RESUMED position on a regime flip outside the allowed set —
    mirrors the entry-path behavior (would diverge from backtest before FIX 2)."""
    strat = _bare_strategy(_real_strategy(["TRENDING_BULLISH", "RANGE"]))
    strat.reconcile_resume(_position_payload())

    em = ExitManager(registry=MagicMock(), freshness_tracker=None)
    em.registry.get.return_value = None
    result = em.check_exit(
        position=strat._current_position,
        current_price=100_500.0,
        context=_ctx("TRENDING_BEARISH", now_ms=_NOW_MS),  # outside allowed set
        now_ms=_NOW_MS,
    )
    assert result is not None and result.reason == "context_invalidation"


def test_resumed_position_holds_on_allowed_mode():
    """A1 does NOT close the resumed position while the mode is inside the set."""
    strat = _bare_strategy(_real_strategy(["TRENDING_BULLISH", "RANGE"]))
    strat.reconcile_resume(_position_payload())

    em = ExitManager(registry=MagicMock(), freshness_tracker=None)
    em.registry.get.return_value = None
    result = em.check_exit(
        position=strat._current_position,
        current_price=100_500.0,
        context=_ctx("TRENDING_BULLISH"),
        now_ms=_NOW_MS,
    )
    assert result is None


def test_resume_unknown_strategy_falls_back_to_no_restriction():
    """Resume against an unknown strategy_name → empty allowed set (no A1 close)."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._strategies = {}  # strategy not loaded
    strat._current_position = None
    strat._pending_native_exit = None
    strat._pending_native_exit_reason = None
    strat.reconcile_resume(_position_payload())
    assert strat._current_position.allowed_market_modes == []


def test_resume_null_convergence_score_does_not_crash():
    """GROUP C — a persisted payload with `convergence_score: null` (present-None,
    not absent) must resume cleanly. `int(None)` would raise; the null-safe
    `_finite_resume_int` maps present-None (and any non-numeric / NaN) → the
    default 0 (a real 0 also stays 0)."""
    strat = _bare_strategy(_real_strategy(["TRENDING_BULLISH", "RANGE"]))
    payload = _position_payload()
    payload["convergence_score"] = None  # present, but null
    strat.reconcile_resume(payload)
    assert strat._current_position is not None
    assert strat._current_position.convergence_score == 0


def test_resume_real_convergence_score_preserved():
    """A real (non-null) convergence_score survives the null-safe coercion."""
    strat = _bare_strategy(_real_strategy(["TRENDING_BULLISH", "RANGE"]))
    payload = _position_payload()
    payload["convergence_score"] = 4
    strat.reconcile_resume(payload)
    assert strat._current_position.convergence_score == 4


# ── FIX 5 — resume defensiveness on non-numeric / present-null payloads ───────

def test_resume_string_convergence_score_falls_back_to_default():
    """FIX 5 — a NON-numeric convergence_score ('x') in the payload must not crash
    resume (unlike the prior `int(... or 0)`, which raised on a string). The new
    `_finite_resume_int` mirrors `_finite_resume_float` → falls back to 0."""
    strat = _bare_strategy(_real_strategy(["TRENDING_BULLISH", "RANGE"]))
    payload = _position_payload()
    payload["convergence_score"] = "x"  # non-numeric string
    strat.reconcile_resume(payload)
    assert strat._current_position is not None
    assert strat._current_position.convergence_score == 0


def test_resume_float_string_convergence_score_truncates():
    """A float-valued string ('2.0') is accepted and int-truncated, like int()."""
    strat = _bare_strategy(_real_strategy(["TRENDING_BULLISH", "RANGE"]))
    payload = _position_payload()
    payload["convergence_score"] = "2.0"
    strat.reconcile_resume(payload)
    assert strat._current_position.convergence_score == 2


def test_resume_null_side_falls_through_to_direction():
    """FIX 5 — a PRESENT-null `side` must not become str(None) == 'None' (a wrong
    side matching no direction). It falls through to the persisted `direction`,
    then 'LONG'."""
    strat = _bare_strategy(_real_strategy(["TRENDING_BULLISH", "RANGE"]))
    payload = _position_payload()
    payload["side"] = None            # present, but null
    payload["direction"] = "SHORT"    # fallback source
    strat.reconcile_resume(payload)
    assert strat._current_position.direction == "SHORT"


def test_resume_null_side_and_direction_defaults_to_long():
    """Present-null side AND no direction → defaults to 'LONG' (never 'None')."""
    strat = _bare_strategy(_real_strategy(["TRENDING_BULLISH", "RANGE"]))
    payload = _position_payload()
    payload["side"] = None
    payload.pop("direction", None)
    strat.reconcile_resume(payload)
    assert strat._current_position.direction == "LONG"


# ── G6 — reconcile_resume seeds the pid-identity guard ────────────────────────
#
# PROBLEM (JD residual): reconcile_resume set `_current_position` and the
# native ledger's `_native_open_trade` pids, but never `_open_native_position_id`
# (the field `_close_applies_to_tracked_position` actually keys off). With that
# left at its __init__ default (None), the identity guard treats "nothing
# tracked" as true for ANY closing_pid — including a malformed event with
# `closing_pid=None` — and would wipe the resumed `_current_position`. FIX:
# reconcile_resume now seeds `_open_native_position_id` from the resumed
# `position_id` (mirroring on_position_opened), AND
# `_close_applies_to_tracked_position` no longer treats a None closing_pid as
# harmless when a position is genuinely tracked via `_current_position`.

def test_resume_seeds_open_native_position_id_from_payload():
    """reconcile_resume with a position_id seeds `_open_native_position_id`,
    mirroring how a normally-opened position sets it in on_position_opened."""
    strat = _bare_strategy(_real_strategy(["TRENDING_BULLISH", "RANGE"]))
    payload = _position_payload()
    payload["position_id"] = "RESUMED-POS-1"
    strat.reconcile_resume(payload)
    assert strat._open_native_position_id == "RESUMED-POS-1"


def test_resumed_position_survives_close_event_with_none_pid():
    """A close event with closing_pid=None must NOT wipe a resumed (tracked)
    `_current_position` — only an explicit matching pid may clear it."""
    strat = _bare_strategy(_real_strategy(["TRENDING_BULLISH", "RANGE"]))
    payload = _position_payload()
    payload["position_id"] = "RESUMED-POS-1"
    strat.reconcile_resume(payload)

    assert strat._close_applies_to_tracked_position(None) is False
    assert strat._current_position is not None  # still tracked, unaffected


def test_resumed_position_cleared_by_matching_pid():
    """A close event whose pid MATCHES the resumed position_id DOES clear it —
    the identity guard is not over-hardened into refusing legitimate closes."""
    strat = _bare_strategy(_real_strategy(["TRENDING_BULLISH", "RANGE"]))
    payload = _position_payload()
    payload["position_id"] = "RESUMED-POS-1"
    strat.reconcile_resume(payload)

    assert strat._close_applies_to_tracked_position("RESUMED-POS-1") is True
