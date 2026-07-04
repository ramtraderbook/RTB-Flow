"""E2E smoke tests for the Familia B WFO CLI (`scripts/run_wfo_nautilus.py`).

CI-default: mocked end-to-end (`fake_run`), sub-second. NO real replay.
One `@pytest.mark.slow` test performs a REAL 1-fold/1-day replay via the CLI
and is excluded from the default scope (see `pytest.ini` marker config /
manual invocation with `-m slow`).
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
    spec = importlib.util.spec_from_file_location("run_wfo_nautilus_under_test", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_synthetic_outputs(output_dir: str, total_pnl_pct: float, *, strategy="momentum_long",
                              date_from="2026-01-01", date_to="2026-01-02"):
    os.makedirs(output_dir, exist_ok=True)
    metrics = {
        "capital": 500.0,
        "strategy": strategy,
        "date_from": date_from,
        "date_to": date_to,
        "execution_mode": "nautilus_trade_fill",
        "validation_status": "VALIDATED",
        "total_pnl_pct": total_pnl_pct,
        "total_pnl": total_pnl_pct * 5.0,
        "total_trades": 4,
        "win_rate": 0.5,
        "sharpe_ratio": 0.2,
    }
    with open(os.path.join(output_dir, "metrics.json"), "w", encoding="utf-8") as fh:
        json.dump(metrics, fh)
    with open(os.path.join(output_dir, "trades.json"), "w", encoding="utf-8") as fh:
        json.dump([], fh)
    with open(os.path.join(output_dir, "equity.json"), "w", encoding="utf-8") as fh:
        json.dump([], fh)


def _write_synthetic_outputs_matching_argv(argv, total_pnl_pct: float):
    output_dir = argv[argv.index("--output") + 1]
    strategy = argv[argv.index("--strategy") + 1]
    date_from = argv[argv.index("--from") + 1]
    date_to = argv[argv.index("--to") + 1]
    _write_synthetic_outputs(
        output_dir, total_pnl_pct, strategy=strategy, date_from=date_from, date_to=date_to
    )
    return output_dir


def test_mocked_e2e_cli_produces_valid_wfo_json(tmp_path, monkeypatch):
    cli = _load_cli_module()

    # Isolate output: `main()` computes fold-artifact `out_root` from its own
    # `PROJECT_ROOT` module global regardless of `--output` (which only
    # overrides the final wfo.json path) -- without this, a mocked CLI run
    # would write real `fold_X_is/`, `fold_X_oos/` dirs under the repo's real
    # `results/wfo_<run_id>/` tree. Redirect PROJECT_ROOT into tmp_path so
    # NOTHING from this mocked run ever touches the real results/ tree.
    real_project_root = cli.PROJECT_ROOT
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))

    call_count = {"n": 0}

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        call_count["n"] += 1
        output_dir = argv[argv.index("--output") + 1]
        assert os.path.abspath(output_dir).startswith(str(tmp_path)), (
            f"fold segment output_dir={output_dir!r} escaped tmp_path isolation "
            f"(would pollute real results/ under {real_project_root!r})"
        )
        # Alternate pnl so at least 2/3 folds are OOS-profitable -> PASS-ish.
        pnl = 1.5 if call_count["n"] % 2 == 0 else 1.0
        _write_synthetic_outputs_matching_argv(argv, pnl)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("y\n"))

    output_path = str(tmp_path / "wfo.json")
    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "3",
            "--yes",
            "--output", output_path,
        ]
    )
    assert rc == 0
    assert call_count["n"] == 6  # 3 folds * (IS + OOS)

    with open(output_path, encoding="utf-8") as fh:
        report = json.load(fh)
    assert report["schema_version"] == "familia_b_wfo/1"
    assert len(report["folds"]) == 3
    assert report["verdict"] in ("PASS", "WARNING", "FAIL")
    assert report["dsr"] is None

    # Guard: this mocked run must never have created anything under the real
    # repo results/ tree.
    real_results_dir = os.path.join(real_project_root, "results")
    assert not os.path.isdir(os.path.join(real_results_dir, "wfo_momentum_long_2026-02-13_2026-05-31_k3"))


def test_dry_run_prints_plan_and_launches_nothing(monkeypatch, capsys):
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


def test_fold_failure_mid_loop_writes_no_output_and_returns_1(tmp_path, monkeypatch):
    """A fold failing on its 2nd replay (OOS of fold 0) must abort the whole
    run: no `wfo.json` is written, and the CLI returns 1."""
    cli = _load_cli_module()

    # Isolate output: see comment in test_mocked_e2e_cli_produces_valid_wfo_json
    # -- `--output` alone does NOT isolate the fold-artifact out_root.
    real_project_root = cli.PROJECT_ROOT
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))

    call_count = {"n": 0}

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        call_count["n"] += 1
        output_dir = argv[argv.index("--output") + 1]
        assert os.path.abspath(output_dir).startswith(str(tmp_path))
        if call_count["n"] == 2:
            return subprocess.CompletedProcess(argv, returncode=1, stdout="", stderr="boom")
        _write_synthetic_outputs_matching_argv(argv, 1.0)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    output_path = str(tmp_path / "wfo.json")
    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "3",
            "--yes",
            "--output", output_path,
        ]
    )
    assert rc == 1
    assert not os.path.exists(output_path)

    real_results_dir = os.path.join(real_project_root, "results")
    assert not os.path.isdir(os.path.join(real_results_dir, "wfo_momentum_long_2026-02-13_2026-05-31_k3"))


def test_preflight_missing_nautilus_trader_returns_1_before_launch(monkeypatch):
    """Cheap pre-flight UX: if `nautilus_trader` isn't importable by the
    interpreter that will run the replays, abort with a clear error BEFORE
    the confirmation prompt / any subprocess launch. Must not fire on
    --dry-run (already covered by test_dry_run_prints_plan_and_launches_nothing)."""
    cli = _load_cli_module()

    def fake_run(*args, **kwargs):
        raise AssertionError("subprocess.run must never be called when nautilus_trader is missing")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: False)

    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "3",
            "--yes",
        ]
    )
    assert rc == 1


def test_eof_on_stdin_without_yes_aborts_and_launches_nothing(monkeypatch):
    """Non-interactive invocation (EOF on stdin) without `--yes` must abort
    with a non-zero return code and must never call the replay subprocess."""
    cli = _load_cli_module()

    def fake_run(*args, **kwargs):
        raise AssertionError("subprocess.run must never be called when stdin hits EOF")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO(""))  # EOF immediately

    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-02-13",
            "--to", "2026-05-31",
            "--k-folds", "3",
        ]
    )
    assert rc != 0


@pytest.mark.slow
@pytest.mark.skipif(
    os.environ.get("RTB_WFO_REAL_SMOKE") != "1",
    reason="real (non-mocked) replay — opt-in only via RTB_WFO_REAL_SMOKE=1, "
    "requires real aggTrades data on disk and takes real wall-clock time",
)
def test_real_one_fold_one_day_replay_via_cli(tmp_path):
    """Manual/slow: real 1-fold, 1-IS-day/1-OOS-day replay via the CLI.

    Excluded from the default pytest scope (skipped unless
    RTB_WFO_REAL_SMOKE=1). Run explicitly with:
        RTB_WFO_REAL_SMOKE=1 .venv-nautilus/Scripts/python.exe -m pytest \\
            backend_nautilus/tests/test_wfo_smoke.py -m slow -v
    Requires real aggTrades data on disk for the chosen window.
    """
    cli = _load_cli_module()
    output_path = str(tmp_path / "wfo.json")
    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-03-01",
            "--to", "2026-03-03",
            "--k-folds", "1",
            "--is-days", "1",
            "--oos-days", "1",
            "--purge-days", "0",
            "--embargo-days", "0",
            "--yes",
            "--output", output_path,
        ]
    )
    assert rc == 0
    with open(output_path, encoding="utf-8") as fh:
        report = json.load(fh)
    assert report["folds"][0]["is_metrics"]["execution_mode"] == "nautilus_trade_fill"
    assert report["folds"][0]["oos_metrics"]["execution_mode"] == "nautilus_trade_fill"
