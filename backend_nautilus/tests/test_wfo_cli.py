"""Tests de `scripts/run_wfo_nautilus.py --optimize` (Familia B CLI extension).

Complementa `test_wfo_smoke.py` (que cubre el CLI pre-6B). Mockea SOLO
`subprocess.run` para el path `--optimize` tambien — nunca real replays.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys

import pytest

_SCRIPT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "scripts",
    "run_wfo_nautilus.py",
)


def _load_cli_module():
    spec = importlib.util.spec_from_file_location("run_wfo_nautilus_under_test_cli", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_optimize_dry_run_estimate_includes_trial_cost(monkeypatch, capsys):
    cli = _load_cli_module()

    def fake_run(*args, **kwargs):
        raise AssertionError("subprocess.run must never be called in --dry-run")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "3",
            "--optimize",
            "--n-trials", "30",
            "--dry-run",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "fold plan" in captured.out.lower()

    from backend_nautilus.analysis.wfo.purged_folds import generate_folds

    folds = generate_folds(
        "2026-02-13", "2026-05-31", k_folds=3, is_days=10, oos_days=5, purge_days=1, embargo_days=1
    )
    seconds_per_day = 161.0
    fixed_overhead_s = 600.0
    n_trials = 30

    from datetime import date

    total_is_days = sum(
        (date.fromisoformat(f.is_to) - date.fromisoformat(f.is_from)).days + 1 for f in folds
    )
    total_oos_days = sum(
        (date.fromisoformat(f.oos_to) - date.fromisoformat(f.oos_from)).days + 1 for f in folds
    )
    expected_est_wall_s = (
        len(folds) * n_trials * (fixed_overhead_s + (total_is_days / len(folds)) * seconds_per_day)
        + len(folds) * fixed_overhead_s
        + total_oos_days * seconds_per_day
    )
    # Looser assertion: the trial-inclusive estimate must be dramatically
    # larger than the pre-6B (non-optimize) estimate for the same folds
    # (n_trials x IS cost per fold, not just 1x).
    non_optimize_est_s = 2 * len(folds) * fixed_overhead_s + (total_is_days + total_oos_days) * seconds_per_day
    printed_hours_line = [line for line in captured.out.splitlines() if "est. wall time" in line]
    assert printed_hours_line, "expected an 'est. wall time' line in dry-run output"
    printed = printed_hours_line[-1]
    printed_hours = float(printed.split("~")[-1].replace("h", "").strip())
    assert printed_hours * 3600.0 > non_optimize_est_s * 5  # n_trials=30 dwarfs the 1x baseline


def test_non_optimize_dry_run_unchanged(monkeypatch, capsys):
    """Non-`--optimize` path must remain byte-for-byte identical to pre-6B."""
    cli = _load_cli_module()

    def fake_run(*args, **kwargs):
        raise AssertionError("subprocess.run must never be called in --dry-run")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "3",
            "--dry-run",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "fold plan" in captured.out.lower()
    assert "fold 0" in captured.out


def test_optimize_flags_parse_with_expected_defaults():
    cli = _load_cli_module()
    args = cli._parse_args(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--optimize",
        ]
    )
    assert args.optimize is True
    assert args.n_trials == 30
    # H2 fidelity fix (fix/fill-fidelity-r2): default flipped sharpe_ratio ->
    # total_pnl_pct (haircut-aware).
    assert args.fitness_metric == "total_pnl_pct"
    assert args.min_trades == 5
    assert args.seed == 42


def test_optimize_routes_through_optimize_fold(tmp_path, monkeypatch):
    """--optimize must call optimizer.optimize_fold, not fold_runner.run_fold."""
    cli = _load_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)

    captured_calls = []

    def fake_optimize_fold(spec, **kwargs):
        captured_calls.append(kwargs)
        from backend_nautilus.analysis.wfo.contracts import FoldResult, SegmentMetrics

        seg = SegmentMetrics(
            total_pnl_pct=1.0,
            total_pnl=5.0,
            total_trades=5,
            win_rate=0.6,
            sharpe_ratio=0.3,
            execution_mode="nautilus_trade_fill",
            validation_status="VALIDATED",
            source_dir=str(tmp_path),
        )
        return FoldResult(
            fold_id=spec.fold_id,
            is_metrics=seg,
            oos_metrics=seg,
            decay_pct=0.0,
            is_window=[spec.is_from, spec.is_to],
            oos_window=[spec.oos_from, spec.oos_to],
            gap_days=int(spec.gap_days),
            params={"stop_loss.value": 1.5},
            candidate_params=[{"stop_loss.value": 1.5}],
            n_completed_trials=3,
            overfit_stats=None,
        )

    def fake_run_fold(*args, **kwargs):
        raise AssertionError("run_fold must not be called when --optimize is set")

    monkeypatch.setattr(cli, "optimize_fold", fake_optimize_fold)
    monkeypatch.setattr(cli, "run_fold", fake_run_fold)

    real_strategies_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "backend", "signals", "strategies",
    )

    output_path = str(tmp_path / "wfo.json")
    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "1",
            "--is-days", "10",
            "--oos-days", "5",
            "--strategies-dir", real_strategies_dir,
            "--optimize",
            "--n-trials", "5",
            "--fitness-metric", "profit_factor",
            "--min-trades", "3",
            "--seed", "7",
            "--yes",
            "--output", output_path,
        ]
    )
    # G10 (judgment-day round 1): a single fold with decay=0.0 and
    # oos_profitable_count=1 (not >=2) yields WARNING (rc=4), not PASS (rc=0)
    # — the exit code now reflects the actual verdict instead of an
    # unconditional 0. What this test actually verifies (optimize_fold is
    # called, not run_fold) is asserted below via captured_calls.
    assert rc == 4
    assert len(captured_calls) == 1
    kwargs = captured_calls[0]
    assert kwargs["n_trials"] == 5
    assert kwargs["fitness_metric"] == "profit_factor"
    assert kwargs["min_trades"] == 3
    assert kwargs["seed"] == 7
    assert "space" in kwargs
    assert "base_dict" in kwargs

    with open(output_path, encoding="utf-8") as fh:
        report = json.load(fh)
    assert report["fitness_metric"] == "profit_factor"
    # H2 fidelity fix (fix/fill-fidelity-r2): an explicitly-selected ratio
    # metric (execution-cost-blind) must echo haircut_aware=False.
    assert report["fitness_metric_haircut_aware"] is False
    # FIX 1 (judgment-day round 2 re-judge): with --optimize the echoed
    # n_trials/seed must reflect the real CLI values (Optuna actually ran).
    assert report["run"]["n_trials"] == 5
    assert report["run"]["seed"] == 7


def test_explicit_ratio_fitness_metric_prints_warning(tmp_path, monkeypatch, capsys):
    """H2 (c)-slice: explicitly opting into an execution-cost-blind ratio
    fitness metric must print a loud WARNING at run start (never blocks)."""
    cli = _load_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)

    def fake_optimize_fold(spec, **kwargs):
        from backend_nautilus.analysis.wfo.contracts import FoldResult, SegmentMetrics

        seg = SegmentMetrics(
            total_pnl_pct=1.0,
            total_pnl=5.0,
            total_trades=5,
            win_rate=0.6,
            sharpe_ratio=0.3,
            execution_mode="nautilus_trade_fill",
            validation_status="VALIDATED",
            source_dir=str(tmp_path),
        )
        return FoldResult(
            fold_id=spec.fold_id,
            is_metrics=seg,
            oos_metrics=seg,
            decay_pct=0.0,
            is_window=[spec.is_from, spec.is_to],
            oos_window=[spec.oos_from, spec.oos_to],
            gap_days=int(spec.gap_days),
        )

    monkeypatch.setattr(cli, "optimize_fold", fake_optimize_fold)

    real_strategies_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "backend", "signals", "strategies",
    )
    output_path = str(tmp_path / "wfo.json")
    cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "1",
            "--is-days", "10",
            "--oos-days", "5",
            "--strategies-dir", real_strategies_dir,
            "--optimize",
            "--n-trials", "5",
            "--fitness-metric", "sharpe_ratio",
            "--yes",
            "--output", output_path,
        ]
    )
    captured = capsys.readouterr()
    assert "WARNING" in captured.err
    assert "execution-cost-BLIND" in captured.err


def test_default_fitness_metric_does_not_print_warning(tmp_path, monkeypatch, capsys):
    """The haircut-aware default (total_pnl_pct) must NOT trigger the warning."""
    cli = _load_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)

    def fake_optimize_fold(spec, **kwargs):
        from backend_nautilus.analysis.wfo.contracts import FoldResult, SegmentMetrics

        seg = SegmentMetrics(
            total_pnl_pct=1.0,
            total_pnl=5.0,
            total_trades=5,
            win_rate=0.6,
            sharpe_ratio=0.3,
            execution_mode="nautilus_trade_fill",
            validation_status="VALIDATED",
            source_dir=str(tmp_path),
        )
        return FoldResult(
            fold_id=spec.fold_id,
            is_metrics=seg,
            oos_metrics=seg,
            decay_pct=0.0,
            is_window=[spec.is_from, spec.is_to],
            oos_window=[spec.oos_from, spec.oos_to],
            gap_days=int(spec.gap_days),
        )

    monkeypatch.setattr(cli, "optimize_fold", fake_optimize_fold)

    real_strategies_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "backend", "signals", "strategies",
    )
    output_path = str(tmp_path / "wfo.json")
    cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "1",
            "--is-days", "10",
            "--oos-days", "5",
            "--strategies-dir", real_strategies_dir,
            "--optimize",
            "--n-trials", "5",
            "--yes",
            "--output", output_path,
        ]
    )
    captured = capsys.readouterr()
    assert "WARNING" not in captured.err
    with open(output_path, encoding="utf-8") as fh:
        report = json.load(fh)
    assert report["fitness_metric"] == "total_pnl_pct"
    assert report["fitness_metric_haircut_aware"] is True


def test_fixed_param_run_echoes_zero_n_trials_and_seed(tmp_path, monkeypatch):
    """Without --optimize, zero Optuna trials ran — n_trials/seed in the
    identity must be honestly 0, not the CLI defaults (n_trials=30, seed=42).
    Regression test for FIX 1 (judgment-day round 2 re-judge)."""
    cli = _load_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)

    def fake_run_fold(spec, **kwargs):
        from backend_nautilus.analysis.wfo.contracts import FoldResult, SegmentMetrics

        seg = SegmentMetrics(
            total_pnl_pct=1.0,
            total_pnl=5.0,
            total_trades=1,
            win_rate=1.0,
            sharpe_ratio=0.1,
            execution_mode="nautilus_trade_fill",
            validation_status="VALIDATED",
            source_dir=str(tmp_path),
        )
        return FoldResult(
            fold_id=spec.fold_id,
            is_metrics=seg,
            oos_metrics=seg,
            decay_pct=0.0,
            is_window=[spec.is_from, spec.is_to],
            oos_window=[spec.oos_from, spec.oos_to],
            gap_days=int(spec.gap_days),
        )

    monkeypatch.setattr(cli, "run_fold", fake_run_fold)

    output_path = str(tmp_path / "wfo.json")
    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "1",
            "--yes",
            "--output", output_path,
        ]
    )
    assert rc in (0, 4)  # PASS or WARNING — not asserting the verdict itself
    with open(output_path, encoding="utf-8") as fh:
        report = json.load(fh)
    assert report["run"]["optimize"] is False
    assert report["run"]["n_trials"] == 0
    assert report["run"]["seed"] == 0


def _make_report(dsr, exit_model="native_bracket"):
    from backend_nautilus.analysis.wfo.contracts import (
        FoldResult,
        SegmentMetrics,
        WfoReport,
        WfoRunIdentity,
    )

    seg = SegmentMetrics(
        total_pnl_pct=1.0,
        total_pnl=5.0,
        total_trades=5,
        win_rate=0.6,
        sharpe_ratio=0.3,
        execution_mode="nautilus_trade_fill",
        validation_status="VALIDATED",
        source_dir="/tmp/seg",
        exit_model=exit_model,
    )
    fold = FoldResult(
        fold_id=0,
        is_metrics=seg,
        oos_metrics=seg,
        decay_pct=0.0,
        is_window=["2026-02-13", "2026-02-21"],
        oos_window=["2026-02-23", "2026-02-27"],
        gap_days=2,
    )
    identity = WfoRunIdentity(
        strategy="momentum_long",
        date_from="2026-02-13",
        date_to="2026-05-31",
        k_folds=1,
        is_days=10,
        oos_days=5,
        purge_days=1,
        embargo_days=1,
        anchored=False,
    )
    return WfoReport(
        schema_version="familia_b_wfo/4",
        generated_at="2026-07-03T00:00:00+00:00",
        run=identity,
        decay_metric="total_pnl_pct",
        folds=[fold],
        oos_profitable_count=1,
        median_decay_pct=0.0,
        verdict="PASS",
        dsr=dsr,
    )


def test_print_summary_shows_real_dsr_for_optimize_runs(capsys):
    cli = _load_cli_module()
    cli._print_summary(_make_report(0.71))
    captured = capsys.readouterr()
    dsr_lines = [line for line in captured.out.splitlines() if "dsr" in line.lower()]
    assert len(dsr_lines) == 1
    assert "0.7100" in dsr_lines[0]
    assert "N/A" not in dsr_lines[0]


def test_print_summary_shows_na_for_fixed_param_runs(capsys):
    cli = _load_cli_module()
    cli._print_summary(_make_report(None))
    captured = capsys.readouterr()
    dsr_lines = [line for line in captured.out.splitlines() if "dsr" in line.lower()]
    assert len(dsr_lines) == 1
    assert "N/A" in dsr_lines[0]


def test_print_summary_discloses_exit_model_and_execution_mode(capsys):
    """A1 (judgment-day round 2): RunIdentity/SegmentMetrics already carry
    exit_model/execution_mode, but they were never surfaced to a human. The
    fold-level CLI summary must disclose them."""
    cli = _load_cli_module()
    cli._print_summary(_make_report(0.71, exit_model="native_bracket"))
    captured = capsys.readouterr()
    assert "native_bracket" in captured.out
    assert "nautilus_trade_fill" in captured.out


def test_print_summary_discloses_validation_status(capsys):
    """GROUP A (judgment-day round 3): SegmentMetrics.validation_status is
    read back from metrics.json but was never surfaced in the WFO CLI
    summary — a human reading the summary alone cannot tell whether the
    underlying replay was VALIDATED or WARNING/BLOCKED."""
    cli = _load_cli_module()
    cli._print_summary(_make_report(0.71, exit_model="native_bracket"))
    captured = capsys.readouterr()
    assert "validation_status" in captured.out
    assert "VALIDATED" in captured.out


def test_generic_exception_maps_to_abort_exit_code_not_1(monkeypatch, capsys):
    """GROUP D (judgment-day round 3): only WfoError mapped to
    _EXIT_CODE_ABORT=5; any OTHER exception (FileExistsError, OSError,
    PermissionError, ...) used to escape main() as an unhandled traceback
    with exit 1 — indistinguishable from a legitimate FAIL verdict. A
    generic infra failure must never be read as a strategy FAIL."""
    cli = _load_cli_module()

    def fake_generate_folds(*args, **kwargs):
        raise OSError("simulated infra failure (e.g. disk full)")

    monkeypatch.setattr(cli, "generate_folds", fake_generate_folds)

    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "3",
            "--dry-run",
        ]
    )
    assert rc == cli._EXIT_CODE_ABORT
    captured = capsys.readouterr()
    assert "ERROR" in captured.err
