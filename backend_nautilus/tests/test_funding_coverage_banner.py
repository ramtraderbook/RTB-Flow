"""Tests for the funding-coverage tri-state banner (`_compute_funding_coverage`)
in `scripts/run_backtest_nautilus.py`.

R4-001 (CRITICAL): the coverage denominator previously excluded
`funding_windows_skipped_no_qty`, so a run dominated by silently-skipped
(no-usable-quantity) windows could still report "full"/"MODELED" coverage.
R2-003: the 5% partial-coverage threshold is a named module constant, used
both by production and this test.
"""

from __future__ import annotations

from scripts.run_backtest_nautilus import (
    _compute_funding_coverage,
    _FUNDING_PARTIAL_COVERAGE_THRESHOLD,
)


def test_threshold_constant_is_five_percent():
    assert _FUNDING_PARTIAL_COVERAGE_THRESHOLD == 0.05


def test_not_modeled_is_none_coverage():
    assert _compute_funding_coverage(
        funding_modeled=False,
        funding_windows_charged=0,
        funding_windows_missing=0,
        funding_windows_skipped_no_qty=0,
    ) == "none"


def test_zero_in_scope_windows_is_full():
    assert _compute_funding_coverage(
        funding_modeled=True,
        funding_windows_charged=0,
        funding_windows_missing=0,
        funding_windows_skipped_no_qty=0,
    ) == "full"


def test_all_charged_no_gaps_is_full():
    assert _compute_funding_coverage(
        funding_modeled=True,
        funding_windows_charged=100,
        funding_windows_missing=0,
        funding_windows_skipped_no_qty=0,
    ) == "full"


def test_small_missing_fraction_under_threshold_is_full():
    # 1 of 100 in-scope windows missing (1%) -- under the 5% threshold.
    assert _compute_funding_coverage(
        funding_modeled=True,
        funding_windows_charged=99,
        funding_windows_missing=1,
        funding_windows_skipped_no_qty=0,
    ) == "full"


def test_large_missing_fraction_over_threshold_is_partial():
    # 10 of 100 in-scope windows missing (10%) -- over the 5% threshold.
    assert _compute_funding_coverage(
        funding_modeled=True,
        funding_windows_charged=90,
        funding_windows_missing=10,
        funding_windows_skipped_no_qty=0,
    ) == "partial"


def test_run_dominated_by_skipped_no_qty_reports_partial_not_full():
    """R4-001 CRITICAL regression: BEFORE the fix, the denominator was
    `charged + missing` ONLY -- a run with 0 missing and 0 charged but 100
    skipped-no-qty windows would divide 0/0 and report "full". A run with a
    few charged windows and MOSTLY skipped-no-qty windows must now report
    "partial", not silently "full"."""
    result = _compute_funding_coverage(
        funding_modeled=True,
        funding_windows_charged=5,
        funding_windows_missing=0,
        funding_windows_skipped_no_qty=95,
    )
    assert result == "partial"


def test_skipped_no_qty_alone_with_zero_charged_is_partial_not_full_via_zero_division_guard():
    """Edge case: charged=0, missing=0, skipped_no_qty>0 -- in_scope>0 and
    uncharged>0, so this must NOT hit the `in_scope == 0` early-full branch."""
    result = _compute_funding_coverage(
        funding_modeled=True,
        funding_windows_charged=0,
        funding_windows_missing=0,
        funding_windows_skipped_no_qty=10,
    )
    assert result == "partial"


def test_skipped_inflight_is_not_a_parameter_of_coverage():
    """Sanity: `_compute_funding_coverage` has no `funding_windows_skipped_inflight`
    parameter at all -- those windows are structurally excluded from the
    coverage computation (out of scope, not a gap), not merely zero-weighted."""
    import inspect

    params = inspect.signature(_compute_funding_coverage).parameters
    assert "funding_windows_skipped_inflight" not in params
