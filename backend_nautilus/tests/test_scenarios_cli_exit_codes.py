"""Tests de exit codes de `scripts/run_scenarios_nautilus.py`.

Mockea el pipeline completo (runner + report) mediante `run_all_scenarios`
monkeypatch-eado a nivel de modulo CLI, sin subprocess real."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path

import pytest

_SCRIPT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "scripts",
    "run_scenarios_nautilus.py",
)


def _load_cli_module():
    spec = importlib.util.spec_from_file_location("run_scenarios_nautilus_under_test_exit", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seg(total_pnl: float, total_trades: int = 5):
    from backend_nautilus.analysis.wfo.contracts import SegmentMetrics

    return SegmentMetrics(
        total_pnl_pct=total_pnl,
        total_pnl=total_pnl,
        total_trades=total_trades,
        win_rate=0.5,
        sharpe_ratio=0.3,
        execution_mode="nautilus_trade_fill",
        validation_status="VALIDATED",
        source_dir="/tmp/seg",
    )


def _write_stub_cell_metrics(tmp_path, cli, output_root, specs):
    strategies = tmp_path / 'backend' / 'signals' / 'strategies'
    strategies.mkdir(parents=True, exist_ok=True)
    yaml = strategies / 'momentum_long.yaml'
    yaml.write_bytes(b'name: momentum_long\n')
    digest = hashlib.sha256(yaml.read_bytes()).hexdigest()
    for name in ['baseline'] + [cli._scenario_dir_name(spec) for spec in specs]:
        target = Path(output_root) / name
        target.mkdir(parents=True, exist_ok=True)
        (target / 'metrics.json').write_text(json.dumps({'strategy_yaml_sha256': digest}))


def _run_cli_with_stubbed_pipeline(monkeypatch, tmp_path, baseline_pnl, stressed_pnls, baseline_trades=5):
    cli = _load_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)

    strategies = tmp_path / 'backend' / 'signals' / 'strategies'
    strategies.mkdir(parents=True)
    (strategies / 'momentum_long.yaml').write_bytes(b'name: momentum_long\n')
    def fake_run_all_scenarios(identity, specs, output_root, **kwargs):
        _write_stub_cell_metrics(tmp_path, cli, output_root, specs)
        baseline_metrics = _seg(baseline_pnl, total_trades=baseline_trades)
        results = [(spec, _seg(pnl)) for spec, pnl in zip(specs, stressed_pnls)]
        return baseline_metrics, results

    monkeypatch.setattr(cli, "run_all_scenarios", fake_run_all_scenarios)

    output_path = str(tmp_path / "scenarios.json")
    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-03-01",
            "--to", "2026-03-05",
            "--output", output_path,
            "--yes",
        ]
    )
    return rc


def test_exit_code_robust(monkeypatch, tmp_path):
    rc = _run_cli_with_stubbed_pipeline(monkeypatch, tmp_path, 10.0, [9.0, 8.5])
    assert rc == 0


def test_exit_code_caution(monkeypatch, tmp_path):
    rc = _run_cli_with_stubbed_pipeline(monkeypatch, tmp_path, 10.0, [9.0, 6.0])
    assert rc == 4


def test_exit_code_reject(monkeypatch, tmp_path):
    rc = _run_cli_with_stubbed_pipeline(monkeypatch, tmp_path, 10.0, [-1.0, 6.0])
    assert rc == 1


def test_exit_code_inconclusive(monkeypatch, tmp_path):
    rc = _run_cli_with_stubbed_pipeline(monkeypatch, tmp_path, 0.0, [1.0, 1.0], baseline_trades=0)
    assert rc == 3


def test_arg_parse_error_returns_2_without_touching_subprocess(monkeypatch):
    cli = _load_cli_module()

    def fake_run(*args, **kwargs):
        raise AssertionError("subprocess.run must never be called on an arg-parse error")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    with pytest.raises(SystemExit) as exc_info:
        cli.main(["--strategy", "momentum_long"])  # missing --from/--to
    assert exc_info.value.code == 2


def test_exit_code_abort_on_scenario_error(monkeypatch, tmp_path):
    """A `ScenarioError` abort must return a DISTINCT exit code (5), never
    the same code as a legitimate REJECT verdict (1)."""
    from backend_nautilus.analysis.scenarios.contracts import ScenarioError

    cli = _load_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)

    def fake_run_all_scenarios(identity, specs, output_root, **kwargs):
        raise ScenarioError("baseline replay failed: rc=1")

    monkeypatch.setattr(cli, "run_all_scenarios", fake_run_all_scenarios)

    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-03-01",
            "--to", "2026-03-05",
            "--output", str(tmp_path / "scenarios.json"),
            "--yes",
        ]
    )
    assert rc == 5
    assert rc != 1


def test_exit_code_nautilus_not_importable_is_abort_not_reject(monkeypatch, tmp_path):
    """B1 (judgment-day round 2): a missing `nautilus_trader` (env/fidelity
    failure, never launched a replay) used to return 1 — the SAME code as a
    legitimate REJECT promotion_gate. Must return the distinct abort code
    (5) so automation can't misread "environment broken" as "strategy
    rejected"."""
    cli = _load_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: False)

    def fake_run_all_scenarios(identity, specs, output_root, **kwargs):
        raise AssertionError("run_all_scenarios must never be called when nautilus_trader is missing")

    monkeypatch.setattr(cli, "run_all_scenarios", fake_run_all_scenarios)

    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-03-01",
            "--to", "2026-03-05",
            "--output", str(tmp_path / "scenarios.json"),
            "--yes",
        ]
    )
    assert rc == 5
    assert rc != 1


def test_exit_code_declined_prompt_is_distinct_from_reject(monkeypatch, tmp_path):
    """Round-2 fix (FIX 5, judgment-day): declining the confirmation prompt
    (no --yes) used to return 1, the SAME code as a legitimate REJECT
    promotion_gate — automation could not tell "user said no" apart from
    "strategy failed". Must return the distinct abort code (5) instead."""
    cli = _load_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)

    def fake_run_all_scenarios(identity, specs, output_root, **kwargs):
        raise AssertionError("run_all_scenarios must never be called after a declined prompt")

    monkeypatch.setattr(cli, "run_all_scenarios", fake_run_all_scenarios)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")

    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-03-01",
            "--to", "2026-03-05",
            "--output", str(tmp_path / "scenarios.json"),
        ]
    )
    assert rc == 5
    assert rc != 1


def _assert_arg_error_no_subprocess(monkeypatch, argv):
    cli = _load_cli_module()

    def fake_run(*args, **kwargs):
        raise AssertionError("subprocess.run must never be called on an arg-parse error")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    with pytest.raises(SystemExit) as exc_info:
        cli.main(argv)
    assert exc_info.value.code == 2


def test_zero_fee_multiplier_rejected(monkeypatch):
    _assert_arg_error_no_subprocess(
        monkeypatch,
        [
            "--strategy", "momentum_long", "--from", "2026-03-01", "--to", "2026-03-05",
            "--fee-multiplier", "0",
        ],
    )


def test_negative_slippage_multiplier_rejected(monkeypatch):
    _assert_arg_error_no_subprocess(
        monkeypatch,
        [
            "--strategy", "momentum_long", "--from", "2026-03-01", "--to", "2026-03-05",
            "--slippage-multiplier", "-5",
        ],
    )


def test_generic_exception_maps_to_abort_exit_code_not_1(monkeypatch, tmp_path):
    """GROUP D (judgment-day round 3): only ScenarioError mapped to
    _EXIT_CODE_ABORT=5; any OTHER exception (FileExistsError, OSError,
    PermissionError, ...) used to escape main() as an unhandled traceback
    with exit 1 — indistinguishable from a legitimate REJECT
    promotion_gate. A generic infra failure must never be read as a
    strategy REJECT."""
    cli = _load_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)

    def fake_run_all_scenarios(identity, specs, output_root, **kwargs):
        raise OSError("simulated infra failure (e.g. disk full)")

    monkeypatch.setattr(cli, "run_all_scenarios", fake_run_all_scenarios)

    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-03-01",
            "--to", "2026-03-05",
            "--output", str(tmp_path / "scenarios.json"),
            "--yes",
        ]
    )
    assert rc == 5
    assert rc != 1


def test_malformed_date_rejected(monkeypatch):
    _assert_arg_error_no_subprocess(
        monkeypatch,
        ["--strategy", "momentum_long", "--from", "2026-13-99", "--to", "2026-03-05"],
    )


def test_from_after_to_rejected(monkeypatch):
    _assert_arg_error_no_subprocess(
        monkeypatch,
        ["--strategy", "momentum_long", "--from", "2026-03-10", "--to", "2026-03-05"],
    )


def test_output_in_missing_directory_is_created(monkeypatch, tmp_path):
    """A custom --output whose parent does not exist must not lose the run."""
    cli = _load_cli_module()
    monkeypatch.setattr(cli, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_nautilus_trader_importable", lambda: True)

    strategies = tmp_path / 'backend' / 'signals' / 'strategies'
    strategies.mkdir(parents=True)
    (strategies / 'momentum_long.yaml').write_bytes(b'name: momentum_long\n')
    def fake_run_all_scenarios(identity, specs, output_root, **kwargs):
        _write_stub_cell_metrics(tmp_path, cli, output_root, specs)
        return _seg(10.0, total_trades=5), [(spec, _seg(9.0)) for spec in specs]

    monkeypatch.setattr(cli, "run_all_scenarios", fake_run_all_scenarios)
    output_path = tmp_path / "nested" / "dir" / "scenarios.json"
    rc = cli.main(["--strategy", "momentum_long", "--from", "2026-03-01", "--to", "2026-03-05",
                   "--output", str(output_path), "--yes"])
    assert rc == 0
    assert output_path.is_file()
    assert (output_path.parent / "SUMMARY.md").is_file()
