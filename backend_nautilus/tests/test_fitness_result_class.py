"""S2-A1 (TDD RED → GREEN): _classify_result with compat_fixed_slippage must return RESULT_COMPAT.

Design ADR-2: RESULT_COMPAT="COMPAT" is distinct from RESULT_VALIDATED.
compat_fixed_slippage is a TradeSimulator fallback — it is NOT validated Nautilus native fills.
Callers must not treat COMPAT as promotion-ready (same as VALIDATED).

This test MUST FAIL on the pre-PR-2 code (compat returns VALIDATED today).
It is GREEN after S2-A2 is implemented.
"""
import pytest


def test_classify_result_compat_returns_compat_not_validated():
    """compat_fixed_slippage must return RESULT_COMPAT, not RESULT_VALIDATED."""
    from scripts.run_backtest_nautilus import RESULT_COMPAT, _classify_result

    result = _classify_result(
        execution_mode="compat_fixed_slippage",
        used_cache=False,
        gate_status={"gate_status": "passed"},
    )
    assert result == RESULT_COMPAT, (
        f"compat_fixed_slippage must return RESULT_COMPAT ('COMPAT'), "
        f"got {result!r}. "
        "Design ADR-2: compat is NOT promoted to VALIDATED — use RESULT_COMPAT."
    )


def test_classify_result_compat_uses_result_compat_constant():
    """RESULT_COMPAT constant must exist and equal 'COMPAT'."""
    from scripts.run_backtest_nautilus import RESULT_COMPAT

    assert RESULT_COMPAT == "COMPAT", (
        f"RESULT_COMPAT must equal 'COMPAT', got {RESULT_COMPAT!r}"
    )


def test_classify_result_compat_untested_gate_still_returns_compat():
    """Gate status does not affect compat mode — it always returns RESULT_COMPAT."""
    from scripts.run_backtest_nautilus import RESULT_COMPAT, _classify_result

    result = _classify_result(
        execution_mode="compat_fixed_slippage",
        used_cache=False,
        gate_status={"gate_status": "untested"},
    )
    assert result == RESULT_COMPAT, (
        f"compat path must return RESULT_COMPAT regardless of gate_status, "
        f"got {result!r}"
    )


def test_classify_result_compat_not_equal_validated():
    """RESULT_COMPAT must be distinct from RESULT_VALIDATED."""
    from scripts.run_backtest_nautilus import RESULT_COMPAT, RESULT_VALIDATED

    assert RESULT_COMPAT != RESULT_VALIDATED, (
        "RESULT_COMPAT must be distinct from RESULT_VALIDATED — "
        "they carry different promotion semantics."
    )


def test_classify_result_native_validated_unaffected():
    """Native nautilus_trade_fill with passing gate must still return RESULT_VALIDATED."""
    from scripts.run_backtest_nautilus import RESULT_VALIDATED, _classify_result

    result = _classify_result(
        execution_mode="nautilus_trade_fill",
        used_cache=False,
        gate_status={"gate_status": "passed"},
    )
    assert result == RESULT_VALIDATED, (
        f"native passed path must still return RESULT_VALIDATED, got {result!r}"
    )
