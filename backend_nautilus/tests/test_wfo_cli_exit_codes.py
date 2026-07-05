"""Tests de exit codes de `scripts/run_wfo_nautilus.py` (G10, judgment-day
round 1) — semantic exit codes consistent with `run_scenarios_nautilus.py`:
PASS=0, WARNING=4, FAIL=1, abort/error=5, argparse error=2.

Mocks `run_fold` at module level, mirrors
`test_scenarios_cli_exit_codes.py`'s stubbing approach.
"""

from __future__ import annotations

import importlib.util
import os

import pytest

_SCRIPT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "scripts",
    "run_wfo_nautilus.py",
)


def _load_cli_module():
    spec = importlib.util.spec_from_file_location("run_wfo_nautilus_under_test_exit", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seg(total_pnl_pct: float):
    from backend_nautilus.analysis.wfo.contracts import SegmentMetrics

    return SegmentMetrics(
        total_pnl_pct=total_pnl_pct,
        total_pnl=total_pnl_pct * 5.0,
        total_trades=5,
        win_rate=0.5,
        sharpe_ratio=0.3,
        execution_mode="nautilus_trade_fill",
        validation_status="VALIDATED",
        source_dir="/tmp/seg",
    )


def _fold_result(fold_id, is_pnl, oos_pnl):
    from backend_nautilus.analysis.wfo.contracts import FoldResult

    return FoldResult(
        fold_id=fold_id,
        is_metrics=_seg(is_pnl),
        oos_metrics=_seg(oos_pnl),
        decay_pct=0.0,
        is_window=["2026-02-13", "2026-02-21"],
        oos_window=["2026-02-23", "2026-02-27"],
        gap_days=2,
    )


def _run_cli_with_stubbed_folds(monkeypatch, tmp_path, fold_pnls):
    cli = _load_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)

    call_count = {"n": 0}

    def fake_run_fold(spec, **kwargs):
        is_pnl, oos_pnl = fold_pnls[call_count["n"]]
        call_count["n"] += 1
        return _fold_result(spec.fold_id, is_pnl, oos_pnl)

    monkeypatch.setattr(cli, "run_fold", fake_run_fold)

    output_path = str(tmp_path / "wfo.json")
    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13", "--to", "2026-05-31",
            "--k-folds", str(len(fold_pnls)),
            "--is-days", "10", "--oos-days", "5",
            "--output", output_path,
            "--yes",
        ]
    )
    return rc


def test_exit_code_pass(monkeypatch, tmp_path):
    rc = _run_cli_with_stubbed_folds(monkeypatch, tmp_path, [(2.0, 1.5), (2.0, 1.6)])
    assert rc == 0


def test_exit_code_warning(monkeypatch, tmp_path):
    # Mirrors test_wfo_report.py::test_verdict_warning_boundary_two_oos_decay_minus_50pct:
    # oos_profitable_count==2 but median_decay_pct==-0.50 (not > -0.40) -> WARNING.
    rc = _run_cli_with_stubbed_folds(monkeypatch, tmp_path, [(2.0, 1.0), (2.0, 1.0), (2.0, -3.0)])
    assert rc == 4


def test_exit_code_fail(monkeypatch, tmp_path):
    rc = _run_cli_with_stubbed_folds(monkeypatch, tmp_path, [(2.0, -2.0), (2.0, -3.0)])
    assert rc == 1


def test_exit_code_abort_on_wfo_error(monkeypatch, tmp_path):
    """A `WfoError` abort (subprocess/fidelity failure) must return a
    DISTINCT exit code (5), never the same code as a legitimate FAIL
    verdict (1)."""
    from backend_nautilus.analysis.wfo.contracts import WfoError

    cli = _load_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)

    def fake_run_fold(spec, **kwargs):
        raise WfoError("replay failed rc=1")

    monkeypatch.setattr(cli, "run_fold", fake_run_fold)

    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13", "--to", "2026-05-31",
            "--k-folds", "1",
            "--is-days", "10", "--oos-days", "5",
            "--output", str(tmp_path / "wfo.json"),
            "--yes",
        ]
    )
    assert rc == 5
    assert rc != 1


def test_exit_code_declined_prompt_is_distinct_from_fail(monkeypatch, tmp_path):
    """Round-2 fix (FIX 5, judgment-day): declining the confirmation prompt
    (no --yes) used to return 1, the SAME code as a legitimate FAIL verdict
    — automation could not tell "user said no" apart from "strategy
    failed". Must return the distinct abort code (5) instead."""
    cli = _load_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)

    def fake_run_fold(spec, **kwargs):
        raise AssertionError("run_fold must never be called after a declined prompt")

    monkeypatch.setattr(cli, "run_fold", fake_run_fold)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")

    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13", "--to", "2026-05-31",
            "--k-folds", "1",
            "--is-days", "10", "--oos-days", "5",
            "--output", str(tmp_path / "wfo.json"),
        ]
    )
    assert rc == 5
    assert rc != 1


def test_arg_parse_error_returns_2_without_touching_subprocess(monkeypatch):
    cli = _load_cli_module()

    def fake_run(*args, **kwargs):
        raise AssertionError("subprocess.run must never be called on an arg-parse error")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--strategy", "momentum_long"])  # missing --from/--to
    assert exc_info.value.code == 2


def _assert_arg_error_no_subprocess(monkeypatch, argv):
    cli = _load_cli_module()

    def fake_run(*args, **kwargs):
        raise AssertionError("subprocess.run must never be called on an arg-parse error")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    with pytest.raises(SystemExit) as exc_info:
        cli.main(argv)
    assert exc_info.value.code == 2


def test_malformed_date_rejected(monkeypatch):
    """B2 (judgment-day round 2): a malformed `--from`/`--to` used to raise
    an unhandled ValueError traceback (exit 1, same as a legitimate FAIL
    verdict). Must mirror run_scenarios_nautilus.py: reject via
    `parser.error()` (exit code 2), no traceback."""
    _assert_arg_error_no_subprocess(
        monkeypatch,
        ["--strategy", "momentum_long", "--from", "2026-13-99", "--to", "2026-05-31"],
    )


def test_from_after_to_rejected(monkeypatch):
    _assert_arg_error_no_subprocess(
        monkeypatch,
        ["--strategy", "momentum_long", "--from", "2026-05-31", "--to", "2026-02-13"],
    )
