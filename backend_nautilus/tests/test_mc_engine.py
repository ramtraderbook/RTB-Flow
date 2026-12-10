import numpy as np
import pytest

from backend_nautilus.analysis.stats.mc_engine import simulate, evaluate_policy, resample

HASH = 'a' * 64
GRID = 8 * 60 * 60 * 1000
ZERO = {'source': 'operator', 'maker_fee': [0, 0], 'taker_fee': [0, 0], 'slippage': [0, 0], 'funding': [0, 0]}


def trade(pnl=0, exit_ms=GRID, windows=None):
    return {'pnl': pnl, 'entry_time_ms': GRID - 10000, 'exit_time_ms': exit_ms,
            'legs': [{'role': 'entry', 'notional': 100, 'liquidity': 'maker'},
                     {'role': 'exit', 'notional': 100, 'liquidity': 'taker'}],
            'funding_windows': [{'timestamp_ms': GRID, 'notional': 100}] if windows is None else windows}


def run(trades, **kwargs):
    options = dict(capital=100, seed=7, n_sims=1, method='permutation', dropout=0,
                   cost_ranges=ZERO, source_sha256=HASH)
    options.update(kwargs)
    return simulate(trades, **options)


def test_dropout_cannot_pass_without_exposure():
    with pytest.raises(ValueError):
        run([trade(-1)] * 30, dropout=1)
    result = run([trade(-1)], dropout=0.5, n_sims=100)
    assert result['status'] == 'insufficient'
    assert evaluate_policy(result) == 'INCONCLUSIVE'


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
    trades = [trade(5)] * 40
    def run(shock):
        r = {'source': 'operator', 'maker_fee': [shock, shock], 'taker_fee': [shock, shock], 'slippage': [shock, shock], 'funding': [shock, shock]}
        return simulate(trades, capital=1000, seed=5, cost_ranges=r, source_sha256=HASH)
    a, b = run(0), run(0.01)
    assert a['status'] == b['status'] == 'ok'
    assert b['profit']['p50'] < a['profit']['p50']
    assert b['drawdown_pct']['p90'] >= a['drawdown_pct']['p90']


@pytest.mark.parametrize(('exit_ms', 'windows', 'status'), [
    (GRID - 1000, [], 'ok'),
    (GRID, [{'timestamp_ms': GRID, 'notional': 100}], 'ok'),
    (GRID + 1000, [{'timestamp_ms': GRID, 'notional': 100}], 'ok'),
    (GRID, [], 'insufficient'),
    (GRID - 1000, [{'timestamp_ms': GRID, 'notional': 100}], 'insufficient'),
    (GRID + 1000, [{'timestamp_ms': GRID + 1, 'notional': 100}], 'insufficient'),
])
def test_funding_boundary(exit_ms, windows, status):
    result = run([trade(exit_ms=exit_ms, windows=windows)])
    assert result['status'] == status
    if status == 'insufficient':
        assert result['reason']


def test_exposure_missing_and_provenance():
    t = trade()
    for legs in (t['legs'][:1], [{**t['legs'][0], 'liquidity': None}, t['legs'][1]],
                 [{**t['legs'][0], 'role': 'exit'}, t['legs'][1]]):
        result = run([{**t, 'legs': legs}])
        assert result['status'] == 'insufficient' and result['reason']
    for digest in (None, '', 'z' * 64):
        result = run([t], source_sha256=digest)
        assert result['status'] == 'insufficient' and result['reason']
    for broken in ({**t, 'entry_time_ms': None}, {**t, 'exit_time_ms': GRID - 20000},
                   {**t, 'funding_windows': [{'timestamp_ms': GRID, 'notional': 0}]},
                   {**t, 'exit_time_ms': GRID * 2, 'funding_windows': t['funding_windows']}):
        result = run([broken])
        assert result['status'] == 'insufficient' and result['reason']
    result = run([t])
    assert result['source_sha256'] == HASH
    assert result['config']['block_length'] == 5
    assert 'uncalibrated' in result['config']['block_policy']
    assert result == run([t])


def test_per_leg_cost_and_hand_computed_statistics():
    costs = {**ZERO, 'maker_fee': [0.01, 0.01], 'taker_fee': [0.02, 0.02]}
    result = run([trade(10)], cost_ranges=costs)
    assert result['profit'] == {'p10': 7, 'p50': 7, 'p90': 7}
    assert result['drawdown_pct'] == {'p50': 0, 'p80': 0, 'p90': 0, 'p95': 0}
    assert result['expectancy'] == {'p2.5': 7, 'p50': 7, 'p97.5': 7}
    assert result['losing_streak'] == {'p50': 0, 'p90': 0}
    assert result['ruin_probability'] == 0
    assert result['config']['percentile_method'] == 'linear'
    loss = run([trade(-60)])
    assert loss['drawdown_pct'] == {'p50': 60, 'p80': 60, 'p90': 60, 'p95': 60}
    assert loss['profit'] == {'p10': -60, 'p50': -60, 'p90': -60}
    assert loss['losing_streak'] == {'p50': 1, 'p90': 1}
    assert loss['expectancy'] == {'p2.5': -60, 'p50': -60, 'p97.5': -60}
    assert loss['ruin_probability'] == 1
    two = run([trade(10), trade(-20)], n_sims=2)
    assert two['profit'] == {'p10': -10, 'p50': -10, 'p90': -10}
    assert two['drawdown_pct']['p90'] == 20


def test_policy_boundaries():
    r = {'status': 'ok', 'trade_count': 30, 'drawdown_pct': {'p90': 30}, 'profit': {'p10': 0}}
    assert evaluate_policy(r) == 'PASS'
    assert evaluate_policy({**r, 'trade_count': 29}) == 'INCONCLUSIVE'
    assert evaluate_policy({**r, 'drawdown_pct': {'p90': 30.0001}}) == 'FAIL'
    assert evaluate_policy({**r, 'profit': {'p10': -0.0001}}) == 'FAIL'
