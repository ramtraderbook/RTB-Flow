"""Parity gate tests for Nautilus native execution mode."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from backend_nautilus.tests.fixtures.fixture_data import resolve_data_dir

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNNER = sys.executable
STRATEGY = "05152026_diagnostic_vwap_tap_fidelity"
DAY = "2026-03-10"
MAX_TICKS = 10_000
REQUIRED_DATA_FILES = (f"btcusdt/aggTrades/{DAY}.parquet",)
DATA_DIR = resolve_data_dir(REQUIRED_DATA_FILES)
AGG_TRADES = DATA_DIR / "btcusdt" / "aggTrades" / f"{DAY}.parquet"


def test_compat_vs_native_reconciliation_report_single_day():
    with tempfile.TemporaryDirectory() as tmpdir:
        cmd = [
            RUNNER,
            "scripts/run_backtest_nautilus.py",
            "--strategy", STRATEGY,
            "--from", DAY,
            "--to", DAY,
            "--planner-mode", "warn",
            "--max-ticks", str(MAX_TICKS),
            "--execution-mode", "nautilus_trade_fill",
            "--allow-native-experimental",
            "--fees-pct", "0.055",
            "--data-dir", str(DATA_DIR),
            "--parity-report",
            "--output", tmpdir,
        ]
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([str(PROJECT_ROOT), env.get("PYTHONPATH", "")])

        result = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=360,
            env=env,
        )

        assert result.returncode == 0, result.stderr[-2000:]
        metrics = json.loads((Path(tmpdir) / "metrics.json").read_text(encoding="utf-8"))
        report = metrics.get("parity_report")

        assert report is not None
        assert report["requested"] is True
        assert report["baseline_execution_mode"] == "compat_fixed_slippage"
        assert report["status"] in {"pass", "warning"}, report
        assert report["checks"]["trade_count"]["ok"] is True
        assert report["checks"]["win_rate"]["ok"] is True
        assert "total_pnl" in report["checks"]
        assert "total_fees" in report["checks"]
