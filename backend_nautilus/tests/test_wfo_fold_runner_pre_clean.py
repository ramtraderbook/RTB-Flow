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


def _write_synthetic_outputs_matching_argv(argv, **overrides):
    output_dir = argv[argv.index("--output") + 1]
    strategy = argv[argv.index("--strategy") + 1]
    date_from = argv[argv.index("--from") + 1]
    date_to = argv[argv.index("--to") + 1]
    os.makedirs(output_dir, exist_ok=True)
    metrics = {
        "capital": 500.0,
        "strategy": strategy,
        "date_from": date_from,
        "date_to": date_to,
        "execution_mode": "nautilus_trade_fill",
        "validation_status": "VALIDATED",
        "total_pnl_pct": 1.0,
        "total_pnl": 5.0,
        "total_trades": 3,
        "win_rate": 0.66,
        "sharpe_ratio": 0.4,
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
