"""Tests de determinismo de `scenarios/report.py` — JSON byte-identical."""

from __future__ import annotations

import dataclasses
import json

from backend_nautilus.analysis.scenarios.contracts import ScenarioRunIdentity, ScenarioSpec
from backend_nautilus.analysis.scenarios.report import build_report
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


def test_build_report_deterministic_json_byte_identical():
    fee_spec = ScenarioSpec(name="fee_shock", fees_multiplier=2.0, slippage_multiplier=1.0)
    slip_spec = ScenarioSpec(name="slippage_5x", fees_multiplier=1.0, slippage_multiplier=5.0)

    report_a = build_report(
        _identity(), _seg(10.0), [(fee_spec, _seg(8.0)), (slip_spec, _seg(6.0))]
    )
    report_b = build_report(
        _identity(), _seg(10.0), [(fee_spec, _seg(8.0)), (slip_spec, _seg(6.0))]
    )

    dict_a = dataclasses.asdict(report_a)
    dict_b = dataclasses.asdict(report_b)
    dict_a.pop("generated_at")
    dict_b.pop("generated_at")

    json_a = json.dumps(dict_a, sort_keys=True, default=str)
    json_b = json.dumps(dict_b, sort_keys=True, default=str)
    assert json_a == json_b
