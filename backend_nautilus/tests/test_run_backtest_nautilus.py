"""Tests for scripts/run_backtest_nautilus.py CLI.

Smoke tests that validate:
  1. --help flag works and exits 0.
  2. Invalid strategy arg exits with clear error.
  3. End-to-end run on 2026-03-10 (diagnostic strategy) produces output.
  4. Output directory contains expected files.
  5. Metrics are structurally sound (not verifying exact values).

Run with nautilus venv from project root:
    cd C:/Users/ramir/Desktop/RTB-Flow-nautilus
    .venv-nautilus/Scripts/python.exe -m pytest \\
        backend_nautilus/tests/test_run_backtest_nautilus.py -v -s
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

# ── Paths ─────────────────────────────────────────────────────────────────────
MASTER_ROOT   = Path("C:/Users/ramir/Desktop/RTB-Flow-v1.0")
NAUTILUS_ROOT = Path("C:/Users/ramir/Desktop/RTB-Flow-nautilus")
CLI_SCRIPT    = MASTER_ROOT / "scripts" / "run_backtest_nautilus.py"
DATA_DIR      = MASTER_ROOT / "data"
STRAT_DIR     = MASTER_ROOT / "backend" / "signals" / "strategies"
DIAG_STRATEGY = "05152026_diagnostic_vwap_tap_fidelity"
TEST_DAY      = "2026-03-10"
AGG_TRADES    = DATA_DIR / "btcusdt" / "aggTrades" / f"{TEST_DAY}.parquet"

# Python executable — prefer current interpreter (should be venv-nautilus)
PYTHON = sys.executable


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def tmp_output(tmp_path_factory):
    """Temporary output directory shared across all tests in this module."""
    return str(tmp_path_factory.mktemp("nautilus_test_output"))


# ── Smoke tests ───────────────────────────────────────────────────────────────

def test_cli_help():
    """--help must exit 0 and print usage."""
    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT), "--help"],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, f"--help exited {result.returncode}:\n{result.stderr}"
    assert "strategy" in result.stdout.lower(), (
        f"--help output missing 'strategy':\n{result.stdout[:500]}"
    )
    assert "from" in result.stdout.lower(), (
        f"--help output missing 'from':\n{result.stdout[:500]}"
    )


def test_cli_invalid_strategy():
    """Non-existent strategy should exit non-zero with a clear error."""
    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT),
         "--strategy", "__definitely_not_a_real_strategy_xyz__",
         "--from", TEST_DAY,
         "--to",   TEST_DAY],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0, (
        f"Expected non-zero exit for invalid strategy, got 0.\n"
        f"stdout: {result.stdout[:300]}\nstderr: {result.stderr[:300]}"
    )
    combined = (result.stdout + result.stderr).lower()
    assert "not found" in combined or "error" in combined, (
        f"Expected error message, got:\n{result.stdout[:300]}\n{result.stderr[:300]}"
    )


def test_cli_invalid_date_format():
    """Malformed date should exit non-zero."""
    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT),
         "--strategy", DIAG_STRATEGY,
         "--from", "not-a-date",
         "--to",   TEST_DAY],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0, (
        f"Expected non-zero exit for invalid date, got 0.\n"
        f"stdout: {result.stdout[:300]}"
    )


# ── End-to-end test ───────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def cli_run_result(tmp_output):
    """Run CLI over 2026-03-10 and return (returncode, output_dir)."""
    if not AGG_TRADES.exists():
        pytest.skip(f"aggTrades not found: {AGG_TRADES}")

    result = subprocess.run(
        [PYTHON, str(CLI_SCRIPT),
         "--strategy", DIAG_STRATEGY,
         "--from",     TEST_DAY,
         "--to",       TEST_DAY,
         "--capital",  "500",
         "--leverage", "5",
         "--output",   tmp_output],
        capture_output=True, text=True, timeout=600,
        cwd=str(NAUTILUS_ROOT),
    )
    return result, tmp_output


def test_cli_exits_zero(cli_run_result):
    """Full run must exit with code 0."""
    result, _ = cli_run_result
    assert result.returncode == 0, (
        f"CLI exited {result.returncode}\n"
        f"STDOUT:\n{result.stdout[-1000:]}\n"
        f"STDERR:\n{result.stderr[-1000:]}"
    )


def test_output_files_created(cli_run_result):
    """Output directory must contain trades.json, metrics.json, equity.json, report.txt."""
    _, out_dir = cli_run_result
    for fname in ("trades.json", "metrics.json", "equity.json", "report.txt"):
        path = os.path.join(out_dir, fname)
        assert os.path.exists(path), f"Missing output file: {path}"
        assert os.path.getsize(path) > 0, f"Output file is empty: {path}"


def test_metrics_structure(cli_run_result):
    """metrics.json must have expected keys with correct types."""
    _, out_dir = cli_run_result
    with open(os.path.join(out_dir, "metrics.json"), encoding="utf-8") as f:
        m = json.load(f)

    required_keys = [
        "initial_capital", "final_capital", "total_trades",
        "win_rate", "profit_factor", "total_pnl", "total_pnl_pct",
        "max_drawdown_pct", "sharpe_ratio",
    ]
    for key in required_keys:
        assert key in m, f"Missing key in metrics.json: '{key}'"

    # Types
    assert isinstance(m["total_trades"], int), "total_trades should be int"
    assert isinstance(m["win_rate"], (int, float)), "win_rate should be numeric"
    assert 0.0 <= m["win_rate"] <= 100.0, f"win_rate out of range: {m['win_rate']}"
    assert m["initial_capital"] == pytest.approx(500.0), (
        f"initial_capital mismatch: {m['initial_capital']}"
    )
    assert m["final_capital"] > 0, "final_capital should be positive"
    assert m["max_drawdown_pct"] >= 0, f"max_drawdown_pct should be >= 0: {m['max_drawdown_pct']}"


def test_trades_structure(cli_run_result):
    """trades.json must be a list; if non-empty, each entry has required fields."""
    _, out_dir = cli_run_result
    with open(os.path.join(out_dir, "trades.json"), encoding="utf-8") as f:
        trades = json.load(f)

    assert isinstance(trades, list), "trades.json should be a JSON array"

    required_fields = ["direction", "entry_time", "pnl_net"]
    for i, t in enumerate(trades):
        assert isinstance(t, dict), f"Trade #{i} is not a dict"
        for field in required_fields:
            assert field in t, f"Trade #{i} missing field '{field}'"
        assert t["direction"] in ("LONG", "SHORT"), (
            f"Trade #{i} invalid direction: {t['direction']}"
        )

    print(f"\n[CLI test] Trades captured: {len(trades)}")
    if trades:
        pnls = [t.get("pnl_net", 0) or 0 for t in trades]
        print(f"[CLI test] PnL: total={sum(pnls):.2f}, min={min(pnls):.2f}, max={max(pnls):.2f}")


def test_equity_curve_structure(cli_run_result):
    """equity.json must be a list with equity values."""
    _, out_dir = cli_run_result
    with open(os.path.join(out_dir, "equity.json"), encoding="utf-8") as f:
        equity = json.load(f)

    assert isinstance(equity, list), "equity.json should be a JSON array"

    for i, point in enumerate(equity):
        assert isinstance(point, dict), f"Equity point #{i} is not a dict"
        assert "equity" in point, f"Equity point #{i} missing 'equity'"
        assert point["equity"] > 0, f"Equity point #{i} has non-positive equity"


def test_report_txt_content(cli_run_result):
    """report.txt must mention key sections."""
    _, out_dir = cli_run_result
    with open(os.path.join(out_dir, "report.txt"), encoding="utf-8") as f:
        content = f.read()

    assert "Nautilus" in content, "report.txt should mention 'Nautilus'"
    assert DIAG_STRATEGY in content, f"report.txt should mention strategy name"
    assert "Win Rate" in content, "report.txt should include Win Rate"
    assert "PnL" in content, "report.txt should include PnL"
