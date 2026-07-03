"""S2-C1 (TDD RED → GREEN): _classify_result coverage demotion.

Design WS-B.1 / RH-1: binary demotion rule.
- Any missing day in a native replay  → RESULT_EXPERIMENTAL (not VALIDATED).
- Any --max-ticks truncation in native → RESULT_EXPERIMENTAL (not VALIDATED).
- Cache/SCREENING runs are unaffected (they never produce VALIDATED).

These tests MUST FAIL on pre-PR-2 code (days_missing / max_ticks not wired).
They are GREEN after S2-C2 is implemented.
"""
import pytest


def _classify(**kw):
    from scripts.run_backtest_nautilus import _classify_result
    return _classify_result(**kw)


_PASSED_GATE = {"gate_status": "passed"}
_UNTESTED_GATE = {"gate_status": "untested"}


# ── days_missing demotion (native) ─────────────────────────────────────────────

def test_demotion_days_missing_native_validated_becomes_experimental():
    """Native replay with at least one missing day must NOT be VALIDATED."""
    from scripts.run_backtest_nautilus import RESULT_EXPERIMENTAL

    result = _classify(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status=_PASSED_GATE,
        days_missing=["2026-03-11"],
    )
    assert result == RESULT_EXPERIMENTAL, (
        f"days_missing non-empty must demote native result to EXPERIMENTAL, got {result!r}. "
        "Design WS-B.1: incomplete coverage cannot be promoted."
    )


def test_demotion_days_missing_multiple():
    """Multiple missing days also demotion to EXPERIMENTAL."""
    from scripts.run_backtest_nautilus import RESULT_EXPERIMENTAL

    result = _classify(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status=_PASSED_GATE,
        days_missing=["2026-03-11", "2026-03-12", "2026-03-13"],
    )
    assert result == RESULT_EXPERIMENTAL, f"Expected EXPERIMENTAL, got {result!r}"


def test_no_demotion_when_days_missing_empty():
    """Empty days_missing must NOT trigger demotion."""
    from scripts.run_backtest_nautilus import RESULT_VALIDATED

    result = _classify(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status=_PASSED_GATE,
        days_missing=[],
    )
    assert result == RESULT_VALIDATED, (
        f"Empty days_missing must not demote — got {result!r}"
    )


def test_no_demotion_when_days_missing_none():
    """None days_missing (backward compat) must NOT trigger demotion."""
    from scripts.run_backtest_nautilus import RESULT_VALIDATED

    result = _classify(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status=_PASSED_GATE,
        days_missing=None,
    )
    assert result == RESULT_VALIDATED, (
        f"None days_missing must not demote — got {result!r}"
    )


# ── max_ticks demotion (native) ────────────────────────────────────────────────

def test_demotion_max_ticks_native_validated_becomes_experimental():
    """Native replay with --max-ticks > 0 must NOT be VALIDATED (truncated run)."""
    from scripts.run_backtest_nautilus import RESULT_EXPERIMENTAL

    result = _classify(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status=_PASSED_GATE,
        max_ticks=1000,
    )
    assert result == RESULT_EXPERIMENTAL, (
        f"max_ticks > 0 must demote native result to EXPERIMENTAL, got {result!r}. "
        "Design WS-B.1: truncated replays cannot claim full coverage."
    )


def test_no_demotion_when_max_ticks_zero():
    """max_ticks == 0 (no truncation) must NOT trigger demotion."""
    from scripts.run_backtest_nautilus import RESULT_VALIDATED

    result = _classify(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status=_PASSED_GATE,
        max_ticks=0,
    )
    assert result == RESULT_VALIDATED, (
        f"max_ticks=0 must not demote — got {result!r}"
    )


# ── Existing gate/WARNING demotions unaffected ─────────────────────────────────

def test_warning_validation_still_demotes_to_experimental():
    """validation_status=WARNING demotion must still work after coverage params added."""
    from scripts.run_backtest_nautilus import RESULT_EXPERIMENTAL

    result = _classify(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status=_PASSED_GATE,
        validation_status="WARNING",
        days_missing=[],
        max_ticks=0,
    )
    assert result == RESULT_EXPERIMENTAL, (
        f"WARNING strategy must still demote to EXPERIMENTAL, got {result!r}"
    )


def test_untested_gate_still_demotes_to_experimental():
    """Untested gate must still produce EXPERIMENTAL (unaffected by new params)."""
    from scripts.run_backtest_nautilus import RESULT_EXPERIMENTAL

    result = _classify(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status=_UNTESTED_GATE,
        days_missing=[],
        max_ticks=0,
    )
    assert result == RESULT_EXPERIMENTAL, (
        f"Untested gate must produce EXPERIMENTAL, got {result!r}"
    )


# ── Cache/SCREENING path unaffected ───────────────────────────────────────────

def test_cache_path_always_screening_unaffected_by_days_missing():
    """used_cache=True always returns SCREENING — days_missing must not change that."""
    from scripts.run_backtest_nautilus import RESULT_SCREENING

    result = _classify(
        execution_mode="nautilus_trade_fill",
        used_cache=True,
        gate_status=_PASSED_GATE,
        days_missing=["2026-03-11"],
        max_ticks=5000,
    )
    assert result == RESULT_SCREENING, (
        f"Cache path must always be SCREENING, got {result!r}"
    )


# ── Combined: days_missing + max_ticks both present ───────────────────────────

def test_demotion_both_days_missing_and_max_ticks():
    """When both days_missing and max_ticks are set, result is EXPERIMENTAL."""
    from scripts.run_backtest_nautilus import RESULT_EXPERIMENTAL

    result = _classify(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status=_PASSED_GATE,
        days_missing=["2026-03-11"],
        max_ticks=1000,
    )
    assert result == RESULT_EXPERIMENTAL, f"Expected EXPERIMENTAL, got {result!r}"


# ── is_promotable demotion (PR2/B1: promotion honesty) ────────────────────────

def test_demotion_is_promotable_false_native_validated_becomes_experimental():
    """Native replay with is_promotable=False (SCREENING-tier depth actor in
    plan) must NOT be VALIDATED, even with a passing gate and no other
    demotion triggers — coverage-VALIDATED is not fidelity-promotable."""
    from scripts.run_backtest_nautilus import RESULT_EXPERIMENTAL

    result = _classify(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status=_PASSED_GATE,
        days_missing=[],
        max_ticks=0,
        is_promotable=False,
    )
    assert result == RESULT_EXPERIMENTAL, (
        f"is_promotable=False must demote native result to EXPERIMENTAL, got {result!r}. "
        "PR2/B1: a coverage-VALIDATED SCREENING-tier-only plan (depth actors) "
        "must never be reported as promotable VALIDATED."
    )


def test_no_demotion_when_is_promotable_true():
    """is_promotable=True (no SCREENING-tier actors) must NOT trigger demotion."""
    from scripts.run_backtest_nautilus import RESULT_VALIDATED

    result = _classify(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status=_PASSED_GATE,
        days_missing=[],
        max_ticks=0,
        is_promotable=True,
    )
    assert result == RESULT_VALIDATED, (
        f"is_promotable=True must not demote — got {result!r}"
    )


def test_no_demotion_when_is_promotable_none():
    """is_promotable=None (backward compat / not threaded) must NOT demote."""
    from scripts.run_backtest_nautilus import RESULT_VALIDATED

    result = _classify(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status=_PASSED_GATE,
        days_missing=[],
        max_ticks=0,
        is_promotable=None,
    )
    assert result == RESULT_VALIDATED, (
        f"is_promotable=None must not demote — got {result!r}"
    )


def test_cache_path_always_screening_unaffected_by_is_promotable():
    """used_cache=True always returns SCREENING — is_promotable must not
    change that (SCREENING gate fires first, is_promotable is a no-op)."""
    from scripts.run_backtest_nautilus import RESULT_SCREENING

    result = _classify(
        execution_mode="nautilus_trade_fill",
        used_cache=True,
        gate_status=_PASSED_GATE,
        is_promotable=False,
    )
    assert result == RESULT_SCREENING, (
        f"Cache path must always be SCREENING, got {result!r}"
    )
