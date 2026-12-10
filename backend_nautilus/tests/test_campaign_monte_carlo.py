"""Monte Carlo campaign funding exposure contract."""
from backend_nautilus.analysis.stats.mc_engine import simulate


def test_undeclared_funding_stress_needs_no_settlement_exposure():
    trade = {'pnl': 1, 'legs': [
        {'role': 'entry', 'notional': 100, 'liquidity': 'maker'},
        {'role': 'exit', 'notional': 100, 'liquidity': 'taker'},
    ]}
    costs = {'source': 'operator', 'maker_fee': [0, 0],
             'taker_fee': [0, 0], 'slippage': [0, 0]}
    args = dict(capital=100, seed=7, n_sims=2, dropout=0,
                source_sha256='a' * 64)
    result = simulate([trade] * 30, cost_ranges=costs, **args)
    assert result['status'] == 'ok'
    assert result['funding_stress'] == 'not_applied (no verified exposure)'
    assert result == simulate([trade] * 30, cost_ranges=costs, **args)
    funded = simulate([trade] * 30, cost_ranges={**costs, 'funding': [0, 0]}, **args)
    assert funded['status'] == 'insufficient'
    assert 'funding' in funded['reason']
