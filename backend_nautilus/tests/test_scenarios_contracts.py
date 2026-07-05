"""Tests de `scenarios/contracts.py` — round-trip JSON, casteo numpy->python."""

from __future__ import annotations

import dataclasses
import json

import numpy as np

from backend_nautilus.analysis.scenarios.contracts import (
    ScenarioError,
    ScenarioReport,
    ScenarioResult,
    ScenarioRunIdentity,
    ScenarioSpec,
    SCHEMA_VERSION,
)
from backend_nautilus.analysis.wfo.contracts import SegmentMetrics


def _seg(total_pnl: float) -> SegmentMetrics:
    return SegmentMetrics(
        total_pnl_pct=total_pnl,
        total_pnl=total_pnl,
        total_trades=5,
        win_rate=0.5,
        sharpe_ratio=0.3,
        execution_mode="nautilus_trade_fill",
        validation_status="VALIDATED",
        source_dir="/tmp/seg",
    )


def _result(name="fee_shock") -> ScenarioResult:
    return ScenarioResult(
        name=name,
        fees_multiplier=np.float64(2.0),
        slippage_multiplier=np.float64(1.0),
        baseline_metrics=_seg(10.0),
        stressed_metrics=_seg(6.0),
        degradation_pct=np.float64(-0.4),
        retention_pct=np.float64(0.6),
        sign_flipped=False,
        passed=True,
    )


def _identity() -> ScenarioRunIdentity:
    return ScenarioRunIdentity(
        strategy="momentum_long",
        date_from="2026-02-13",
        date_to="2026-02-22",
        capital=np.float64(500.0),
        leverage=np.int64(5),
        baseline_fees_pct=np.float64(0.055),
        baseline_slippage_pct=np.float64(0.01),
    )


def _report() -> ScenarioReport:
    return ScenarioReport(
        schema_version=SCHEMA_VERSION,
        generated_at="2026-07-03T00:00:00+00:00",
        run=_identity(),
        scenarios=[_result()],
        passed_count=np.int64(1),
        failed_count=np.int64(0),
        promotion_gate="ROBUST",
        inconclusive=False,
    )


def _assert_no_numpy_leak(obj) -> None:
    if isinstance(obj, dict):
        for v in obj.values():
            _assert_no_numpy_leak(v)
    elif isinstance(obj, list):
        for v in obj:
            _assert_no_numpy_leak(v)
    else:
        assert isinstance(obj, (float, int, str, bool)) or obj is None, (
            f"unexpected leaked type: {type(obj)!r} value={obj!r}"
        )


def test_scenario_spec_casts_numpy_to_native_float():
    spec = ScenarioSpec(name="fee_shock", fees_multiplier=np.float64(2.0), slippage_multiplier=np.float64(1.0))
    assert type(spec.fees_multiplier) is float
    assert type(spec.slippage_multiplier) is float


def test_scenario_result_casts_numpy_fields():
    result = _result()
    assert type(result.fees_multiplier) is float
    assert type(result.degradation_pct) is float
    assert type(result.retention_pct) is float
    assert type(result.sign_flipped) is bool
    assert type(result.passed) is bool


def test_scenario_run_identity_casts_numpy_fields():
    identity = _identity()
    assert type(identity.capital) is float
    assert type(identity.leverage) is int
    assert type(identity.baseline_fees_pct) is float


def test_scenario_report_round_trip_no_numpy_leak():
    report = _report()
    report_dict = dataclasses.asdict(report)
    _assert_no_numpy_leak(report_dict)
    payload = json.dumps(report_dict, sort_keys=True, default=str)
    assert '"promotion_gate": "ROBUST"' in payload


def test_schema_version_constant():
    # FIX 4 (judgment-day round 2 re-judge): bumped to /2 — A3 added a new
    # top-level `baseline_metrics` field to `ScenarioReport` (value-semantics
    # change, not additive-safe silence).
    assert SCHEMA_VERSION == "scenarios/2"


def test_scenario_error_is_exception():
    assert issubclass(ScenarioError, Exception)
