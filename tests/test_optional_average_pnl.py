"""Explicit opt-out must preserve legacy defaults and both screening/Replay paths."""
import pytest

from backend.generator.fitness import FitnessEvaluator, FitnessFilters
from backend.generator.replay_approval import operator_filters_from_run_config, replay_approval


@pytest.mark.parametrize('llm', [False, True])
def test_average_pnl_opt_out_survives_stored_run_and_replay(llm):
    targets = {'min_pf': 0, 'max_dd': 100, 'min_trades': 1, 'min_win_rate': 0,
               'max_stagnation': 100, 'min_avg_pnl': 0, 'min_avg_pnl_enabled': False}
    auto = {'min_profit_factor': 0, 'max_drawdown_pct': 100, 'min_trades': 1,
            'min_win_rate': 0, 'max_stagnation_pct': 100, 'min_avg_trade_pnl': 0,
            'min_avg_trade_pnl_enabled': False}
    config = {'fitness_targets': targets} if llm else auto
    filters = operator_filters_from_run_config(config)
    metrics = dict(total_trades=1, profit_factor=0, max_drawdown_pct=1,
                   win_rate=0, max_consecutive_losses=1, avg_trade=-1)
    curve = [{'equity': 999}]
    assert FitnessEvaluator(filters).evaluate('x', metrics, curve, []).passes_filters
    verdict = replay_approval(metrics, curve, [], filters, '2026-03-01', '2026-03-02', 'r')
    assert verdict['verdict'] == 'APPROVED'
    assert 'min_avg_trade_pnl' not in [c['filter'] for c in verdict['checks']]


def test_legacy_average_pnl_still_rejects_negative_average():
    filters = FitnessFilters(min_profit_factor=0, max_drawdown_pct=100, min_trades=1,
                             min_win_rate=0, max_stagnation_pct=100)
    result = FitnessEvaluator(filters).evaluate('x', dict(total_trades=1, profit_factor=0,
        max_drawdown_pct=1, win_rate=0, max_consecutive_losses=1, avg_trade=-1), [{'equity':999}], [])
    assert not result.passes_filters
    assert any(f.startswith('AvgTrade ') for f in result.filter_failures)
