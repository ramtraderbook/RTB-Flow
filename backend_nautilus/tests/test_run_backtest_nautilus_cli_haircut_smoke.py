"""L-test-i: end-to-end CLI subprocess smoke test for the execution-haircut
metrics keys (`execution_haircut`, `total_pnl_haircut`, `total_pnl_pct_haircut`,
`profit_factor_haircut`).

Every existing test of these keys either calls `BacktestMetrics` directly or
monkeypatches internals -- none of them invoke `scripts/run_backtest_nautilus.py`
AS A SUBPROCESS (the actual operator entry point, `--execution-mode
nautilus_trade_fill` default) and read back `metrics.json` from disk. This
closes that gap: a real one-day Replay Nautilus run, then assert the haircut
keys are present in the persisted `metrics.json`.

Follows the subprocess/env pattern used by
`backend_nautilus/tests/test_native_parity.py` and
`backend_nautilus/tests/test_backtest_determinism.py` (sys.executable +
PYTHONPATH env, cwd=PROJECT_ROOT, capture_output).

Skips CLEANLY (never fails) when the local `data/` tree lacks the required
aggTrades window for the probed day -- this is a deliberate, environment-only
skip (no synthetic data, no junction into the committed CI fixture dir): the
test only probes `data/` directly, not the `backend_nautilus/tests/fixtures/data`
fallback used by other parity tests, so it stays a pure smoke test of the local
dev/CI data tree.

Run (must use .venv-nautilus):
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_run_backtest_nautilus_cli_haircut_smoke.py -v
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
NAUTILUS_ROOT = Path(
    os.environ.get("RTB_NAUTILUS_ROOT", str(PROJECT_ROOT.parent / "RTB-Flow-nautilus"))
)
DATA_DIR = PROJECT_ROOT / "data"
STRATEGY = "05152026_diagnostic_vwap_tap_fidelity"
DAY = "2026-03-10"
AGG_TRADES = DATA_DIR / "btcusdt" / "aggTrades" / f"{DAY}.parquet"

RUN_TIMEOUT_S = 600


def _run_backtest_subprocess() -> tuple[dict, subprocess.CompletedProcess[str], str]:
    """Runs a one-day native (nautilus_trade_fill, default execution mode)
    Replay Nautilus subprocess and returns (metrics.json, completed process,
    output_dir_path)."""
    args = [
        "--strategy", STRATEGY,
        "--from", DAY,
        "--to", DAY,
        "--planner-mode", "warn",
    ]
    with tempfile.TemporaryDirectory() as tmpdir:
        args.extend(["--output", tmpdir])
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([str(NAUTILUS_ROOT), str(PROJECT_ROOT)])

        result = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "scripts" / "run_backtest_nautilus.py")] + args,
            capture_output=True,
            text=True,
            timeout=RUN_TIMEOUT_S,
            env=env,
            cwd=str(PROJECT_ROOT),
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"run_backtest_nautilus.py subprocess failed with exit code "
                f"{result.returncode}\nSTDERR: {result.stderr[-4000:]}"
            )

        metrics_path = Path(tmpdir) / "metrics.json"
        if not metrics_path.exists():
            raise RuntimeError(
                f"metrics.json not found in {tmpdir}. STDOUT: {result.stdout[-2000:]}"
            )
        metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
        return metrics, result, tmpdir


@pytest.mark.skipif(
    not AGG_TRADES.exists(),
    reason=(
        f"aggTrades fixture data absent at {AGG_TRADES} -- local data/ tree lacks "
        "the probed window. This is a clean, expected skip (not a failure) on any "
        "clone without downloaded historical data (e.g. a fresh worktree)."
    ),
)
def test_metrics_json_carries_haircut_keys_via_cli_subprocess():
    """Real one-day native Replay Nautilus subprocess must persist the
    execution-haircut metrics keys in metrics.json -- the actual operator
    entry point, not a direct BacktestMetrics call."""
    metrics, _result, _tmpdir = _run_backtest_subprocess()

    assert "execution_haircut" in metrics, (
        "metrics.json missing 'execution_haircut' -- native runs must always "
        "carry the post-hoc execution-quality haircut breakdown."
    )
    assert "total_pnl_haircut" in metrics
    assert "total_pnl_pct_haircut" in metrics
    assert isinstance(metrics["execution_haircut"], dict)
    assert isinstance(metrics["total_pnl_haircut"], (int, float))
    assert isinstance(metrics["total_pnl_pct_haircut"], (int, float))

    total_trades = int(metrics.get("total_trades", 0) or 0)
    if total_trades > 0:
        assert "profit_factor_haircut" in metrics, (
            "profit_factor_haircut must be present whenever the run produced "
            "at least one scored trade (default --slippage-pct 0.01 > 0)."
        )
