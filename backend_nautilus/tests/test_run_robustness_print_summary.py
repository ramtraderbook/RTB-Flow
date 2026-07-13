"""A1 (judgment-day round 2) — run_robustness.py CLI summary must disclose
exit_model/execution_mode provenance (already echoed in
RobustnessReport.run, but never surfaced to a human)."""

from __future__ import annotations

import importlib.util
import os

_SCRIPT_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "scripts",
    "run_robustness.py",
)


def _load_cli_module():
    spec = importlib.util.spec_from_file_location("run_robustness_under_test_summary", _SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_report(exit_model="native_bracket"):
    from backend_nautilus.analysis.contracts import (
        BootstrapBlock,
        MonteCarloBlock,
        OverfitStats,
        RobustnessReport,
        RunIdentity,
        WhatIfBlock,
    )

    run = RunIdentity(
        strategy="momentum_long",
        date_from="2026-02-13",
        date_to="2026-02-22",
        source_dir="/tmp/seg",
        n_trades=25,
        initial_capital=500.0,
        observed_sharpe=0.4,
        observed_pnl_net=10.0,
        execution_mode="nautilus_trade_fill",
        validation_status="VALIDATED",
        exit_model=exit_model,
    )
    bootstrap = BootstrapBlock(
        n_resamples=100, pnl_ci_low=1.0, pnl_ci_high=2.0, maxdd_ci_low=0.1, maxdd_ci_high=0.2,
        pnl_median=1.5, sharpe_ci_low=0.1, sharpe_ci_high=0.5,
    )
    montecarlo = MonteCarloBlock(
        n_permutations=100, method="trade_order_permutation", null_sharpe_mean=0.1,
        null_sharpe_std=0.05, observed_sharpe=0.4, percentile_rank=80.0, p_value=0.2,
        maxdd_p95=0.3, maxdd_p99=0.4,
    )
    overfit = OverfitStats(
        n_trials=10, sharpe_per_obs=0.4, skew=0.1, kurtosis=3.0, dsr=0.71, psr_benchmark=0.2,
        pbo=0.3, pbo_status="single_config_diagnostic", pbo_n_splits=5,
    )
    whatif = WhatIfBlock(
        baseline_pnl_net=10.0, ex_worst_trade_pnl=8.0, ex_best_trade_pnl=6.0,
        ex_top3_winners_pnl=5.0, high_fee_pnl=7.0, high_fee_multiplier=2.0,
        missed_signal_pnl=9.0, missed_fraction=0.1,
    )
    return RobustnessReport(
        schema_version="familia_a/6", seed=42, generated_at="2026-07-05T00:00:00+00:00",
        run=run,
        analyses_run=("bootstrap", "montecarlo", "dsr", "pbo", "whatif"),
        bootstrap=bootstrap, montecarlo=montecarlo, overfit_stats=overfit, whatif=whatif,
    )


def test_print_summary_discloses_exit_model_and_execution_mode(capsys):
    cli = _load_cli_module()
    cli._print_summary(_make_report(exit_model="native_bracket"))
    captured = capsys.readouterr()
    assert "native_bracket" in captured.out
    assert "nautilus_trade_fill" in captured.out
