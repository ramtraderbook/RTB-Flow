"""Tests for `wfo/fold_runner.py::run_segment` -- malformed-artifact guard
(judgment-day round 1, FIX 7).

`float(m["total_pnl_haircut"])` / `float(m["slippage_pct"])` on a
non-numeric value in metrics.json previously raised a raw ValueError/TypeError
instead of `WfoError`, inconsistent with this file's fail-CLOSED discipline
(every other guard in `run_segment` raises `WfoError` with a clear message).
"""

from __future__ import annotations

import json
import os
import subprocess

import pytest

from backend_nautilus.analysis.wfo.contracts import WfoError
from backend_nautilus.analysis.wfo.fold_runner import run_segment
from backend_nautilus.backtest.metrics import BacktestMetrics


def _write_synthetic_outputs_matching_argv(argv, **overrides):
    output_dir = argv[argv.index("--output") + 1]
    strategy = argv[argv.index("--strategy") + 1]
    date_from = argv[argv.index("--from") + 1]
    date_to = argv[argv.index("--to") + 1]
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


def _run_segment_kwargs(output_dir, out_root=None, **overrides):
    kwargs = dict(
        seg_from="2026-02-13",
        seg_to="2026-02-21",
        strategy="momentum_long",
        capital=500.0,
        leverage=5,
        slippage_pct=0.01,
        fees_pct=0.055,
        symbol="btcusdt",
        data_dir="data",
        strategies_dir="backend/signals/strategies",
        output_dir=output_dir,
        out_root=out_root if out_root is not None else os.path.dirname(output_dir),
        seconds_per_day=161.0,
        timeout_safety=3.0,
        fixed_overhead_s=600.0,
        python_exe="fake-python",
        fold_id=0,
        segment_label="is",
    )
    kwargs.update(overrides)
    return kwargs


def test_non_numeric_total_pnl_haircut_raises_wfo_error(tmp_path, monkeypatch):
    output_dir = str(tmp_path / "fold_0_is")

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_outputs_matching_argv(argv, total_pnl_haircut="not-a-number")
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    with pytest.raises(WfoError, match="malformed"):
        run_segment(**_run_segment_kwargs(output_dir))


def test_non_numeric_slippage_pct_raises_wfo_error(tmp_path, monkeypatch):
    output_dir = str(tmp_path / "fold_0_is")

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_outputs_matching_argv(argv, slippage_pct="not-a-number")
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    with pytest.raises(WfoError, match="malformed"):
        run_segment(**_run_segment_kwargs(output_dir))
