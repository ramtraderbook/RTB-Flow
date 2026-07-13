"""Tests de `scenarios/report.py` — verdict boundaries, table-driven."""

from __future__ import annotations

import pytest

from backend_nautilus.analysis.scenarios.contracts import ScenarioRunIdentity, ScenarioSpec
from backend_nautilus.analysis.scenarios.report import (
    FEE_SHOCK_MULTIPLIER,
    RETENTION_FLOOR,
    RETENTION_ROBUST,
    SLIPPAGE_MULTIPLIER,
    _degradation,
    _scenario_passed,
    build_report,
)
from backend_nautilus.analysis.wfo.contracts import SegmentMetrics


def _seg(total_pnl: float, total_trades: int = 5) -> SegmentMetrics:
    return SegmentMetrics(
        total_pnl_pct=total_pnl,
        total_pnl=total_pnl,
        total_trades=total_trades,
        win_rate=0.5,
        sharpe_ratio=0.3,
        execution_mode="nautilus_trade_fill",
        validation_status="VALIDATED",
        source_dir="/tmp/seg",
    )


def _identity() -> ScenarioRunIdentity:
    return ScenarioRunIdentity(
        strategy="momentum_long",
        date_from="2026-02-13",
        date_to="2026-02-22",
        capital=500.0,
        leverage=5,
        baseline_fees_pct=0.055,
        baseline_slippage_pct=0.01,
    )


FEE_SPEC = ScenarioSpec(name="fee_shock", fees_multiplier=FEE_SHOCK_MULTIPLIER, slippage_multiplier=1.0)
SLIP_SPEC = ScenarioSpec(name="slippage_5x", fees_multiplier=1.0, slippage_multiplier=SLIPPAGE_MULTIPLIER)


def test_constants():
    assert FEE_SHOCK_MULTIPLIER == 2.0
    assert SLIPPAGE_MULTIPLIER == 5.0
    assert RETENTION_FLOOR == 0.50
    assert RETENTION_ROBUST == 0.80


def test_degradation_formula():
    degradation_pct, retention_pct, sign_flipped = _degradation(10.0, 8.0)
    assert retention_pct == pytest.approx(0.8)
    assert degradation_pct == pytest.approx(-0.2)
    assert sign_flipped is False


def test_degradation_sign_flip():
    _, retention_pct, sign_flipped = _degradation(10.0, -2.0)
    assert sign_flipped is True
    assert retention_pct == pytest.approx(-0.2)


def test_scenario_passed_true():
    assert _scenario_passed(False, 0.6) is True


def test_scenario_passed_false_on_sign_flip():
    assert _scenario_passed(True, 0.9) is False


def test_scenario_passed_false_on_low_retention():
    assert _scenario_passed(False, 0.49) is False


def test_scenario_passes_spec_scenario():
    """Spec: 'Scenario passes' — positive baseline, stressed stays positive,
    retains >= 50%."""
    report = build_report(_identity(), _seg(10.0), [(FEE_SPEC, _seg(6.0))])
    assert report.scenarios[0].passed is True
    assert report.promotion_gate == "CAUTION"  # 60% < 0.80 robust band


def test_fails_on_sign_flip_spec_scenario():
    report = build_report(_identity(), _seg(10.0), [(FEE_SPEC, _seg(-1.0))])
    assert report.scenarios[0].passed is False
    assert report.scenarios[0].sign_flipped is True
    assert report.promotion_gate == "REJECT"


def test_fails_on_insufficient_retention_spec_scenario():
    report = build_report(_identity(), _seg(10.0), [(FEE_SPEC, _seg(4.0))])
    assert report.scenarios[0].passed is False
    assert report.scenarios[0].sign_flipped is False
    assert report.promotion_gate == "REJECT"


def test_non_positive_baseline_is_inconclusive():
    report = build_report(_identity(), _seg(0.0), [(FEE_SPEC, _seg(-1.0))])
    assert report.inconclusive is True
    assert report.promotion_gate == "INCONCLUSIVE"
    assert report.scenarios == []


def test_zero_trades_baseline_is_inconclusive():
    report = build_report(_identity(), _seg(5.0, total_trades=0), [(FEE_SPEC, _seg(4.0))])
    assert report.inconclusive is True
    assert report.promotion_gate == "INCONCLUSIVE"


def test_inconclusive_report_still_discloses_baseline_metrics_and_exit_model():
    """A3 (judgment-day round 2): the INCONCLUSIVE path used to drop
    `baseline_metrics` entirely (scenarios=[] means no ScenarioResult ever
    carries it), silently hiding `exit_model`/`execution_mode` provenance.
    `ScenarioReport.baseline_metrics` must always be populated, even when
    degenerate, so a human can still audit which fill model produced the
    (empty) baseline."""
    baseline = _seg(0.0)
    report = build_report(_identity(), baseline, [(FEE_SPEC, _seg(-1.0))])
    assert report.baseline_metrics is not None
    assert report.baseline_metrics.exit_model == baseline.exit_model
    assert report.baseline_metrics.execution_mode == baseline.execution_mode


def test_empty_scenario_results_never_yields_robust():
    """E5 (judgment-day round 2): `all()` over an empty `scenario_results`
    list is vacuously True — a positive baseline with ZERO scenario
    evidence must never be reported as ROBUST (zero evidence is not
    robustness)."""
    report = build_report(_identity(), _seg(10.0), [])
    assert report.promotion_gate != "ROBUST"
    assert report.promotion_gate == "INCONCLUSIVE"


def test_all_scenarios_pass_yields_robust():
    report = build_report(
        _identity(), _seg(10.0), [(FEE_SPEC, _seg(9.0)), (SLIP_SPEC, _seg(8.5))]
    )
    assert report.promotion_gate == "ROBUST"
    assert report.passed_count == 2
    assert report.failed_count == 0


def test_any_hard_fail_yields_reject():
    report = build_report(
        _identity(), _seg(10.0), [(FEE_SPEC, _seg(9.0)), (SLIP_SPEC, _seg(-1.0))]
    )
    assert report.promotion_gate == "REJECT"


def test_partial_retention_yields_caution():
    report = build_report(
        _identity(), _seg(10.0), [(FEE_SPEC, _seg(9.0)), (SLIP_SPEC, _seg(6.0))]
    )
    assert report.promotion_gate == "CAUTION"
    assert report.passed_count == 2
    assert report.failed_count == 0


def test_retention_exactly_at_floor_passes():
    report = build_report(_identity(), _seg(10.0), [(FEE_SPEC, _seg(5.0))])
    assert report.scenarios[0].passed is True
    assert report.promotion_gate == "CAUTION"


def test_retention_exactly_at_robust_band_yields_robust():
    report = build_report(_identity(), _seg(10.0), [(FEE_SPEC, _seg(8.0))])
    assert report.scenarios[0].retention_pct == pytest.approx(0.8)
    assert report.promotion_gate == "ROBUST"


# ── G5 (MEDIUM, judgment-day) — trivially-positive baseline floor ──────────


def test_trivial_baseline_below_min_floor_is_inconclusive():
    """A 1-cent baseline (positive but economically meaningless) must not be
    stress-graded as CAUTION/ROBUST when the caller supplies a positive
    `min_baseline_pnl` floor for promotion decisions."""
    report = build_report(
        _identity(), _seg(0.01), [(FEE_SPEC, _seg(0.008))], min_baseline_pnl=0.10
    )
    assert report.inconclusive is True
    assert report.promotion_gate == "INCONCLUSIVE"
    assert report.scenarios == []


def test_default_min_baseline_pnl_preserves_existing_behavior():
    """Default min_baseline_pnl=0.0 must be back-compat: a small-but-above-zero
    baseline keeps behaving exactly as before this fix (no INCONCLUSIVE just
    because it's small)."""
    report = build_report(_identity(), _seg(0.01), [(FEE_SPEC, _seg(0.008))])
    assert report.inconclusive is False
    assert report.promotion_gate != "INCONCLUSIVE"


# ── H3 (HIGH) — non-finite baseline/stressed PnL must be INCONCLUSIVE ───────


def test_infinite_stressed_pnl_is_inconclusive_not_robust():
    """H3: baseline=100/stressed=+Inf used to yield retention=inf,
    passed=True -> promotion_gate=ROBUST. A non-finite stressed PnL is
    invalid stress evidence, never a clean pass."""
    report = build_report(_identity(), _seg(100.0), [(FEE_SPEC, _seg(float("inf")))])
    assert report.promotion_gate == "INCONCLUSIVE"
    assert report.promotion_gate != "ROBUST"
    assert report.inconclusive is True


def test_nan_stressed_pnl_is_inconclusive_not_caution():
    """H3: baseline=100/stressed=NaN used to yield promotion_gate=CAUTION
    (retention_pct NaN fails every `>=` comparison, landing in the CAUTION
    fallthrough). Must be INCONCLUSIVE — can't conclude on NaN evidence."""
    report = build_report(_identity(), _seg(100.0), [(FEE_SPEC, _seg(float("nan")))])
    assert report.promotion_gate == "INCONCLUSIVE"
    assert report.promotion_gate != "CAUTION"


def test_infinite_baseline_pnl_is_inconclusive():
    report = build_report(_identity(), _seg(float("inf")), [(FEE_SPEC, _seg(8.0))])
    assert report.promotion_gate == "INCONCLUSIVE"
    assert report.inconclusive is True


def test_one_non_finite_scenario_among_healthy_ones_is_inconclusive_for_whole_report():
    """A single non-finite scenario poisons the WHOLE report — can't
    conclude ROBUST/CAUTION/REJECT when even one scenario's stress evidence
    is invalid."""
    report = build_report(
        _identity(), _seg(10.0), [(FEE_SPEC, _seg(9.0)), (SLIP_SPEC, _seg(float("nan")))]
    )
    assert report.promotion_gate == "INCONCLUSIVE"


# ── M2 (MEDIUM) — min_baseline_pnl must be guarded >= 0 ─────────────────────


def test_negative_min_baseline_pnl_raises():
    """M2: a negative floor would let a negative baseline through as
    ROBUST/CAUTION (empirically -5 baseline / -20 stressed -> ROBUST,
    retention=4.0) — must fail loud instead."""
    from backend_nautilus.analysis.contracts import RobustnessInputError

    with pytest.raises(RobustnessInputError):
        build_report(_identity(), _seg(-5.0), [(FEE_SPEC, _seg(-20.0))], min_baseline_pnl=-10.0)
