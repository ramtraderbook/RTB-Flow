"""A1 (judgment-day round 2) — scenarios CLI summary must disclose
exit_model/execution_mode provenance (already echoed in
ScenarioReport.baseline_metrics, but never surfaced to a human)."""

from __future__ import annotations

import importlib.util
import os

_SCRIPT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "scripts",
    "run_scenarios_nautilus.py",
)


def _load_cli_module():
    spec = importlib.util.spec_from_file_location("run_scenarios_nautilus_under_test_summary", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seg(total_pnl: float, exit_model="native_bracket"):
    from backend_nautilus.analysis.wfo.contracts import SegmentMetrics

    return SegmentMetrics(
        total_pnl_pct=total_pnl,
        total_pnl=total_pnl,
        total_trades=5,
        win_rate=0.5,
        sharpe_ratio=0.3,
        execution_mode="nautilus_trade_fill",
        validation_status="VALIDATED",
        source_dir="/tmp/seg",
        exit_model=exit_model,
    )


def _identity():
    from backend_nautilus.analysis.scenarios.contracts import ScenarioRunIdentity

    return ScenarioRunIdentity(
        strategy="momentum_long",
        date_from="2026-02-13",
        date_to="2026-02-22",
        capital=500.0,
        leverage=5,
        baseline_fees_pct=0.055,
        baseline_slippage_pct=0.01,
    )


def _report():
    from backend_nautilus.analysis.scenarios.contracts import ScenarioSpec
    from backend_nautilus.analysis.scenarios.report import build_report

    fee_spec = ScenarioSpec(name="fee_shock", fees_multiplier=2.0, slippage_multiplier=1.0)
    return build_report(_identity(), _seg(10.0), [(fee_spec, _seg(9.0))])


def test_print_summary_discloses_exit_model_and_execution_mode(capsys):
    cli = _load_cli_module()
    cli._print_summary(_report())
    captured = capsys.readouterr()
    assert "native_bracket" in captured.out
    assert "nautilus_trade_fill" in captured.out


def test_write_summary_md_discloses_exit_model_and_execution_mode(tmp_path):
    cli = _load_cli_module()
    md_path = str(tmp_path / "SUMMARY.md")
    cli._write_summary_md(_report(), md_path)
    with open(md_path, encoding="utf-8") as fh:
        content = fh.read()
    assert "native_bracket" in content
    assert "nautilus_trade_fill" in content


def test_print_summary_discloses_validation_status(capsys):
    """GROUP A (judgment-day round 3): baseline_metrics.validation_status is
    read back from metrics.json but was never surfaced in the scenarios CLI
    summary."""
    cli = _load_cli_module()
    cli._print_summary(_report())
    captured = capsys.readouterr()
    assert "validation_status" in captured.out
    assert "VALIDATED" in captured.out


def test_write_summary_md_discloses_validation_status(tmp_path):
    cli = _load_cli_module()
    md_path = str(tmp_path / "SUMMARY.md")
    cli._write_summary_md(_report(), md_path)
    with open(md_path, encoding="utf-8") as fh:
        content = fh.read()
    assert "validation_status" in content
    assert "VALIDATED" in content


def test_write_summary_md_falls_back_to_na_when_validation_status_is_none(tmp_path):
    """judgment-day round 3 re-judge (FIX 9): a `None` validation_status on
    `baseline_metrics` must render "N/A", never the literal string "None"."""
    import dataclasses

    cli = _load_cli_module()
    report = _report()
    report_with_none_status = dataclasses.replace(
        report,
        baseline_metrics=dataclasses.replace(report.baseline_metrics, validation_status=None),
    )
    md_path = str(tmp_path / "SUMMARY.md")
    cli._write_summary_md(report_with_none_status, md_path)
    with open(md_path, encoding="utf-8") as fh:
        content = fh.read()
    assert "validation_status: N/A" in content
    assert "validation_status: None" not in content
