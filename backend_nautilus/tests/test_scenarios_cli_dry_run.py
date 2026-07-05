"""Tests de `scripts/run_scenarios_nautilus.py --dry-run`."""

from __future__ import annotations

import importlib.util
import os

_SCRIPT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "scripts",
    "run_scenarios_nautilus.py",
)


def _load_cli_module():
    spec = importlib.util.spec_from_file_location("run_scenarios_nautilus_under_test", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_dry_run_prints_plan_and_exits_zero_without_subprocess(monkeypatch, capsys):
    cli = _load_cli_module()

    def fake_run(*args, **kwargs):
        raise AssertionError("subprocess.run must never be called in --dry-run")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-03-01",
            "--to", "2026-03-05",
            "--dry-run",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "stress scenarios plan" in captured.out.lower()
    assert "fee_shock" in captured.out
    assert "slippage_5x" in captured.out
    assert "est. wall time" in captured.out


def test_default_multipliers_match_report_constants():
    """CLI argparse defaults must come from the same constants module as
    `DEFAULT_SCENARIO_SPECS` (FIX 5 — no more hardcoded 2.0/5.0 literals)."""
    from backend_nautilus.analysis.scenarios.report import FEE_SHOCK_MULTIPLIER, SLIPPAGE_MULTIPLIER

    cli = _load_cli_module()
    args = cli._parse_args(
        ["--strategy", "momentum_long", "--from", "2026-03-01", "--to", "2026-03-05"]
    )
    assert args.fee_multiplier == FEE_SHOCK_MULTIPLIER
    assert args.slippage_multiplier == SLIPPAGE_MULTIPLIER


def test_dry_run_shows_custom_multipliers(capsys):
    cli = _load_cli_module()
    rc = cli.main(
        [
            "--strategy", "momentum_long",
            "--from", "2026-03-01",
            "--to", "2026-03-05",
            "--fee-multiplier", "3.0",
            "--slippage-multiplier", "10.0",
            "--dry-run",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "x3.0" in captured.out
    assert "x10.0" in captured.out


def test_custom_multiplier_scenario_names_reflect_actual_multiplier(capsys):
    """C1 (judgment-day round 2): with a custom `--slippage-multiplier 10`,
    the human-facing scenario name must say "10", never the hardcoded
    default "5x" — a lying label defeats the whole point of the summary."""
    cli = _load_cli_module()
    specs = cli._build_specs(fee_multiplier=3.0, slippage_multiplier=10.0)
    names = [s.name for s in specs]
    assert any("10" in n for n in names), names
    assert "slippage_5x" not in names, names
    assert any("3" in n for n in names), names
    assert "fee_shock" not in names, names
