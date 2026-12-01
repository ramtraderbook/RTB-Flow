"""Tests de `scenarios/runner.py` — stale-artifact hardening (Fase 6C fix).

Cubre las dos mitigaciones de FIX 1:
  (a) el nombre del directorio por-escenario refleja el multiplicador REAL
      pedido, no un literal hardcodeado `slippage_5x`/`fee_shock`.
  (b) un cleanup scoped (rmtree) del directorio de cada escenario ANTES de
      su replay garantiza que un `metrics.json` viejo/stale nunca sobreviva
      a un rerun con distintos multiplicadores.
"""

from __future__ import annotations

import json
import os
import subprocess

from backend_nautilus.analysis.scenarios.contracts import ScenarioRunIdentity, ScenarioSpec
from backend_nautilus.analysis.scenarios.runner import run_all_scenarios
from backend_nautilus.backtest.metrics import BacktestMetrics


def _write_metrics(argv, **overrides):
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


def test_scenario_dir_name_reflects_actual_multiplier(tmp_path, monkeypatch):
    """A default slippage_multiplier=5 scenario writes into a DIFFERENT dir
    than a custom slippage_multiplier=10 one — no shared `slippage_5x/`."""
    captured_output_dirs = []

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        output_dir = argv[argv.index("--output") + 1]
        captured_output_dirs.append(output_dir)
        _write_metrics(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    custom_spec = [ScenarioSpec(name="slippage_5x", fees_multiplier=1.0, slippage_multiplier=10.0)]
    run_all_scenarios(
        _identity(), custom_spec, str(tmp_path / "scenarios_out"),
        strategies_dir="backend/signals/strategies",
    )

    scenario_dirs = [d for d in captured_output_dirs if "baseline" not in d]
    assert len(scenario_dirs) == 1
    dir_name = os.path.basename(scenario_dirs[0])
    assert "x10" in dir_name
    assert dir_name != "slippage_5x"


def test_stale_scenario_dir_is_cleaned_before_rerun(tmp_path, monkeypatch):
    """A leftover file in a scenario's output dir from a prior run must be
    gone by the time the fresh replay writes into it — proves the pre-run
    scoped cleanup ran before the subprocess launch."""
    output_root = str(tmp_path / "scenarios_out")
    spec = ScenarioSpec(name="fee_shock", fees_multiplier=2.0, slippage_multiplier=1.0)

    # Simulate a prior run's leftover directory (e.g. a stale metrics.json
    # from a run with a DIFFERENT multiplier that happened to reuse this
    # exact dir name, or any other leftover artifact).
    stale_dir = os.path.join(output_root, "fee_shock_x2")
    os.makedirs(stale_dir, exist_ok=True)
    stale_marker = os.path.join(stale_dir, "stale_marker.txt")
    with open(stale_marker, "w", encoding="utf-8") as fh:
        fh.write("leftover from a previous run")

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_metrics(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    run_all_scenarios(
        _identity(), [spec], output_root,
        strategies_dir="backend/signals/strategies",
    )

    assert not os.path.exists(stale_marker), "stale artifact must be removed before the fresh replay"
    assert os.path.isfile(os.path.join(stale_dir, "metrics.json"))
