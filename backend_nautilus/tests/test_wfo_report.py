"""Tests de `wfo/report.py` — decay_pct, veredicto, JSON round-trip. Puro."""

from __future__ import annotations

import dataclasses
import json
import statistics

import pytest

from backend_nautilus.analysis.contracts import OverfitStats
from backend_nautilus.analysis.wfo.contracts import (
    FoldResult,
    SegmentMetrics,
    WfoRunIdentity,
)
from backend_nautilus.analysis.wfo.report import build_report


def _seg(total_pnl_pct: float, **overrides) -> SegmentMetrics:
    base = dict(
        total_pnl_pct=total_pnl_pct,
        total_pnl=total_pnl_pct * 10.0,
        total_trades=5,
        win_rate=0.5,
        sharpe_ratio=0.3,
        execution_mode="nautilus_trade_fill",
        validation_status="VALIDATED",
        source_dir="/tmp/seg",
    )
    base.update(overrides)
    return SegmentMetrics(**base)


def _fold(fold_id: int, is_pnl: float, oos_pnl: float) -> FoldResult:
    return FoldResult(
        fold_id=fold_id,
        is_metrics=_seg(is_pnl),
        oos_metrics=_seg(oos_pnl),
        decay_pct=(oos_pnl - is_pnl) / abs(is_pnl) if is_pnl != 0 else 0.0,
        is_window=["2026-02-13", "2026-02-21"],
        oos_window=["2026-02-23", "2026-02-27"],
        gap_days=2,
    )


def _identity(k_folds: int = 3) -> WfoRunIdentity:
    return WfoRunIdentity(
        strategy="momentum_long",
        date_from="2026-02-13",
        date_to="2026-05-31",
        k_folds=k_folds,
        is_days=10,
        oos_days=5,
        purge_days=1,
        embargo_days=1,
        anchored=False,
    )


def test_decay_pct_formula_including_zero_is():
    folds = [
        FoldResult(
            fold_id=0,
            is_metrics=_seg(0.0),
            oos_metrics=_seg(1.5),
            decay_pct=0.0,
            is_window=["a", "b"],
            oos_window=["c", "d"],
            gap_days=2,
        )
    ]
    report = build_report(folds, identity=_identity(k_folds=1))
    assert report.folds[0].decay_pct == 0.0


def test_verdict_pass():
    folds = [_fold(0, 2.0, 1.5), _fold(1, 2.0, 1.6), _fold(2, 2.0, -0.5)]
    report = build_report(folds, identity=_identity())
    assert report.oos_profitable_count == 2
    assert report.verdict == "PASS"


def test_verdict_warning_boundary_two_oos_decay_minus_50pct():
    # oos_profitable_count >= 2 but median_decay_pct == -0.50 (not > -0.40) -> WARNING
    folds = [_fold(0, 2.0, 1.0), _fold(1, 2.0, 1.0), _fold(2, 2.0, -3.0)]
    report = build_report(folds, identity=_identity())
    assert report.oos_profitable_count == 2
    assert report.median_decay_pct == -0.5
    assert report.verdict == "WARNING"


def test_verdict_fail():
    folds = [_fold(0, 2.0, -2.0), _fold(1, 2.0, -3.0), _fold(2, 2.0, -3.0)]
    report = build_report(folds, identity=_identity())
    assert report.oos_profitable_count == 0
    assert report.verdict == "FAIL"


def test_dsr_is_none():
    folds = [_fold(0, 2.0, 1.5)]
    report = build_report(folds, identity=_identity(k_folds=1))
    assert report.dsr is None


def test_median_and_oos_profitable_count_correct():
    folds = [_fold(0, 2.0, 1.0), _fold(1, 2.0, -1.0), _fold(2, 2.0, 3.0)]
    report = build_report(folds, identity=_identity())
    assert report.oos_profitable_count == 2
    expected_decays = sorted(f.decay_pct for f in folds)
    assert report.median_decay_pct == expected_decays[1]


def test_json_round_trip_byte_identical():
    """Mirrors `test_wfo_folds.py::test_determinism_byte_identical` — calls
    `build_report` TWICE with identical inputs (not the same object twice)
    and compares the JSON with `generated_at` stripped, since that field is
    metadata (ISO8601 timestamp) and intentionally varies between calls."""
    folds_a = [_fold(0, 2.0, 1.5), _fold(1, 2.0, -0.5)]
    folds_b = [_fold(0, 2.0, 1.5), _fold(1, 2.0, -0.5)]
    report_a = build_report(folds_a, identity=_identity(k_folds=2))
    report_b = build_report(folds_b, identity=_identity(k_folds=2))

    dict_a = dataclasses.asdict(report_a)
    dict_b = dataclasses.asdict(report_b)
    dict_a.pop("generated_at")
    dict_b.pop("generated_at")

    json_a = json.dumps(dict_a, sort_keys=True, default=str)
    json_b = json.dumps(dict_b, sort_keys=True, default=str)
    assert json_a == json_b


def test_verdict_boundary_median_decay_exactly_minus_040_is_not_pass():
    # median_decay_pct == -0.40 exactly (not > -0.40) -> strict inequality,
    # so with oos_profitable_count >= 2 this must NOT be PASS (falls to
    # WARNING because oos_profitable_count >= 1 and -0.40 > -0.60).
    folds = [_fold(0, 5.0, 3.0), _fold(1, 5.0, 3.0), _fold(2, 5.0, -5.0)]
    report = build_report(folds, identity=_identity())
    assert report.median_decay_pct == pytest.approx(-0.40)
    assert report.oos_profitable_count == 2
    assert report.verdict == "WARNING"


def _overfit_stats(dsr: float) -> OverfitStats:
    return OverfitStats(
        n_trials=12,
        sharpe_per_obs=0.4,
        skew=0.1,
        kurtosis=3.0,
        dsr=dsr,
        psr_benchmark=0.2,
        pbo=None,
        pbo_status="insufficient_data",
        pbo_n_splits=None,
    )


def _fold_with_dsr(fold_id: int, is_pnl: float, oos_pnl: float, dsr: float) -> FoldResult:
    fold = _fold(fold_id, is_pnl, oos_pnl)
    return dataclasses.replace(fold, overfit_stats=_overfit_stats(dsr))


def test_backward_compat_fixed_param_shape_unchanged_when_optimize_not_used():
    """Mandatory backward-compat regression: fixed-param folds (overfit_stats
    omitted, no fitness_metric passed) must produce byte-identical dsr=None
    and the same PASS/WARNING/FAIL/oos_profitable_count/median_decay_pct as
    the pre-6B spike (mirrors test_verdict_pass exactly).

    H2 fidelity fix (fix/fill-fidelity-r2): the `fitness_metric` DEFAULT
    intentionally flipped from "sharpe_ratio" (execution-cost-blind) to
    "total_pnl_pct" (haircut-aware) — everything else about the fixed-param
    shape stays byte-identical."""
    folds = [_fold(0, 2.0, 1.5), _fold(1, 2.0, 1.6), _fold(2, 2.0, -0.5)]
    report = build_report(folds, identity=_identity())
    assert report.dsr is None
    assert report.oos_profitable_count == 2
    assert report.median_decay_pct == pytest.approx((1.5 - 2.0) / 2.0)
    assert report.verdict == "PASS"
    assert report.fitness_metric == "total_pnl_pct"
    assert report.fitness_metric_haircut_aware is True


def test_top_level_dsr_is_fold_minimum():
    folds = [
        _fold_with_dsr(0, 2.0, 1.5, 0.71),
        _fold_with_dsr(1, 2.0, 1.6, 0.55),
        _fold_with_dsr(2, 2.0, -0.5, 0.80),
    ]
    report = build_report(folds, identity=_identity(), fitness_metric="sharpe_ratio")
    assert report.dsr == 0.55


def test_verdict_downgrades_to_warning_when_dsr_at_or_below_threshold():
    # PASS conditions met (oos_profitable_count>=2, median_decay>-0.40) but
    # dsr=0.55 (<=0.6) -> downgrade PASS -> WARNING.
    folds = [
        _fold_with_dsr(0, 2.0, 1.5, 0.71),
        _fold_with_dsr(1, 2.0, 1.6, 0.55),
        _fold_with_dsr(2, 2.0, 1.4, 0.80),
    ]
    report = build_report(folds, identity=_identity(), fitness_metric="sharpe_ratio")
    assert report.oos_profitable_count == 3
    assert report.median_decay_pct > -0.40
    assert report.dsr == 0.55
    assert report.verdict == "WARNING"


def test_verdict_stays_pass_when_dsr_above_threshold():
    folds = [
        _fold_with_dsr(0, 2.0, 1.5, 0.71),
        _fold_with_dsr(1, 2.0, 1.6, 0.75),
        _fold_with_dsr(2, 2.0, 1.4, 0.80),
    ]
    report = build_report(folds, identity=_identity(), fitness_metric="sharpe_ratio")
    assert report.dsr == 0.71
    assert report.verdict == "PASS"


def test_fitness_metric_passthrough_decay_math_unaffected():
    folds_sharpe = [_fold(0, 2.0, 1.5), _fold(1, 2.0, 1.6), _fold(2, 2.0, -0.5)]
    folds_calmar = [_fold(0, 2.0, 1.5), _fold(1, 2.0, 1.6), _fold(2, 2.0, -0.5)]

    report_sharpe = build_report(folds_sharpe, identity=_identity())
    report_calmar = build_report(folds_calmar, identity=_identity(), fitness_metric="calmar_ratio")

    assert report_calmar.fitness_metric == "calmar_ratio"
    assert report_sharpe.decay_metric == report_calmar.decay_metric == "total_pnl_pct"
    assert report_calmar.median_decay_pct == report_sharpe.median_decay_pct
    assert [f.decay_pct for f in report_calmar.folds] == [f.decay_pct for f in report_sharpe.folds]


def _overfit_stats_no_dsr() -> OverfitStats:
    """A fold whose best-trial had <3 IS trades: `run_dsr`'s n<3 guard
    returns `dsr=None` even though `overfit_stats` itself is set (not None).
    """
    return OverfitStats(
        n_trials=2,
        sharpe_per_obs=0.1,
        skew=0.0,
        kurtosis=0.0,
        dsr=None,
        psr_benchmark=None,
        pbo=None,
        pbo_status="insufficient_data",
        pbo_n_splits=None,
    )


def test_mixed_none_and_numeric_fold_dsrs_does_not_crash(): # G3
    """`min([0.55, None])` raises TypeError. A fold with overfit_stats set
    but overfit_stats.dsr=None (min_trades reachable via --min-trades 1|2)
    must not crash build_report; the aggregate must be the min of the folds
    that DO have a dsr."""
    fold_with_dsr = _fold_with_dsr(0, 2.0, 1.5, 0.71)
    fold_without_dsr = dataclasses.replace(
        _fold(1, 2.0, 1.6), overfit_stats=_overfit_stats_no_dsr()
    )
    report = build_report(
        [fold_with_dsr, fold_without_dsr], identity=_identity(k_folds=2), fitness_metric="sharpe_ratio"
    )
    assert report.dsr == 0.71


def test_all_folds_lack_dsr_yields_none():
    folds = [
        dataclasses.replace(_fold(0, 2.0, 1.5), overfit_stats=_overfit_stats_no_dsr()),
        dataclasses.replace(_fold(1, 2.0, 1.6), overfit_stats=_overfit_stats_no_dsr()),
    ]
    report = build_report(folds, identity=_identity(k_folds=2), fitness_metric="sharpe_ratio")
    assert report.dsr is None


def test_one_fold_dsr_none_among_healthy_folds_downgrades_would_be_pass_to_warning():
    # Round-2 fix (FIX 4, judgment-day): fold_with_dsr is healthy (dsr=0.71,
    # above the 0.6 gate) and both folds independently satisfy PASS
    # conditions (oos_profitable_count>=2, median_decay>-0.40) — under the
    # PRE-fix aggregation, the fold lacking a dsr was silently excluded from
    # `min(fold_dsrs)`, so this report would incorrectly stay PASS despite
    # one fold's overfit picture being incomputable. Assert the honest
    # downgrade + the dsr_incomplete flag, with no crash.
    fold_with_dsr = _fold_with_dsr(0, 2.0, 1.5, 0.71)
    fold_without_dsr = dataclasses.replace(
        _fold(1, 2.0, 1.6), overfit_stats=_overfit_stats_no_dsr()
    )
    report = build_report(
        [fold_with_dsr, fold_without_dsr], identity=_identity(k_folds=2), fitness_metric="sharpe_ratio"
    )
    assert report.dsr == 0.71
    assert report.dsr_incomplete is True
    assert report.verdict == "WARNING"


def test_dsr_incomplete_false_when_all_folds_have_dsr():
    folds = [
        _fold_with_dsr(0, 2.0, 1.5, 0.71),
        _fold_with_dsr(1, 2.0, 1.6, 0.75),
    ]
    report = build_report(folds, identity=_identity(k_folds=2), fitness_metric="sharpe_ratio")
    assert report.dsr_incomplete is False
    assert report.verdict == "PASS"


def test_verdict_boundary_median_decay_exactly_minus_060_is_not_warning():
    # GROUP F (judgment-day round 3): fold0's IS is negative (a losing IS,
    # is_v=-2.0 <= 0), so under the fix it is now EXCLUDED from
    # median_decay_pct (non-scoreable, flagged via decay_incomplete) instead
    # of contributing a decay=0.5 computed against a losing IS baseline —
    # the exact dishonest-bias pattern GROUP F closes. The median is now
    # computed only from fold1/fold2 (both is_v>0): median([-6.0, -0.6]) =
    # -3.3 (mean of 2). oos_profitable_count is unaffected by IS sign.
    folds = [_fold(0, -2.0, -1.0), _fold(1, 1.0, -5.0), _fold(2, 10.0, 4.0)]
    report = build_report(folds, identity=_identity())
    assert report.median_decay_pct == pytest.approx(-3.3)
    assert report.oos_profitable_count == 1
    assert report.decay_incomplete is True
    assert report.verdict == "FAIL"


# ── GROUP F (judgment-day round 3) — decay_pct honesty for degenerate IS ────


def test_degenerate_is_fold_excluded_from_median_and_flagged():
    """A fold whose IS decay-metric is <= 0 must be EXCLUDED from
    median_decay_pct (not silently contribute a decay computed against a
    non-positive baseline) AND flagged via decay_incomplete."""
    fold_healthy = _fold(0, is_pnl=2.0, oos_pnl=1.5)  # decay = -0.25
    fold_degenerate = _fold(1, is_pnl=-5.0, oos_pnl=-1.0)  # is_v <= 0

    report = build_report([fold_healthy, fold_degenerate], identity=_identity(k_folds=2))

    assert report.decay_incomplete is True
    # Only the healthy fold's decay contributes to the median.
    assert report.median_decay_pct == pytest.approx(fold_healthy.decay_pct)
    assert report.median_decay_pct != pytest.approx(
        statistics.median([fold_healthy.decay_pct, fold_degenerate.decay_pct])
    )


def test_decay_incomplete_false_when_all_is_positive():
    folds = [_fold(0, 2.0, 1.5), _fold(1, 2.0, 1.6)]
    report = build_report(folds, identity=_identity(k_folds=2))
    assert report.decay_incomplete is False


def test_degenerate_is_fold_marked_not_decay_scoreable():
    """judgment-day round 3 re-judge (FIX 3): the per-fold `decay_pct`
    still stores the misleading value for an excluded fold, but the
    per-fold `decay_scoreable` flag must reveal WHICH fold was excluded."""
    fold_healthy = _fold(0, is_pnl=2.0, oos_pnl=1.5)
    fold_degenerate = _fold(1, is_pnl=-5.0, oos_pnl=-1.0)

    report = build_report([fold_healthy, fold_degenerate], identity=_identity(k_folds=2))

    healthy = next(f for f in report.folds if f.fold_id == 0)
    degenerate = next(f for f in report.folds if f.fold_id == 1)
    assert healthy.decay_scoreable is True
    assert degenerate.decay_scoreable is False


# ── G10 (LOW/policy, judgment-day) — DSR hard-fail floor ────────────────────


def test_catastrophic_dsr_forces_fail_even_when_decay_would_pass():
    """A fold set that satisfies every PASS/WARNING decay condition but whose
    minimum dsr is catastrophically low (<= DSR_HARD_FAIL_MAX) must FAIL
    outright — the old code could only ever DOWNGRADE (PASS->WARNING via the
    dsr<=0.6 gate), never FAIL, no matter how strong the overfit evidence."""
    from backend_nautilus.analysis.wfo.report import DSR_HARD_FAIL_MAX

    folds = [
        _fold_with_dsr(0, 2.0, 1.5, 0.1),
        _fold_with_dsr(1, 2.0, 1.6, 0.71),
        _fold_with_dsr(2, 2.0, 1.4, 0.80),
    ]
    report = build_report(folds, identity=_identity(), fitness_metric="sharpe_ratio")
    assert report.dsr == pytest.approx(0.1)
    assert report.dsr <= DSR_HARD_FAIL_MAX
    assert report.verdict == "FAIL"


def test_dsr_above_hard_fail_floor_keeps_existing_downgrade_only_semantics():
    """dsr just above the hard-fail floor (but still <= 0.6) must still only
    downgrade to WARNING, not FAIL — the new floor must not swallow the
    pre-existing 0.6 downgrade gate."""
    folds = [
        _fold_with_dsr(0, 2.0, 1.5, 0.55),
        _fold_with_dsr(1, 2.0, 1.6, 0.71),
        _fold_with_dsr(2, 2.0, 1.4, 0.80),
    ]
    report = build_report(folds, identity=_identity(), fitness_metric="sharpe_ratio")
    assert report.dsr == pytest.approx(0.55)
    assert report.verdict == "WARNING"


def test_fixed_param_run_unaffected_by_hard_fail_floor():
    """A fixed-param run (dsr=None throughout) must never be affected by the
    hard-fail floor — it is gated on `dsr is not None`."""
    folds = [_fold(0, 2.0, 1.5), _fold(1, 2.0, 1.6), _fold(2, 2.0, -0.5)]
    report = build_report(folds, identity=_identity())
    assert report.dsr is None
    assert report.verdict == "PASS"


# ── H2 (HIGH) — non-finite fold IS/OOS metrics must fail closed ─────────────


def test_non_finite_is_fold_forces_decay_incomplete_and_not_pass():
    """H2: a fold whose IS metric is NaN used to silently drop out — the old
    GROUP F guard was `is_v <= 0` (NaN<=0 is False, so degenerate_is_fold_count
    was never incremented) even though `decay_scoreable = is_v > 0` (also
    False for NaN) already excluded it from scoreable_decays. Net effect:
    excluded from the median but NOT flagged, and (since oos=1 is finite and
    >0) still counted profitable — verdict could PASS on invalid evidence.
    Empirically: folds (1,1),(1,1),(NaN,1) -> verdict must NOT be PASS and
    decay_incomplete must be True (pre-fix: PASS, decay_incomplete=False,
    oos_profitable_count=3)."""
    folds = [_fold(0, 1.0, 1.0), _fold(1, 1.0, 1.0), _fold(2, float("nan"), 1.0)]
    report = build_report(folds, identity=_identity())
    assert report.verdict != "PASS"
    assert report.decay_incomplete is True


def test_non_finite_oos_fold_not_counted_profitable_and_flags_incomplete():
    """A non-finite OOS is not 'profitable' — must be excluded from
    oos_profitable_count (NaN/Inf comparisons are already False, but this
    pins the invariant explicitly) AND must set decay_incomplete=True.
    Empirically: folds (1,1),(1,Inf) -> decay_incomplete=True, only 1
    fold counted profitable (not 2)."""
    folds = [_fold(0, 1.0, 1.0), _fold(1, 1.0, float("inf"))]
    report = build_report(folds, identity=_identity(k_folds=2))
    assert report.oos_profitable_count == 1
    assert report.decay_incomplete is True


def test_non_finite_fold_excluded_from_scoreable_decays():
    """A non-finite fold must not silently contribute a garbage value to
    median_decay_pct — it must be excluded (decay_scoreable=False), same as
    the GROUP F degenerate-IS handling."""
    fold_healthy = _fold(0, is_pnl=2.0, oos_pnl=1.5)
    fold_nonfinite = _fold(1, is_pnl=2.0, oos_pnl=float("nan"))
    report = build_report([fold_healthy, fold_nonfinite], identity=_identity(k_folds=2))
    nonfinite_result = next(f for f in report.folds if f.fold_id == 1)
    assert nonfinite_result.decay_scoreable is False
    assert report.median_decay_pct == pytest.approx(fold_healthy.decay_pct)


def test_degenerate_is_fold_cannot_manufacture_silent_pass():
    """Two healthy folds independently satisfy PASS conditions
    (oos_profitable_count>=2, median_decay>-0.40 among the healthy folds),
    but a THIRD fold has a degenerate (non-positive) IS. Per GROUP F, a
    verdict that would otherwise be PASS must be downgraded to WARNING —
    an incomplete decay picture (like an incomplete DSR picture, see
    dsr_incomplete) is not a clean PASS."""
    fold_a = _fold(0, is_pnl=2.0, oos_pnl=2.5)  # decay=0.25, profitable
    fold_b = _fold(1, is_pnl=2.0, oos_pnl=1.8)  # decay=-0.10, profitable
    fold_degenerate = _fold(2, is_pnl=-5.0, oos_pnl=-1.0)  # is_v <= 0, not profitable

    report = build_report([fold_a, fold_b, fold_degenerate], identity=_identity(k_folds=3))

    assert report.oos_profitable_count == 2
    assert report.median_decay_pct > -0.40
    assert report.decay_incomplete is True
    assert report.verdict == "WARNING"
