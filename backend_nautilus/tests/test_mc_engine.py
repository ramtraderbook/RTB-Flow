import numpy as np
import pytest

from backend_nautilus.analysis.stats.mc_engine import simulate, evaluate_policy, resample


def test_resampling_invariants():
    x = np.arange(100)
    assert sum(resample(x, 'permutation', np.random.default_rng(1))) == sum(x)
    assert len(resample(x, 'iid', np.random.default_rng(1))) == len(x)
    for method in ('moving_block', 'stationary_block'):
        y = resample(x, method, np.random.default_rng(1), block_length=5)
        assert len(y) == len(x)
        assert sum(np.diff(y) == 1) > 40
    y = resample(x, 'dropout', np.random.default_rng(1), dropout=0.1)
    assert 5 <= len(x) - len(y) <= 16


def test_determinism_and_insufficient():
    a = simulate([1, -2] * 20, capital=100, seed=7)
    assert a == simulate([1, -2] * 20, capital=100, seed=7)
    assert a['status'] == 'insufficient'
    assert evaluate_policy(a) == 'INCONCLUSIVE'


def test_cost_monotonic_and_sufficient():
    trades = [{'pnl': 5, 'legs': [{'notional': 100, 'liquidity': 'maker'}, {'notional': 100, 'liquidity': 'taker'}], 'funding_windows': [{'notional': 100}]}] * 40
    def run(shock):
        r = {'source': 'operator', 'maker_fee': [shock, shock], 'taker_fee': [shock, shock], 'slippage': [shock, shock], 'funding': [shock, shock]}
        return simulate(trades, capital=1000, seed=5, cost_ranges=r)
    a, b = run(0), run(0.01)
    assert a['status'] == b['status'] == 'ok'
    assert b['profit']['p50'] < a['profit']['p50']
    assert b['drawdown_pct']['p90'] >= a['drawdown_pct']['p90']


def test_policy_boundaries():
    r = {'status': 'ok', 'trade_count': 30, 'drawdown_pct': {'p90': 30}, 'profit': {'p10': 0}}
    assert evaluate_policy(r) == 'PASS'
    assert evaluate_policy({**r, 'trade_count': 29}) == 'INCONCLUSIVE'
    assert evaluate_policy({**r, 'drawdown_pct': {'p90': 30.0001}}) == 'FAIL'
    assert evaluate_policy({**r, 'profit': {'p10': -0.0001}}) == 'FAIL'
