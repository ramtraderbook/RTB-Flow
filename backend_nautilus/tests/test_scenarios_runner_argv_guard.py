"""Tests de `scenarios/runner.py` — argv guard, mockeando SOLO subprocess.run.

Mockea unicamente `subprocess.run` (el mismo patron que `test_wfo_runner.py`):
el argv real es construido por `wfo.fold_runner._build_replay_argv` (reusado
verbatim), asi que estos tests validan indirectamente que `runner.py` nunca
re-implementa ese seam.
"""

from __future__ import annotations

import json
import os
import subprocess

from backend_nautilus.analysis.scenarios.contracts import ScenarioRunIdentity, ScenarioSpec
from backend_nautilus.analysis.scenarios.report import FEE_SHOCK_MULTIPLIER, SLIPPAGE_MULTIPLIER
from backend_nautilus.analysis.scenarios.runner import _scenario_dir_name, run_all_scenarios
from backend_nautilus.backtest.metrics import BacktestMetrics


def _write_synthetic_outputs_matching_argv(argv, **overrides):
    output_dir = argv[argv.index("--output") + 1]
    strategy = argv[argv.index("--strategy") + 1]
    date_from = argv[argv.index("--from") + 1]
    date_to = argv[argv.index("--to") + 1]
    # WU2 (fix/fill-fidelity-prompt6): read back the ACTUAL requested slippage/
    # fees from argv so guard #4 passes by default.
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
    return output_dir


def _identity() -> ScenarioRunIdentity:
    return ScenarioRunIdentity(
        strategy="momentum_long",
        date_from="2026-02-13",
        date_to="2026-02-22",
        capital=500.0,
        leverage=5,
        baseline_fees_pct=0.055,
        baseline_slippage_pct=0.01,
    )


def _default_specs() -> list[ScenarioSpec]:
    return [
        ScenarioSpec(name="fee_shock", fees_multiplier=FEE_SHOCK_MULTIPLIER, slippage_multiplier=1.0),
        ScenarioSpec(name="slippage_5x", fees_multiplier=1.0, slippage_multiplier=SLIPPAGE_MULTIPLIER),
    ]


def test_every_scenario_argv_has_canonical_mode_never_cache(tmp_path, monkeypatch):
    captured_argvs = []

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        captured_argvs.append(argv)
        _write_synthetic_outputs_matching_argv(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    run_all_scenarios(
        _identity(), _default_specs(), str(tmp_path / "scenarios_out"),
        strategies_dir="backend/signals/strategies",
    )

    assert len(captured_argvs) == 3  # baseline + fee_shock + slippage_5x
    for argv in captured_argvs:
        assert "--execution-mode" in argv
        assert argv[argv.index("--execution-mode") + 1] == "nautilus_trade_fill"
        assert "--mode" in argv
        assert argv[argv.index("--mode") + 1] == "precise"
        assert "--use-nautilus-cache" not in argv


def test_fee_shock_multiplies_only_fees_pct(tmp_path, monkeypatch):
    captured = {}

    def fake_run(argv, capture_output, text, timeout, encoding=None, errors=None):
        # Dir names are multiplier-aware (`fee_shock_x2`, `slippage_5x_x5`,
        # see runner._scenario_dir_name), not the bare spec name — match by
        # prefix instead of exact dir basename.
        segment_label_dir = os.path.basename(argv[argv.index("--output") + 1])
        captured[segment_label_dir] = argv
        _write_synthetic_outputs_matching_argv(argv)
        return subprocess.CompletedProcess(argv, returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend_nautilus.analysis.wfo.fold_runner.subprocess.run", fake_run)

    identity = _identity()
    run_all_scenarios(
        identity, _default_specs(), str(tmp_path / "scenarios_out"),
        strategies_dir="backend/signals/strategies",
    )

    def _find(prefix):
        matches = [argv for dir_name, argv in captured.items() if dir_name.startswith(prefix)]
        assert len(matches) == 1, f"expected exactly one dir starting with {prefix!r}, got {list(captured)}"
        return matches[0]

    baseline_argv = _find("baseline")
    fee_argv = _find("fee_shock")
    slip_argv = _find("slippage_5x")

    base_fees = float(baseline_argv[baseline_argv.index("--fees-pct") + 1])
    base_slip = float(baseline_argv[baseline_argv.index("--slippage-pct") + 1])
    assert base_fees == identity.baseline_fees_pct
    assert base_slip == identity.baseline_slippage_pct

    fee_shock_fees = float(fee_argv[fee_argv.index("--fees-pct") + 1])
    fee_shock_slip = float(fee_argv[fee_argv.index("--slippage-pct") + 1])
    assert fee_shock_fees == identity.baseline_fees_pct * FEE_SHOCK_MULTIPLIER
    assert fee_shock_slip == identity.baseline_slippage_pct  # unchanged

    slip_fees = float(slip_argv[slip_argv.index("--fees-pct") + 1])
    slip_slip = float(slip_argv[slip_argv.index("--slippage-pct") + 1])
    assert slip_fees == identity.baseline_fees_pct  # unchanged
    assert slip_slip == identity.baseline_slippage_pct * SLIPPAGE_MULTIPLIER


def test_scenario_dir_name_does_not_double_the_multiplier_suffix():
    """FIX 2 (judgment-day round 2 re-judge): `run_scenarios_nautilus.py`'s
    `_build_specs` names custom-multiplier scenarios `fee_x{mult:g}` /
    `slippage_x{mult:g}`, already encoding the multiplier. `_scenario_dir_name`
    must NOT append another `_x{mult:g}` suffix on top of that — the dir name
    must be exactly `fee_x3` / `slippage_x10`, never `fee_x3_x3`."""
    fee_spec = ScenarioSpec(name="fee_x3", fees_multiplier=3.0, slippage_multiplier=1.0)
    assert _scenario_dir_name(fee_spec) == "fee_x3"

    slip_spec = ScenarioSpec(name="slippage_x10", fees_multiplier=1.0, slippage_multiplier=10.0)
    assert _scenario_dir_name(slip_spec) == "slippage_x10"

    # Pre-existing default specs (name does NOT already encode the suffix)
    # must keep getting the suffix appended — no regression.
    default_fee_spec = ScenarioSpec(name="fee_shock", fees_multiplier=FEE_SHOCK_MULTIPLIER, slippage_multiplier=1.0)
    assert _scenario_dir_name(default_fee_spec) == f"fee_shock_x{FEE_SHOCK_MULTIPLIER:g}"

    default_slip_spec = ScenarioSpec(
        name="slippage_5x", fees_multiplier=1.0, slippage_multiplier=SLIPPAGE_MULTIPLIER
    )
    assert _scenario_dir_name(default_slip_spec) == f"slippage_5x_x{SLIPPAGE_MULTIPLIER:g}"


# ── GROUP H2 (judgment-day round 3) — dual-axis specs must get a unique dir ──


def test_dual_axis_spec_encodes_both_multipliers_in_dir_name():
    """A spec with BOTH fees_multiplier and slippage_multiplier != 1.0 used
    to only encode the fees suffix (`if spec.fees_multiplier != 1.0` short-
    circuits before the slippage branch), so two dual-axis specs differing
    ONLY in slippage_multiplier would collide on the exact same output dir
    and silently overwrite each other's results."""
    spec_a = ScenarioSpec(name="combo", fees_multiplier=2.0, slippage_multiplier=3.0)
    spec_b = ScenarioSpec(name="combo", fees_multiplier=2.0, slippage_multiplier=9.0)

    dir_a = _scenario_dir_name(spec_a)
    dir_b = _scenario_dir_name(spec_b)

    assert dir_a != dir_b
    # Both multipliers must be reflected in the dir name.
    assert "2" in dir_a and "3" in dir_a
    assert "2" in dir_b and "9" in dir_b


def test_dual_axis_spec_dir_name_is_idempotent_no_double_suffix():
    spec = ScenarioSpec(name="combo_feex2_slipx3", fees_multiplier=2.0, slippage_multiplier=3.0)
    dir_name = _scenario_dir_name(spec)
    assert dir_name == "combo_feex2_slipx3"
