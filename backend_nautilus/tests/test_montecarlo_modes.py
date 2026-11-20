import dataclasses
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from backend_nautilus.analysis.returns import trade_returns
from backend_nautilus.analysis.stats.montecarlo import run_montecarlo
from backend_nautilus.analysis.loader import load_run
from backend_nautilus.analysis.runner import run

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / 'backend_nautilus/tests/fixtures/robustness_min_run'


def report(seed=42, **kwargs):
    return run(load_run(str(FIXTURE)), seed=seed, n_trials=5, n_permutations=50,
               analyses=['montecarlo', 'dsr'], **kwargs)


def test_stress_determinism_and_permutation_preserved():
    a = report()
    b = report()
    c = report(seed=43)
    assert a.montecarlo.stress_paths == b.montecarlo.stress_paths
    assert a.montecarlo.stress_paths != c.montecarlo.stress_paths
    costly = report(mc_cost_per_trade=3)
    old_a = dataclasses.asdict(a.montecarlo)
    old_c = dataclasses.asdict(costly.montecarlo)
    stress = old_a.pop('stress_paths')
    costly_stress = old_c.pop('stress_paths')
    assert old_a == old_c
    inputs = load_run(str(FIXTURE))
    rng = np.random.default_rng(np.random.SeedSequence(42).spawn(5)[1])
    baseline = dataclasses.asdict(run_montecarlo(trade_returns(inputs.trades, inputs.initial_capital),
                                                inputs.trades, inputs.initial_capital, rng, 50))
    baseline.pop('stress_paths')
    assert old_a == baseline
    assert costly_stress['final_profit_p50'] < stress['final_profit_p50']
    assert stress['drawdown_p50'] <= stress['drawdown_p80'] <= stress['drawdown_p90'] <= stress['drawdown_p95']
    assert stress['final_profit_p10'] <= stress['final_profit_p50'] <= stress['final_profit_p90']
    assert stress['expectancy_ci_low'] <= stress['expectancy_median'] <= stress['expectancy_ci_high']


def test_ruin_on_losing_series():
    inputs = load_run(str(FIXTURE))
    inputs = dataclasses.replace(inputs, trades=[dataclasses.replace(t, pnl_net=-600, haircut_cost_usdt=0) for t in inputs.trades])
    result = run(inputs, seed=1, n_permutations=10, analyses=['montecarlo'], mc_dropout_p=0)
    assert result.montecarlo.stress_paths.risk_of_ruin == 1.0


def test_cli_output_config_and_provenance(tmp_path):
    output = tmp_path / 'report.json'
    result = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/run_robustness.py'),
        '--input', str(FIXTURE), '--output', str(output), '--n-trials', '5',
        '--analyses', 'montecarlo,dsr', '--n-permutations', '20', '--mc-sims', '30',
        '--mc-cost-per-trade', '2', '--mc-slippage-max', '1', '--mc-dropout-p', '0.2',
        '--mc-ruin-floor', '0.4', '--trial-definition', 'campaign search-cost ledger'],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    data = json.loads(output.read_text())
    assert data['montecarlo']['stress_paths']['n_sims'] == 30
    assert data['config']['mc_cost_per_trade'] == 2
    assert data['config']['mc_slippage_max'] == 1
    assert data['config']['mc_dropout_p'] == 0.2
    assert data['config']['mc_ruin_floor'] == 0.4
    assert data['overfit_stats']['trial_definition'] == 'campaign search-cost ledger'
