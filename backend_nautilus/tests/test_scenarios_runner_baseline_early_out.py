"""Tests de `scenarios/runner.py` — early-out cuando el baseline es
degenerado (0 trades o `total_pnl <= 0`), Fase 6C fix.

Sin este early-out, `run_all_scenarios` corria TODOS los replays estresados
antes de que `build_report` descubriera INCONCLUSIVE — quemando horas de
replay que no cambian el veredicto."""

from __future__ import annotations

import json
import os
import subprocess

import pytest

from backend_nautilus.analysis.scenarios.contracts import ScenarioRunIdentity, ScenarioSpec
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
        "total_pnl_pct": 0.0,
        "total_pnl": 0.0,
        "total_trades": 0,
        "win_rate": 0.0,
        "sharpe_ratio": 0.0,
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


def _specs() -> list[ScenarioSpec]:
    return [
        ScenarioSpec(name="fee_shock", fees_multiplier=2.0, slippage_multiplier=1.0),
        ScenarioSpec(name="slippage_5x", fees_multiplier=1.0, slippage_multiplier=5.0),
    ]


@pytest.mark.parametrize(
    "overrides",
    [
        {"total_trades": 0, "total_pnl": 0.0},
        {"total_trades": 5, "total_pnl": -1.0},
        {"total_trades": 5, "total_pnl": 0.0},
    ],
)
def test_no_stressed_replay_runs_when_baseline_degenerate(tmp_path, monkeypatch, overrides):
    call_count = {"n": 0}

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        call_count["n"] += 1
        _write_metrics(argv, **overrides)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    baseline_metrics, results = run_all_scenarios(
        _identity(), _specs(), str(tmp_path / "scenarios_out"),
        strategies_dir="backend/signals/strategies",
    )

    # Only the baseline subprocess ran — the two stressed specs never launched.
    assert call_count["n"] == 1
    assert results == []
    assert baseline_metrics.total_trades == overrides["total_trades"]
    assert baseline_metrics.total_pnl == overrides["total_pnl"]


def test_stressed_replays_run_when_baseline_healthy(tmp_path, monkeypatch):
    call_count = {"n": 0}

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        call_count["n"] += 1
        _write_metrics(argv, total_trades=5, total_pnl=10.0)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    baseline_metrics, results = run_all_scenarios(
        _identity(), _specs(), str(tmp_path / "scenarios_out"),
        strategies_dir="backend/signals/strategies",
    )

    assert call_count["n"] == 3  # baseline + 2 scenarios
    assert len(results) == 2
