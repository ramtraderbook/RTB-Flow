"""Tests for the zero-baseline-slippage stress guard in `scenarios/runner.py`
(judgment-day round 1, FIX 3).

A slippage-multiplied stress (`spec.slippage_multiplier != 1.0`) is a
bit-exact no-op when `baseline_slippage_pct == 0` -- the execution haircut
is linear in slippage_pct, so `0 * multiplier == 0` regardless of the
multiplier. This is the exact class of silent-no-op bug fixed for C1,
re-opened via a different entry point (the scenario runner rather than the
CLI wiring) -- `run_scenario` must fail loud instead of silently reporting a
scenario that never actually stressed anything.
"""

from __future__ import annotations

import pytest

from backend_nautilus.analysis.scenarios.contracts import (
    ScenarioError,
    ScenarioRunIdentity,
    ScenarioSpec,
)
from backend_nautilus.analysis.scenarios.runner import run_scenario


def _identity(*, baseline_slippage_pct: float) -> ScenarioRunIdentity:
    return ScenarioRunIdentity(
        strategy="momentum_long",
        date_from="2026-02-13",
        date_to="2026-02-22",
        capital=500.0,
        leverage=5,
        baseline_fees_pct=0.055,
        baseline_slippage_pct=baseline_slippage_pct,
    )


def test_slippage_stress_with_zero_baseline_raises_scenario_error(tmp_path):
    identity = _identity(baseline_slippage_pct=0.0)
    spec = ScenarioSpec(name="slippage_5x", fees_multiplier=1.0, slippage_multiplier=5.0)

    with pytest.raises(ScenarioError, match="no-op"):
        run_scenario(
            spec,
            identity,
            str(tmp_path / "slippage_5x"),
            str(tmp_path),
            strategies_dir="backend/signals/strategies",
        )


def test_fee_only_stress_with_zero_baseline_slippage_does_not_raise_guard(tmp_path, monkeypatch):
    """The guard is scoped to SLIPPAGE stress only -- a fee-only stress
    (slippage_multiplier == 1.0) must not be blocked just because baseline
    slippage happens to be 0."""
    import subprocess

    from backend_nautilus.backtest.metrics import BacktestMetrics
    import json
    import os

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        output_dir = argv[argv.index("--output") + 1]
        os.makedirs(output_dir, exist_ok=True)
        slippage_pct = float(argv[argv.index("--slippage-pct") + 1])
        fees_pct = float(argv[argv.index("--fees-pct") + 1])
        total_pnl = 5.0
        hc = BacktestMetrics.execution_haircut([], slippage_pct, 500.0)
        metrics = {
            "capital": 500.0,
            "strategy": "momentum_long",
            "date_from": "2026-02-13",
            "date_to": "2026-02-22",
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
        with open(os.path.join(output_dir, "metrics.json"), "w", encoding="utf-8") as fh:
            json.dump(metrics, fh)
        with open(os.path.join(output_dir, "trades.json"), "w", encoding="utf-8") as fh:
            json.dump([], fh)
        with open(os.path.join(output_dir, "equity.json"), "w", encoding="utf-8") as fh:
            json.dump([], fh)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    identity = _identity(baseline_slippage_pct=0.0)
    spec = ScenarioSpec(name="fee_shock", fees_multiplier=2.0, slippage_multiplier=1.0)

    # Must not raise -- only the slippage axis is stressed-and-guarded.
    run_scenario(
        spec,
        identity,
        str(tmp_path / "fee_shock"),
        str(tmp_path),
        strategies_dir="backend/signals/strategies",
    )
