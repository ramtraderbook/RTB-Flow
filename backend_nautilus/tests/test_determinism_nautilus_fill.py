from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path


PROJECT_ROOT = Path("C:/Users/ramir/Desktop/RTB-Flow-v1.0")
RUNNER = "C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe"
STRATEGY = "05152026_diagnostic_vwap_tap_fidelity"
DAY = "2026-03-10"
MAX_TICKS = 10000


def _run_native_once() -> tuple[dict, list[dict]]:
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
            "--output", tmpdir,
        ]
        env = os.environ.copy()
        env["PYTHONPATH"] = f"{PROJECT_ROOT};{env.get('PYTHONPATH', '')}"
        result = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=180,
            env=env,
        )
        if result.returncode != 0:
            raise AssertionError(
                f"Native backtest failed ({result.returncode})\nSTDERR:\n{result.stderr[:2000]}"
            )

        metrics = json.loads((Path(tmpdir) / "metrics.json").read_text(encoding="utf-8"))
        trades = json.loads((Path(tmpdir) / "trades.json").read_text(encoding="utf-8"))
        return metrics, trades


def _stable_metrics(m: dict) -> dict:
    return {
        "execution_mode": m.get("execution_mode"),
        "total_trades": m.get("total_trades"),
        "total_pnl": m.get("total_pnl"),
        "total_pnl_pct": m.get("total_pnl_pct"),
        "final_capital": m.get("final_capital"),
        "winners": m.get("winners"),
        "losers": m.get("losers"),
        "total_fees": m.get("total_fees"),
    }


def test_determinism_triple_run_nautilus_trade_fill_bounded_1d():
    m1, t1 = _run_native_once()
    m2, t2 = _run_native_once()
    m3, t3 = _run_native_once()

    assert _stable_metrics(m1) == _stable_metrics(m2) == _stable_metrics(m3)
    assert t1 == t2 == t3
    assert m1.get("execution_mode") == "nautilus_trade_fill"
