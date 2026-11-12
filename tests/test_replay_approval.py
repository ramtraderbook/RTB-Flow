import pytest

from backend.generator.fitness import FitnessEvaluator, FitnessFilters
from backend.generator.replay_approval import replay_approval, ReplayApprovalError


BASE = dict(profit_factor=1.0, max_drawdown_pct=15.0, total_trades=10,
            win_rate=40.0, max_consecutive_losses=15, avg_trade=0.0,
            avg_win=1.0, avg_loss=-1.0)
CURVE = [{'equity': 1}, {'equity': 2}]
FILTERS = FitnessFilters(min_trades=10, max_stagnation_pct=0, min_payout_ratio=1)


@pytest.mark.parametrize('key,value,filter_name', [
    ('profit_factor', 0.99, 'min_profit_factor'), ('max_drawdown_pct', 15.01, 'max_drawdown_pct'),
    ('total_trades', 9, 'min_trades'), ('win_rate', 39.99, 'min_win_rate'),
    ('max_consecutive_losses', 16, 'max_consecutive_losses'), ('avg_trade', -0.01, 'min_avg_trade_pnl'), ('avg_win', 0.99, 'min_payout_ratio'),
])
def test_boundaries_match_evaluator(key, value, filter_name):
    for metrics in (BASE, {**BASE, key: value}):
        verdict = replay_approval(metrics, CURVE, None, FILTERS, '2026-01-01', '2026-01-02', 'r')
        expected = FitnessEvaluator(FILTERS).evaluate('x', metrics, CURVE, []).passes_filters
        assert (verdict['verdict'] == 'APPROVED') == expected
        check = next(c for c in verdict['checks'] if c['filter'] == filter_name)
        assert check['passed'] == (metrics is BASE)
    assert verdict['verdict'] == 'REJECTED'


def test_order_and_stagnation_and_payout_disabled():
    filters = FitnessFilters(min_trades=10, max_stagnation_pct=50)
    v = replay_approval(BASE, [{'equity': 1}, {'equity': 1}], None, filters, 'a', 'b', 'r')
    assert v['verdict'] == 'APPROVED'
    assert [c['filter'] for c in v['checks']] == ['has_trades', 'min_profit_factor', 'max_drawdown_pct', 'min_trades', 'min_win_rate', 'max_consecutive_losses', 'min_avg_trade_pnl', 'max_stagnation_pct']
    assert all(set(c) == {'filter', 'observed', 'required', 'comparison', 'passed'} for c in v['checks'])
    v = replay_approval(BASE, [{'equity': 1}, {'equity': 1}, {'equity': 1}], None, filters, 'a', 'b', 'r')
    assert v['verdict'] == 'REJECTED'
    assert next(c for c in v['checks'] if c['filter'] == 'max_stagnation_pct')['passed'] is False


def test_negative_drawdown_and_percent_win_rate():
    v = replay_approval({**BASE, 'max_drawdown_pct': -15.0, 'win_rate': 40}, CURVE, None, FILTERS, 'a', 'b', 'r')
    assert v['verdict'] == 'APPROVED'
    checks = {c['filter']: c for c in v['checks']}
    assert checks['max_drawdown_pct']['observed'] == 15.0
    assert checks['min_win_rate']['observed'] == 40.0


@pytest.mark.parametrize('key', ['profit_factor', 'max_drawdown_pct', 'total_trades', 'win_rate', 'max_consecutive_losses', 'avg_trade', 'avg_win', 'avg_loss'])
def test_missing_or_nan_fails_closed(key):
    for metrics in ({k: v for k, v in BASE.items() if k != key}, {**BASE, key: float('nan')}):
        with pytest.raises(ReplayApprovalError):
            replay_approval(metrics, CURVE, None, FILTERS, 'a', 'b', 'r')


def test_zero_trades_rejected():
    filters = FitnessFilters(min_profit_factor=0, max_drawdown_pct=100, min_trades=0, min_win_rate=0, max_stagnation_pct=100)
    metrics = {**BASE, 'total_trades': 0}
    assert FitnessEvaluator(filters).evaluate('x', metrics, [], []).passes_filters
    verdict = replay_approval(metrics, [], None, filters, 'a', 'b', 'r')
    assert verdict['verdict'] == 'REJECTED'
    assert verdict['checks'][0] == {'filter': 'has_trades', 'observed': 0, 'required': 1, 'comparison': '>=', 'passed': False}


def test_trades_without_equity_observations_fail_closed():
    import pytest as _pytest

    from backend.generator.fitness import FitnessFilters
    from backend.generator.replay_approval import ReplayApprovalError, replay_approval

    metrics = {"total_trades": 12, "profit_factor": 2.0, "max_drawdown_pct": 5.0, "win_rate": 60.0,
               "max_consecutive_losses": 2, "avg_trade": 1.0, "avg_win": 3.0, "avg_loss": -1.0}
    permissive = FitnessFilters(min_profit_factor=0.0, max_drawdown_pct=100.0, min_trades=0,
                                min_win_rate=0.0, max_consecutive_losses=10**6,
                                min_avg_trade_pnl=-1e9, max_stagnation_pct=100.0)
    for curve in ([],):
        with _pytest.raises(ReplayApprovalError):
            replay_approval(metrics, curve, [], permissive, "2026-03-01", "2026-03-31", "run_1")


def test_single_completed_native_trade_has_complete_equity():
    from backend_nautilus.backtest.metrics import BacktestMetrics

    curve = [{"timestamp": 1773148500000000000, "equity": 1005.0,
              "peak": 1005.0, "drawdown_pct": 0.0}]
    trades = [{"pnl_net": 5.0, "entry_fee": 0.2, "exit_fee": 0.2,
               "exit_reason": "take_profit_1"}]
    filters = FitnessFilters(min_trades=1, min_win_rate=0, max_stagnation_pct=100)
    metrics = BacktestMetrics.calculate_from_event_ledger(trades, 1000.0, curve)
    assert metrics["total_trades"] == 1
    assert FitnessEvaluator(filters).evaluate("x", metrics, curve, trades).passes_filters
    assert replay_approval(metrics, curve, trades, filters,
                           "2026-03-01", "2026-03-31", "fresh")["verdict"] == "APPROVED"
