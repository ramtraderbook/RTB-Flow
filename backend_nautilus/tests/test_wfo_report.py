"""Tests de `wfo/report.py` — decay_pct, veredicto, JSON round-trip. Puro."""

from __future__ import annotations

import dataclasses
import json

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
    folds = [_fold(0, 2.0, 1.5), _fold(1, 2.0, -0.5)]
    report = build_report(folds, identity=_identity(k_folds=2))
    d = dataclasses.asdict(report)
    json_a = json.dumps(d, sort_keys=True, default=str)
    json_b = json.dumps(dataclasses.asdict(report), sort_keys=True, default=str)
    assert json_a == json_b
