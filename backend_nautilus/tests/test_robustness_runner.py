"""Test A7 follow-up (from the A7 fresh review): locks the empty-trades path
of `runner.run(...)` against regression.

Constructs a `RunInputs` with an empty trade list directly (bypassing the
loader) and asserts the runner returns a well-formed shell `RobustnessReport`
— every stat block degenerate/"insufficient_data", no crash, no fabricated
numbers — rather than exercising this path only indirectly through the
loader's own empty-trades guard test.

Run: .venv-nautilus/Scripts/python.exe -m pytest
backend_nautilus/tests/test_robustness_runner.py -v
"""

from __future__ import annotations

import numpy as np

from backend_nautilus.analysis import runner
from backend_nautilus.analysis.contracts import RunInputs


def test_runner_handles_zero_trades():
    """`runner.run(...)` on a zero-trade `RunInputs` must not crash and must
    return a well-formed shell report with no fabricated numbers."""
    inputs = RunInputs(
        trades=[],
        equity=[],
        initial_capital=1000.0,
        strategy="empty_run",
        date_from="2026-01-01",
        date_to="2026-01-01",
        source_dir="/nonexistent/empty",
        metrics={},
    )

    report = runner.run(inputs=inputs, seed=42, n_trials=10, n_resamples=50, n_permutations=50)

    # Run identity: zero trades, well-formed floats (0.0 pnl, sharpe on an
    # empty returns array must degrade to 0.0 rather than raise).
    assert report.run.n_trades == 0
    assert report.run.observed_pnl_net == 0.0
    assert report.run.observed_sharpe == 0.0
    assert report.run.initial_capital == 1000.0

    # DSR: n=0 trades < 3 -> degenerate guard, dsr/psr_benchmark None, no crash.
    assert report.overfit_stats.n_trials == 10
    assert report.overfit_stats.dsr is None
    assert report.overfit_stats.psr_benchmark is None

    # PBO: n=0 trades < MIN_TRADES_FOR_PBO -> insufficient_data shell, no
    # misleading numeric PBO fabricated.
    assert report.overfit_stats.pbo is None
    assert report.overfit_stats.pbo_status == "insufficient_data"
    assert report.overfit_stats.pbo_n_splits is None

    # Bootstrap: n<2 guard -> degenerate block (low==high==observed), no crash.
    assert report.bootstrap.n_resamples == 50
    assert report.bootstrap.pnl_ci_low == report.bootstrap.pnl_ci_high

    # Monte Carlo: n<2 guard, no crash — percentile_rank stays within bounds.
    assert report.montecarlo.n_permutations == 50
    assert 0.0 <= report.montecarlo.percentile_rank <= 100.0

    # What-if: zero trades -> every scenario collapses to baseline (0.0), no
    # crash on min/max/sum over an empty trade list.
    assert report.whatif.baseline_pnl_net == 0.0
    assert report.whatif.ex_worst_trade_pnl == 0.0
    assert report.whatif.ex_best_trade_pnl == 0.0
    assert report.whatif.ex_top3_winners_pnl == 0.0
    assert report.whatif.missed_signal_pnl == 0.0

    # Report-level sanity: no NaN/inf leaked into any numeric field.
    for value in (
        report.run.observed_sharpe,
        report.run.observed_pnl_net,
        report.bootstrap.pnl_ci_low,
        report.bootstrap.pnl_ci_high,
        report.montecarlo.percentile_rank,
    ):
        assert np.isfinite(value)


def test_run_identity_echoes_execution_mode_and_validation_status():
    """G2 — RunIdentity must echo which fill model produced the underlying
    trades, so a robustness.json is auditable after the fact even when the
    source_dir has since been deleted or reused."""
    inputs = RunInputs(
        trades=[],
        equity=[],
        initial_capital=1000.0,
        strategy="echo_run",
        date_from="2026-01-01",
        date_to="2026-01-01",
        source_dir="/nonexistent/echo",
        metrics={"execution_mode": "nautilus_trade_fill", "validation_status": "VALIDATED"},
    )

    report = runner.run(inputs=inputs, seed=42, n_trials=10, n_resamples=50, n_permutations=50)

    assert report.run.execution_mode == "nautilus_trade_fill"
    assert report.run.validation_status == "VALIDATED"


def test_run_identity_echoes_exit_model():
    """G1 residual (judgment-day round 1) — RunIdentity must echo which
    exit-decision model (native_bracket vs bar_close_heuristic) produced
    the underlying trades, same reasoning as execution_mode/validation_status."""
    inputs = RunInputs(
        trades=[],
        equity=[],
        initial_capital=1000.0,
        strategy="echo_run",
        date_from="2026-01-01",
        date_to="2026-01-01",
        source_dir="/nonexistent/echo",
        metrics={
            "execution_mode": "nautilus_trade_fill",
            "validation_status": "VALIDATED",
            "exit_model": "native_bracket",
        },
    )

    report = runner.run(inputs=inputs, seed=42, n_trials=10, n_resamples=50, n_permutations=50)

    assert report.run.exit_model == "native_bracket"
