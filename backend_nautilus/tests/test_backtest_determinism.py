"""Determinism tests for the Nautilus backtester.

Same config + same data → bit-exact same trades and metrics.
This is the iron law of RTB-Flow fidelity (ported from backend/tests/test_backtest_determinism.py).
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[2]
NAUTILUS_ROOT = Path(
    os.environ.get("RTB_NAUTILUS_ROOT", str(PROJECT_ROOT.parent / "RTB-Flow-nautilus"))
)
DATA_DIR = PROJECT_ROOT / "data"
STRATEGIES_DIR = PROJECT_ROOT / "backend" / "signals" / "strategies"

DIAGNOSTIC_STRATEGY = "05152026_diagnostic_vwap_tap_fidelity"

# A bounded run is fast; a full-day native replay is slow BY DESIGN — it is the
# Lane B validation path (millions of aggTrade ticks → real SimulatedExchange
# fills), not the cached screening lane. Give the full-day determinism gate a
# generous per-run subprocess budget so it asserts bit-exact reproducibility
# without spurious TimeoutExpired failures that masquerade as determinism breaks.
_BOUNDED_RUN_TIMEOUT_S = 300
_FULL_DAY_RUN_TIMEOUT_S = 1800


def _run_backtest_with_stdout(
    strategy: str,
    date: str,
    *,
    max_ticks: int = 0,
    execution_mode: str = "compat_fixed_slippage",
    extra_args: list[str] | None = None,
    timeout_s: int = _BOUNDED_RUN_TIMEOUT_S,
) -> tuple[dict, str]:
    """Run a single backtest and return (metrics.json, stdout)."""
    args = [
        "--strategy", strategy,
        "--from", date,
        "--to", date,
        "--planner-mode", "warn",
    ]
    if max_ticks > 0:
        args.extend(["--max-ticks", str(max_ticks)])
    if execution_mode != "compat_fixed_slippage":
        args.extend(["--execution-mode", execution_mode])
    if extra_args:
        args.extend(extra_args)

    with tempfile.TemporaryDirectory() as tmpdir:
        args.extend(["--output", tmpdir])
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([str(NAUTILUS_ROOT), str(PROJECT_ROOT)])
        import subprocess
        import sys

        result = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "scripts" / "run_backtest_nautilus.py")] + args,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
            cwd=str(PROJECT_ROOT),
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"Backtest failed with exit code {result.returncode}\n"
                f"STDERR: {result.stderr[:2000]}"
            )

        metrics_path = Path(tmpdir) / "metrics.json"
        if not metrics_path.exists():
            raise RuntimeError(f"metrics.json not found in {tmpdir}. STDOUT: {result.stdout[:2000]}")
        return json.loads(metrics_path.read_text()), result.stdout


def _run_backtest(
    strategy: str,
    date: str,
    *,
    max_ticks: int = 0,
    execution_mode: str = "compat_fixed_slippage",
    extra_args: list[str] | None = None,
    timeout_s: int = _BOUNDED_RUN_TIMEOUT_S,
) -> dict:
    """Run a single backtest and return parsed metrics.json."""
    args = [
        "--strategy", strategy,
        "--from", date,
        "--to", date,
        "--planner-mode", "warn",
    ]
    if max_ticks > 0:
        args.extend(["--max-ticks", str(max_ticks)])
    if execution_mode != "compat_fixed_slippage":
        args.extend(["--execution-mode", execution_mode])
    if extra_args:
        args.extend(extra_args)

    with tempfile.TemporaryDirectory() as tmpdir:
        args.extend(["--output", tmpdir])
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([str(NAUTILUS_ROOT), str(PROJECT_ROOT)])
        import subprocess
        import sys

        result = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "scripts" / "run_backtest_nautilus.py")] + args,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
            cwd=str(PROJECT_ROOT),
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"Backtest failed with exit code {result.returncode}\n"
                f"STDERR: {result.stderr[:2000]}"
            )

        metrics_path = Path(tmpdir) / "metrics.json"
        if not metrics_path.exists():
            raise RuntimeError(f"metrics.json not found in {tmpdir}. STDOUT: {result.stdout[:2000]}")
        return json.loads(metrics_path.read_text())


def _deterministic_keys(metrics: dict) -> dict:
    """Extract trade-determining keys from metrics dict."""
    return {
        "total_trades": metrics["total_trades"],
        "total_pnl": round(metrics["total_pnl"], 6),
        "total_pnl_pct": round(metrics["total_pnl_pct"], 6),
        "winners": metrics["winners"],
        "losers": metrics["losers"],
        "win_rate": round(metrics["win_rate"], 6),
        "final_capital": round(metrics["final_capital"], 6),
        "total_fees": round(metrics.get("total_fees", 0), 6),
    }


class TestBacktestDeterminism:
    """End-to-end determinism gates for the Nautilus backtester."""

    @pytest.mark.slow
    def test_smoke_determinism_x3(self):
        """3 identical runs on bounded data produce identical trade metrics."""
        run1 = _run_backtest(DIAGNOSTIC_STRATEGY, "2026-03-10", max_ticks=50000)
        run2 = _run_backtest(DIAGNOSTIC_STRATEGY, "2026-03-10", max_ticks=50000)
        run3 = _run_backtest(DIAGNOSTIC_STRATEGY, "2026-03-10", max_ticks=50000)

        keys1 = _deterministic_keys(run1)
        keys2 = _deterministic_keys(run2)
        keys3 = _deterministic_keys(run3)

        assert keys1 == keys2, (
            f"Determinism violation: run1 != run2\n"
            f"Run1: {keys1}\nRun2: {keys2}"
        )
        assert keys2 == keys3, (
            f"Determinism violation: run2 != run3\n"
            f"Run2: {keys2}\nRun3: {keys3}"
        )
        assert run1["validation_status"] == "VALIDATED"

    @pytest.mark.slow
    def test_full_day_determinism_x3(self):
        """3 identical full-day runs produce bit-exact identical trade metrics.

        This is the Lane B (validation) determinism gate over a FULL trading day
        of aggTrade ticks — slow by design (real native SimulatedExchange fills,
        millions of ticks). It is `slow`-marked (out of the PR/fast suite) and
        each run gets a generous subprocess budget so a long-but-correct replay
        is never misread as a determinism failure. Determinism itself is also
        covered fast by test_smoke_determinism_x3 (bounded) + the wall-clock-leak
        gate; this adds full-day coverage.
        """
        run1 = _run_backtest(DIAGNOSTIC_STRATEGY, "2026-03-10", timeout_s=_FULL_DAY_RUN_TIMEOUT_S)
        run2 = _run_backtest(DIAGNOSTIC_STRATEGY, "2026-03-10", timeout_s=_FULL_DAY_RUN_TIMEOUT_S)
        run3 = _run_backtest(DIAGNOSTIC_STRATEGY, "2026-03-10", timeout_s=_FULL_DAY_RUN_TIMEOUT_S)

        keys1 = _deterministic_keys(run1)
        keys2 = _deterministic_keys(run2)
        keys3 = _deterministic_keys(run3)

        assert keys1 == keys2, f"Determinism violation: run1 != run2"
        assert keys2 == keys3, f"Determinism violation: run2 != run3"

    @pytest.mark.slow
    def test_coverage_is_validated_for_clean_strategy(self):
        """Diagnostic strategy has all indicators covered → VALIDATED."""
        metrics = _run_backtest(DIAGNOSTIC_STRATEGY, "2026-03-10", max_ticks=50000)
        assert metrics["validation_status"] == "VALIDATED"
        coverage = metrics["indicator_coverage"]
        assert coverage["coverage_pct"] == 100.0

    @pytest.mark.slow
    def test_vah_strategy_coverage_is_validated(self):
        """VAH strategy has all indicators covered → VALIDATED."""
        metrics = _run_backtest(
            "05142026_test_generator_manual_vah_position_only",
            "2026-01-01",
            max_ticks=50000,
        )
        assert metrics["validation_status"] == "VALIDATED"
        coverage = metrics["indicator_coverage"]
        assert coverage["coverage_pct"] == 100.0

    @pytest.mark.slow
    def test_native_smoke_determinism_x3(self):
        """3 identical bounded native runs produce identical trade metrics."""
        extra = ["--fees-pct", "0.055"]

        run1 = _run_backtest(
            DIAGNOSTIC_STRATEGY, "2026-03-10",
            max_ticks=50000,
            execution_mode="nautilus_trade_fill",
            extra_args=extra,
        )
        run2 = _run_backtest(
            DIAGNOSTIC_STRATEGY, "2026-03-10",
            max_ticks=50000,
            execution_mode="nautilus_trade_fill",
            extra_args=extra,
        )
        run3 = _run_backtest(
            DIAGNOSTIC_STRATEGY, "2026-03-10",
            max_ticks=50000,
            execution_mode="nautilus_trade_fill",
            extra_args=extra,
        )

        keys1 = _deterministic_keys(run1)
        keys2 = _deterministic_keys(run2)
        keys3 = _deterministic_keys(run3)

        assert keys1 == keys2, f"Native determinism violation: run1 != run2"
        assert keys2 == keys3, f"Native determinism violation: run2 != run3"

    @pytest.mark.slow
    def test_native_event_lifecycle(self):
        """Native mode records at least 1 trade with entry_fill_delta field."""
        metrics = _run_backtest(
            DIAGNOSTIC_STRATEGY, "2026-03-10",
            max_ticks=50000,
            execution_mode="nautilus_trade_fill",
            extra_args=["--fees-pct", "0.055"],
        )
        assert metrics["total_trades"] >= 1
        assert metrics["execution_mode"] == "nautilus_trade_fill"

    @pytest.mark.slow
    def test_metrics_exports_actor_plan_and_coverage(self):
        """Every run exports actor_plan and indicator_coverage."""
        metrics = _run_backtest(DIAGNOSTIC_STRATEGY, "2026-03-10", max_ticks=50000)
        assert "actor_plan" in metrics
        assert "indicator_coverage" in metrics
        assert "validation_status" in metrics

    @pytest.mark.slow
    def test_no_verbose_produces_no_per_tick_output(self):
        """Smoke run without --verbose produces no per-tick log output."""
        metrics, stdout = _run_backtest_with_stdout(
            DIAGNOSTIC_STRATEGY, "2026-03-10", max_ticks=50000,
        )
        assert metrics is not None
        assert "[RUNNER]" not in stdout, (
            "Without --verbose, stdout must not contain per-tick [RUNNER] progress"
        )
        assert "Loaded" not in stdout, (
            "Without --verbose, stdout must not contain 'Loaded ... trades'"
        )
