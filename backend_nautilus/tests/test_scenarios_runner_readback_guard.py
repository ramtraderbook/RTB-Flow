"""Tests de `scenarios/runner.py` — read-back guard, fail-closed abort."""

from __future__ import annotations

import json
import os
import subprocess

import pytest

from backend_nautilus.analysis.scenarios.contracts import ScenarioError, ScenarioRunIdentity, ScenarioSpec
from backend_nautilus.analysis.scenarios.runner import run_all_scenarios


def _write_metrics(argv, **overrides):
    output_dir = argv[argv.index("--output") + 1]
    strategy = argv[argv.index("--strategy") + 1]
    date_from = argv[argv.index("--from") + 1]
    date_to = argv[argv.index("--to") + 1]
    os.makedirs(output_dir, exist_ok=True)
    metrics = {
        "capital": 500.0,
        "strategy": strategy,
        "date_from": date_from,
        "date_to": date_to,
        "execution_mode": "nautilus_trade_fill",
        "validation_status": "VALIDATED",
        "total_pnl_pct": 1.0,
        "total_pnl": 5.0,
        "total_trades": 3,
        "win_rate": 0.66,
        "sharpe_ratio": 0.4,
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
