"""Tests de `wfo/fold_runner.py::run_segment` — pre-clean hardening (G5,
judgment-day round 1).

`run_segment` used `os.makedirs(output_dir, exist_ok=True)` with NO
pre-clean, unlike `scenarios/runner.py` which `_scoped_rmtree`s each
scenario dir before its replay. A stale `metrics.json` from a prior run of
the same window could otherwise survive if the fresh subprocess somehow
failed to overwrite it (or a caller reused a dir). This test locks the
same scoped-rmtree hardening onto `run_segment` directly (scenarios/WFO
`run_fold` both funnel through this one seam).
"""

from __future__ import annotations

import json
import os
import subprocess

import pytest

from backend_nautilus.analysis.wfo.contracts import WfoError
from backend_nautilus.analysis.wfo.fold_runner import run_segment
from backend_nautilus.backtest.metrics import BacktestMetrics


def _write_synthetic_outputs_matching_argv(argv, omit=(), **overrides):
    output_dir = argv[argv.index("--output") + 1]
    strategy = argv[argv.index("--strategy") + 1]
    date_from = argv[argv.index("--from") + 1]
    date_to = argv[argv.index("--to") + 1]
    # WU2 (fix/fill-fidelity-prompt6): read back the ACTUAL requested slippage/fees
    # from argv so guard #4 (metrics.json cross-check) passes by default.
    slippage_pct = float(argv[argv.index("--slippage-pct") + 1])
    fees_pct = float(argv[argv.index("--fees-pct") + 1])
    os.makedirs(output_dir, exist_ok=True)
    total_pnl = 5.0
    # WU1: default fixture carries the post-hoc execution haircut so this stub
    # satisfies guard #3 (execution_haircut/total_pnl_haircut/total_pnl_pct_haircut
    # presence) by default. `**overrides` can drop/replace these to exercise the
    # missing-keys guard explicitly.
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
    for key in omit:
        metrics.pop(key, None)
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


def test_stale_file_in_output_dir_is_gone_after_run_segment(tmp_path, monkeypatch):
    output_dir = str(tmp_path / "fold_0_is")
    os.makedirs(output_dir, exist_ok=True)
    stale_marker = os.path.join(output_dir, "stale_marker.txt")
    with open(stale_marker, "w", encoding="utf-8") as fh:
        fh.write("leftover from a previous run")

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_outputs_matching_argv(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    run_segment(**_run_segment_kwargs(output_dir))

    assert not os.path.exists(stale_marker), "stale artifact must be removed before the fresh replay"
    assert os.path.isfile(os.path.join(output_dir, "metrics.json"))


def test_pre_clean_scoped_against_independent_out_root_raises_on_escape(tmp_path, monkeypatch):
    """Judgment-day round 2 (FIX 1) + round 3 discriminating fix: `run_segment`'s
    pre-clean must be scoped against an INDEPENDENT `out_root` (same pattern as
    `optimizer.py::_scoped_rmtree`), not `output_dir`'s own parent — scoping
    against its own parent is near-vacuous, since a bad `output_dir` derived
    from that same parent can never "escape" it.

    This test uses a REAL directory layout (no `os.path.realpath` monkeypatch)
    where `output_dir` is NOT a direct child of `out_root`: its actual parent
    (`tmp_path/somewhere_else`) is a sibling of `out_root`, fully outside it.
    Under the OLD buggy scoping (`dirname(output_dir)`), the allowed root would
    equal `output_dir`'s own parent and this would never raise. Under the fixed
    scoping (against the passed-in `out_root`), this must raise `WfoError`
    because `output_dir` resolves outside `out_root`.
    """

    def fail_if_called(*args, **kwargs):
        raise AssertionError("subprocess.run must never be called when the pre-clean scope check fails")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fail_if_called)

    out_root = str(tmp_path / "run_root")
    os.makedirs(out_root, exist_ok=True)
    output_dir = str(tmp_path / "somewhere_else" / "fold_0_is")
    os.makedirs(output_dir, exist_ok=True)

    with pytest.raises(WfoError, match="escapes allowed root"):
        run_segment(**_run_segment_kwargs(output_dir, out_root=out_root))


def test_missing_execution_haircut_raises_wfo_error(tmp_path, monkeypatch):
    """WU2 fidelity guard #3 (fix/fill-fidelity-prompt6, C1/H4/H5/M1/M5): a
    nautilus_trade_fill metrics.json WITHOUT total_pnl_haircut/execution_haircut
    is a stale/pre-WU1 artifact — run_segment MUST refuse it (fail-closed) rather
    than silently feeding un-haircut PnL into a WFO/scenario verdict, which would
    reintroduce the exact bug this fix closes (slippage stress becomes a no-op).
    """
    output_dir = str(tmp_path / "fold_0_is")

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_outputs_matching_argv(
            argv, omit=("execution_haircut", "total_pnl_haircut", "total_pnl_pct_haircut")
        )
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    with pytest.raises(WfoError, match="execution_haircut|total_pnl_haircut"):
        run_segment(**_run_segment_kwargs(output_dir))


def test_slippage_pct_mismatch_raises_wfo_error(tmp_path, monkeypatch):
    """WU2 fidelity guard #4: a metrics.json whose recorded slippage_pct does not
    match the value that was actually REQUESTED for this segment is a stale/reused
    artifact (e.g. a cell shared between a baseline and a stressed replay) — must
    raise, never silently accepted.
    """
    output_dir = str(tmp_path / "fold_0_is")

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        # requested slippage_pct is 0.01 (see _run_segment_kwargs default); write
        # back a mismatched value.
        _write_synthetic_outputs_matching_argv(argv, slippage_pct=0.09)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    with pytest.raises(WfoError, match="slippage_pct"):
        run_segment(**_run_segment_kwargs(output_dir))


def test_fees_pct_mismatch_raises_wfo_error(tmp_path, monkeypatch):
    output_dir = str(tmp_path / "fold_0_is")

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        # requested fees_pct is 0.055 (see _run_segment_kwargs default).
        _write_synthetic_outputs_matching_argv(argv, fees_pct=0.5)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    with pytest.raises(WfoError, match="fees_pct"):
        run_segment(**_run_segment_kwargs(output_dir))


def test_run_segment_returns_haircut_adjusted_total_pnl(tmp_path, monkeypatch):
    """WU2: SegmentMetrics.total_pnl/total_pnl_pct come from the haircut-adjusted
    figures (metrics.json["total_pnl_haircut"/"total_pnl_pct_haircut"]), and the
    raw pre-haircut values survive on total_pnl_raw/total_pnl_pct_raw."""
    output_dir = str(tmp_path / "fold_0_is")

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        _write_synthetic_outputs_matching_argv(
            argv,
            total_pnl=100.0,
            total_pnl_pct=20.0,
            total_pnl_haircut=97.5,
            total_pnl_pct_haircut=19.5,
            execution_haircut={
                "per_side_pct": 0.01,
                "roundtrip_bps": 2.0,
                "cost_usdt": 2.5,
                "model": "post_hoc_notional_bps",
                "applies_to": "fitness_ranking",
                "anomalous_rows": 0,
            },
        )
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    seg = run_segment(**_run_segment_kwargs(output_dir))

    assert seg.total_pnl == 97.5
    assert seg.total_pnl_pct == 19.5
    assert seg.total_pnl_raw == 100.0
    assert seg.total_pnl_pct_raw == 20.0
    assert seg.haircut_roundtrip_bps == 2.0
