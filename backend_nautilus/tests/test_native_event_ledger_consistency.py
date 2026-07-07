"""Self-consistency gates for Nautilus-native event-ledger output."""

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


def test_native_event_ledger_output_is_self_consistent():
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
            "--fees-pct", "0.055",
            "--data-dir", str(DATA_DIR),
            "--output", tmpdir,
        ]
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([str(PROJECT_ROOT), env.get("PYTHONPATH", "")])
        result = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=300,
            env=env,
        )

        assert result.returncode == 0, result.stderr[-2000:]
        metrics = json.loads((Path(tmpdir) / "metrics.json").read_text(encoding="utf-8"))
        trades = json.loads((Path(tmpdir) / "trades.json").read_text(encoding="utf-8"))
        equity = json.loads((Path(tmpdir) / "equity.json").read_text(encoding="utf-8"))

    closed = [trade for trade in trades if trade.get("status") != "OPEN"]
    assert metrics["_source"] == "event_ledger"
    assert metrics["native_open_trades"] == 0
    assert metrics["total_trades"] == len(closed)
    assert len(equity) >= 1
    assert all(point.get("equity") is not None for point in equity)
    assert all((trade.get("duration_seconds") or 0) >= 0 for trade in closed)
    assert metrics["final_capital"] == equity[-1]["equity"]
    assert metrics["total_pnl"] == metrics["final_capital"] - metrics["initial_capital"]
    # metrics.total_fees sums fees across ALL ledger rows, including the end-of-data
    # synthetic close — which is EXCLUDED from the persisted trades.json (the writer
    # drops it). Reconcile against the ledger, not the persisted rows: with no
    # open-at-EOD position (native_open_trades == 0) the two match exactly; otherwise
    # total_fees legitimately EXCEEDS the persisted sum by the EOD entry fee(s), a
    # real charged cost that stays in total_fees.
    persisted_fee_sum = sum(
        (float(str(trade.get("entry_fee") or 0).split()[0]) + float(str(trade.get("exit_fee") or 0).split()[0]))
        for trade in closed
    )
    if metrics["native_open_trades"] == 0:
        assert metrics["total_fees"] == persisted_fee_sum
    else:
        assert metrics["total_fees"] >= persisted_fee_sum
