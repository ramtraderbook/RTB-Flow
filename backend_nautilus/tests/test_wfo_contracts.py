"""Tests de `wfo/contracts.py` — extension Familia B (Optuna). Puro, sin I/O."""

from __future__ import annotations

import dataclasses
import json

import pytest

from backend_nautilus.analysis.contracts import OverfitStats
from backend_nautilus.analysis.wfo.contracts import (
    SCHEMA_VERSION,
    FoldResult,
    SegmentMetrics,
    WfoReport,
    WfoRunIdentity,
)


def test_schema_version_bumped_for_a2_replay_param_echo():
    assert SCHEMA_VERSION == "familia_b_wfo/4"


def _seg(**overrides) -> SegmentMetrics:
    base = dict(
        total_pnl_pct=1.0,
        total_pnl=5.0,
        total_trades=5,
        win_rate=0.5,
        sharpe_ratio=0.3,
        profit_factor=1.5,
        calmar_ratio=0.8,
        max_drawdown_pct=0.1,
        execution_mode="nautilus_trade_fill",
        validation_status="VALIDATED",
        source_dir="/tmp/seg",
    )
    base.update(overrides)
    return SegmentMetrics(**base)


def _identity() -> WfoRunIdentity:
    return WfoRunIdentity(
        strategy="momentum_long",
        date_from="2026-02-13",
        date_to="2026-05-31",
        k_folds=1,
        is_days=10,
        oos_days=5,
        purge_days=1,
        embargo_days=1,
        anchored=False,
    )


def test_wfo_run_identity_defaults_replay_params_to_zero_falsy():
    """A2 (judgment-day round 2): the additive replay-param echo fields must
    default to zero/falsy so every pre-existing call site (that never passes
    them) keeps constructing successfully."""
    identity = _identity()
    assert identity.capital == 0.0
    assert identity.leverage == 0
    assert identity.fees_pct == 0.0
    assert identity.slippage_pct == 0.0
    assert identity.seed == 0
    assert identity.n_trials == 0
    assert identity.optimize is False


def test_wfo_run_identity_echoes_replay_params():
    """A2 (judgment-day round 2): capital/leverage/fees_pct/slippage_pct/
    seed/n_trials/optimize must be echoed so a wfo.json is self-describing
    (auditable after the fact) without needing the original CLI invocation."""
    identity = WfoRunIdentity(
        strategy="momentum_long",
        date_from="2026-02-13",
        date_to="2026-05-31",
        k_folds=1,
        is_days=10,
        oos_days=5,
        purge_days=1,
        embargo_days=1,
        anchored=False,
        capital=500.0,
        leverage=5,
        fees_pct=0.055,
        slippage_pct=0.01,
        seed=42,
        n_trials=30,
        optimize=True,
    )
    assert identity.capital == 500.0
    assert identity.leverage == 5
    assert identity.fees_pct == 0.055
    assert identity.slippage_pct == 0.01
    assert identity.seed == 42
    assert identity.n_trials == 30
    assert identity.optimize is True


def test_segment_metrics_has_new_optimizer_fields():
    seg = _seg(profit_factor=1.75, calmar_ratio=0.9, max_drawdown_pct=0.12)
    assert seg.profit_factor == 1.75
    assert seg.calmar_ratio == 0.9
    assert seg.max_drawdown_pct == 0.12


def test_fold_result_defaults_omitted_fields():
    fold = FoldResult(
        fold_id=0,
        is_metrics=_seg(),
        oos_metrics=_seg(),
        decay_pct=0.0,
        is_window=["2026-02-13", "2026-02-21"],
        oos_window=["2026-02-23", "2026-02-27"],
        gap_days=2,
    )
    assert fold.params == {}
    assert fold.candidate_params == []
    assert fold.n_completed_trials == 0
    assert fold.overfit_stats is None


def test_fold_result_optimize_shape_populated():
    stats = OverfitStats(
        n_trials=12,
        sharpe_per_obs=0.4,
        skew=0.1,
        kurtosis=3.0,
        dsr=0.71,
        psr_benchmark=0.2,
        pbo=None,
        pbo_status="insufficient_data",
        pbo_n_splits=None,
    )
    fold = FoldResult(
        fold_id=0,
        is_metrics=_seg(),
        oos_metrics=_seg(),
        decay_pct=0.0,
        is_window=["2026-02-13", "2026-02-21"],
        oos_window=["2026-02-23", "2026-02-27"],
        gap_days=2,
        params={"stop_loss.value": 1.8},
        candidate_params=[{"stop_loss.value": 1.8}, {"stop_loss.value": 2.0}],
        n_completed_trials=12,
        overfit_stats=stats,
    )
    assert fold.params == {"stop_loss.value": 1.8}
    assert len(fold.candidate_params) == 2
    assert fold.n_completed_trials == 12
    assert fold.overfit_stats.dsr == 0.71


def _report(dsr, fitness_metric="sharpe_ratio") -> WfoReport:
    fold = FoldResult(
        fold_id=0,
        is_metrics=_seg(),
        oos_metrics=_seg(),
        decay_pct=0.0,
        is_window=["2026-02-13", "2026-02-21"],
        oos_window=["2026-02-23", "2026-02-27"],
        gap_days=2,
    )
    return WfoReport(
        schema_version="familia_b_wfo/1",
        generated_at="2026-07-03T00:00:00+00:00",
        run=_identity(),
        decay_metric="total_pnl_pct",
        fitness_metric=fitness_metric,
        folds=[fold],
        oos_profitable_count=0,
        median_decay_pct=0.0,
        verdict="FAIL",
        dsr=dsr,
    )


def test_wfo_report_dsr_none_constructs_fixed_param_shape():
    report = _report(None)
    assert report.dsr is None


def test_wfo_report_dsr_float_constructs_optimize_shape():
    report = _report(0.71)
    assert report.dsr == 0.71


def test_wfo_report_fitness_metric_defaults_total_pnl_pct():
    """H2 fidelity fix (fix/fill-fidelity-r2): default flipped sharpe_ratio ->
    total_pnl_pct (haircut-aware); fitness_metric_haircut_aware defaults True."""
    fold = FoldResult(
        fold_id=0,
        is_metrics=_seg(),
        oos_metrics=_seg(),
        decay_pct=0.0,
        is_window=["a", "b"],
        oos_window=["c", "d"],
        gap_days=1,
    )
    report = WfoReport(
        schema_version="familia_b_wfo/1",
        generated_at="2026-07-03T00:00:00+00:00",
        run=_identity(),
        decay_metric="total_pnl_pct",
        folds=[fold],
        oos_profitable_count=0,
        median_decay_pct=0.0,
        verdict="FAIL",
        dsr=None,
    )
    assert report.fitness_metric == "total_pnl_pct"
    assert report.fitness_metric_haircut_aware is True


def test_wfo_report_post_init_derives_haircut_aware_false_for_ratio_metric():
    """R4-005: a hand-constructed WfoReport with `fitness_metric_haircut_aware`
    OMITTED must not silently inherit the dataclass default of True when
    `fitness_metric` is an execution-cost-blind ratio metric -- __post_init__
    derives it from `fitness_metric` regardless of what (or whether) the
    caller passed."""
    report = _report(None, fitness_metric="sharpe_ratio")
    assert report.fitness_metric_haircut_aware is False


def test_wfo_report_post_init_derives_haircut_aware_true_for_pnl_metric():
    report = _report(None, fitness_metric="total_pnl_pct")
    assert report.fitness_metric_haircut_aware is True


def test_json_round_trip_dsr_none():
    report = _report(None)
    d = dataclasses.asdict(report)
    s = json.dumps(d, default=str)
    assert json.loads(s)["dsr"] is None


def test_json_round_trip_dsr_float():
    report = _report(0.71)
    d = dataclasses.asdict(report)
    s = json.dumps(d, default=str)
    assert json.loads(s)["dsr"] == 0.71



def test_wfo_parser_rejects_l2_execution_mode_before_fold_launch():
    from scripts.run_wfo_nautilus import _parse_args

    with pytest.raises(SystemExit) as exc_info:
        _parse_args([
            "--strategy", "momentum_long", "--from", "2026-02-13", "--to", "2026-05-31",
            "--execution-mode", "nautilus_l2_fill",
        ])
    assert exc_info.value.code == 2
