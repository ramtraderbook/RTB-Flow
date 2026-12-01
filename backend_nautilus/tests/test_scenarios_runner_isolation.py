"""Tests de aislamiento de `scenarios/runner.py` — todo va a tmp_path, nunca a results/."""

from __future__ import annotations

import json
import os
import subprocess

from backend_nautilus.analysis.scenarios.contracts import ScenarioRunIdentity, ScenarioSpec
from backend_nautilus.analysis.scenarios.runner import run_all_scenarios
from backend_nautilus.backtest.metrics import BacktestMetrics

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_REAL_RESULTS_DIR = os.path.join(_REPO_ROOT, "results")


def _write_synthetic_outputs_matching_argv(argv, **overrides):
    output_dir = argv[argv.index("--output") + 1]
    strategy = argv[argv.index("--strategy") + 1]
    date_from = argv[argv.index("--from") + 1]
    date_to = argv[argv.index("--to") + 1]
    # WU2 (fix/fill-fidelity-prompt6): read back the ACTUAL requested slippage/
    # fees from argv so guard #4 passes by default.
    slippage_pct = float(argv[argv.index("--slippage-pct") + 1])
    fees_pct = float(argv[argv.index("--fees-pct") + 1])
    os.makedirs(output_dir, exist_ok=True)
    total_pnl = 5.0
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


def test_all_outputs_written_under_tmp_path_never_under_results(tmp_path, monkeypatch):
    before = set(os.listdir(_REAL_RESULTS_DIR)) if os.path.isdir(_REAL_RESULTS_DIR) else set()

    captured_output_dirs = []

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        output_dir = argv[argv.index("--output") + 1]
        captured_output_dirs.append(output_dir)
        _write_synthetic_outputs_matching_argv(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    output_root = str(tmp_path / "scenarios_out")
    specs = [ScenarioSpec(name="fee_shock", fees_multiplier=2.0, slippage_multiplier=1.0)]
    run_all_scenarios(_identity(), specs, output_root, strategies_dir="backend/signals/strategies")

    for d in captured_output_dirs:
        assert str(tmp_path) in os.path.abspath(d), f"output dir escaped tmp_path: {d}"

    after = set(os.listdir(_REAL_RESULTS_DIR)) if os.path.isdir(_REAL_RESULTS_DIR) else set()
    assert after == before, "run_all_scenarios must never write under the real results/ dir"
