"""Tests de `scenarios/runner.py` — read-back guard, fail-closed abort."""

from __future__ import annotations

import json
import os
import subprocess

import pytest

from backend_nautilus.analysis.scenarios.contracts import ScenarioError, ScenarioRunIdentity, ScenarioSpec
from backend_nautilus.analysis.scenarios.runner import run_all_scenarios
from backend_nautilus.backtest.metrics import BacktestMetrics


def _write_metrics(argv, **overrides):
    output_dir = argv[argv.index("--output") + 1]
    strategy = argv[argv.index("--strategy") + 1]
    date_from = argv[argv.index("--from") + 1]
    date_to = argv[argv.index("--to") + 1]
    # WU2 (fix/fill-fidelity-prompt6): read back the ACTUAL requested slippage/fees
    # from argv so guard #4 (metrics.json cross-check) passes by default — a test
    # that wants to exercise the mismatch guard overrides slippage_pct/fees_pct
    # explicitly via **overrides.
    slippage_pct = float(argv[argv.index("--slippage-pct") + 1])
    fees_pct = float(argv[argv.index("--fees-pct") + 1])
    os.makedirs(output_dir, exist_ok=True)
    total_pnl = 5.0
    # WU1: default fixture carries the post-hoc execution haircut so every
    # existing nautilus_trade_fill stub in this file satisfies guard #3
    # (execution_haircut/total_pnl_haircut/total_pnl_pct_haircut presence)
    # without every test needing to know about it.
    hc = BacktestMetrics.execution_haircut([], slippage_pct, 500.0)
    metrics = {
        "capital": 500.0,
        "strategy": strategy,
        "date_from": date_from,
        "date_to": date_to,
        "execution_mode": "nautilus_trade_fill",
        "validation_status": "VALIDATED",
        "result_class": "VALIDATED",
        "days_missing": [],
        "total_pnl_pct": 1.0,
        "total_pnl": total_pnl,
        "total_trades": 3,
        "win_rate": 0.66,
        "sharpe_ratio": 0.4,
        "slippage_pct": slippage_pct,
        "fees_pct": fees_pct,
        "execution_haircut": hc,
        "total_pnl_haircut": total_pnl - hc["cost_usdt"],
        "total_pnl_pct_haircut": (total_pnl - hc["cost_usdt"]) / 500.0 * 100,
    }
    metrics.update(overrides)
    with open(os.path.join(output_dir, "metrics.json"), "w", encoding="utf-8") as fh:
        json.dump(metrics, fh)
    with open(os.path.join(output_dir, "trades.json"), "w", encoding="utf-8") as fh:
        json.dump([], fh)
    with open(os.path.join(output_dir, "equity.json"), "w", encoding="utf-8") as fh:
        json.dump([], fh)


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


def _one_spec() -> list[ScenarioSpec]:
    return [ScenarioSpec(name="fee_shock", fees_multiplier=2.0, slippage_multiplier=1.0)]


def test_non_validated_stressed_cell_raises_scenario_error_and_aborts(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        output_dir = argv[argv.index("--output") + 1]
        if "fee_shock" in output_dir:
            _write_metrics(argv, validation_status="WARNING")
        else:
            _write_metrics(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    with pytest.raises(ScenarioError):
        run_all_scenarios(
            _identity(), _one_spec(), str(tmp_path / "scenarios_out"),
            strategies_dir="backend/signals/strategies",
        )


def test_wrong_execution_mode_raises_scenario_error(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        output_dir = argv[argv.index("--output") + 1]
        if "fee_shock" in output_dir:
            _write_metrics(argv, execution_mode="compat_fixed_slippage")
        else:
            _write_metrics(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    with pytest.raises(ScenarioError):
        run_all_scenarios(
            _identity(), _one_spec(), str(tmp_path / "scenarios_out"),
            strategies_dir="backend/signals/strategies",
        )


def test_stale_metrics_mismatch_raises_scenario_error(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        output_dir = argv[argv.index("--output") + 1]
        if "fee_shock" in output_dir:
            os.makedirs(output_dir, exist_ok=True)
            stale = {
                "capital": 500.0,
                "strategy": "some_other_strategy",
                "date_from": "2020-01-01",
                "date_to": "2020-01-05",
                "execution_mode": "nautilus_trade_fill",
                "validation_status": "VALIDATED",
                "result_class": "VALIDATED",
                "days_missing": [],
                "total_pnl_pct": 1.0,
                "total_pnl": 5.0,
                "total_trades": 3,
                "win_rate": 0.5,
                "sharpe_ratio": 0.3,
            }
            with open(os.path.join(output_dir, "metrics.json"), "w", encoding="utf-8") as fh:
                json.dump(stale, fh)
            with open(os.path.join(output_dir, "trades.json"), "w", encoding="utf-8") as fh:
                json.dump([], fh)
            with open(os.path.join(output_dir, "equity.json"), "w", encoding="utf-8") as fh:
                json.dump([], fh)
        else:
            _write_metrics(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    with pytest.raises(ScenarioError):
        run_all_scenarios(
            _identity(), _one_spec(), str(tmp_path / "scenarios_out"),
            strategies_dir="backend/signals/strategies",
        )


def test_baseline_failure_also_aborts(tmp_path, monkeypatch):
    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        return subprocess.CompletedProcess(argv, returncode=1, stdout="", stderr="boom")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    with pytest.raises(ScenarioError):
        run_all_scenarios(
            _identity(), _one_spec(), str(tmp_path / "scenarios_out"),
            strategies_dir="backend/signals/strategies",
        )


def test_slippage_stress_bites_via_haircut_c1_acceptance(tmp_path, monkeypatch):
    """C1 ACCEPTANCE (fix/fill-fidelity-prompt6, C1/H4/H5/M1/M5): proves the
    slippage_5x stress is no longer a no-op for native runs. A stub writes back
    the SAME raw pnl P for baseline and stressed, but the post-hoc execution
    haircut (WU1) is genuinely computed from the ACTUAL requested slippage_pct
    for each replay (0.01 baseline vs 0.05 = 5x stressed) — so
    SegmentMetrics.total_pnl (haircut-adjusted, WU2) differs: P-c (baseline) vs
    P-5c (stressed), and build_report's retention reflects EXACTLY that ratio,
    not 100%.
    """
    from backend_nautilus.analysis.scenarios.report import build_report

    P = 100.0
    # Fixed notional so the haircut cost is non-zero and genuinely proportional
    # to whatever slippage_pct this particular replay call was asked for.
    fixed_trades_for_cost = [
        {
            "entry_price": 100.0,
            "exit_price": 105.0,
            "position_size_usdt": 1_000.0,
            "pnl_net": 50.0,
            "status": "CLOSED",
        }
    ]

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        output_dir = argv[argv.index("--output") + 1]
        strategy = argv[argv.index("--strategy") + 1]
        date_from = argv[argv.index("--from") + 1]
        date_to = argv[argv.index("--to") + 1]
        slippage_pct = float(argv[argv.index("--slippage-pct") + 1])
        fees_pct = float(argv[argv.index("--fees-pct") + 1])
        os.makedirs(output_dir, exist_ok=True)

        hc = BacktestMetrics.execution_haircut(fixed_trades_for_cost, slippage_pct, 500.0)
        total_pnl_hc = P - hc["cost_usdt"]
        metrics = {
            "capital": 500.0,
            "strategy": strategy,
            "date_from": date_from,
            "date_to": date_to,
            "execution_mode": "nautilus_trade_fill",
            "validation_status": "VALIDATED",
            "result_class": "VALIDATED",
            "days_missing": [],
            "total_pnl_pct": P / 500.0 * 100,
            "total_pnl": P,
            "total_trades": 1,
            "win_rate": 100.0,
            "sharpe_ratio": 0.4,
            "slippage_pct": slippage_pct,
            "fees_pct": fees_pct,
            "execution_haircut": hc,
            "total_pnl_haircut": total_pnl_hc,
            "total_pnl_pct_haircut": total_pnl_hc / 500.0 * 100,
        }
        with open(os.path.join(output_dir, "metrics.json"), "w", encoding="utf-8") as fh:
            json.dump(metrics, fh)
        with open(os.path.join(output_dir, "trades.json"), "w", encoding="utf-8") as fh:
            json.dump([], fh)
        with open(os.path.join(output_dir, "equity.json"), "w", encoding="utf-8") as fh:
            json.dump([], fh)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    identity = ScenarioRunIdentity(
        strategy="momentum_long",
        date_from="2026-02-13",
        date_to="2026-02-22",
        capital=500.0,
        leverage=5,
        baseline_fees_pct=0.055,
        baseline_slippage_pct=0.01,
    )
    spec = ScenarioSpec(name="slippage_5x", fees_multiplier=1.0, slippage_multiplier=5.0)

    baseline_metrics, results = run_all_scenarios(
        identity, [spec], str(tmp_path / "scenarios_out"),
        strategies_dir="backend/signals/strategies",
    )

    c = BacktestMetrics.execution_haircut(fixed_trades_for_cost, 0.01, 500.0)["cost_usdt"]
    c5 = BacktestMetrics.execution_haircut(fixed_trades_for_cost, 0.05, 500.0)["cost_usdt"]
    assert c5 == pytest.approx(5 * c)
    assert c > 0.0, "haircut cost must be non-zero for this to be a meaningful proof"

    assert baseline_metrics.total_pnl == pytest.approx(P - c)
    _spec_out, stressed_metrics = results[0]
    assert stressed_metrics.total_pnl == pytest.approx(P - c5)
    # The stress genuinely moved the fitness PnL — NOT a no-op (the original bug).
    assert stressed_metrics.total_pnl != pytest.approx(baseline_metrics.total_pnl)

    report = build_report(identity, baseline_metrics, results)
    expected_retention = (P - c5) / (P - c)
    assert report.scenarios[0].retention_pct == pytest.approx(expected_retention)
    assert report.scenarios[0].retention_pct != pytest.approx(1.0)
