import pytest

from backend_nautilus.campaign.oat_policy import oat_verdict
from backend_nautilus.campaign.contracts import Verdict


@pytest.mark.parametrize(('baseline', 'fraction', 'invalid', 'expected'), [
    ({'status': 'VALID', 'trades': 12, 'pnl': 100}, 0.5, 0, Verdict.PASS),
    ({'status': 'VALID', 'trades': 12, 'pnl': 100}, 0.49, 0, Verdict.FAIL),
    ({'status': 'VALID', 'trades': 12, 'pnl': 0}, None, 0, Verdict.FAIL),
    ({'status': 'INVALID', 'trades': None, 'pnl': None}, None, 0, Verdict.INCONCLUSIVE),
    ({'status': 'VALID', 'trades': 12, 'pnl': 100}, 0.5, 1, Verdict.INCONCLUSIVE),
    ({'status': 'VALID', 'trades': 9, 'pnl': 100}, None, 0, Verdict.INCONCLUSIVE),
    ({'status': 'VALID', 'trades': 9, 'pnl': 0}, None, 0, Verdict.INCONCLUSIVE),
    ({'status': 'VALID', 'trades': 12, 'pnl': 0}, None, 1, Verdict.INCONCLUSIVE),
])
def test_oat_policy(baseline, fraction, invalid, expected):
    result = {'baseline': baseline, 'robust_fraction': fraction, 'n_invalid': invalid,
              'n_neighbours': 2}
    assert oat_verdict(result, 0.5) == expected


def test_distribution_uses_type7_and_all_neighbours():
    from backend_nautilus.campaign.oat_policy import oat_summary
    evaluation = {'baseline': {'status': 'VALID', 'trades': 10, 'pnl': 100},
                  'n_invalid': 0, 'n_neighbours': 4, 'n_robust': 4, 'robust_fraction': 1,
                  'per_point': [{'offset': i, 'pnl': pnl, 'status': 'VALID'}
                                for i, pnl in enumerate([0, 40, 60, 80], 1)]}
    declaration = {'criterion': 'distribution-v1'}
    verdict = oat_verdict(evaluation, 0.5, declaration)
    assert verdict == Verdict.FAIL
    summary = oat_summary(evaluation, 0.5, verdict, declaration)
    assert summary['profitable_fraction'] == 0.75
    assert summary['median_pnl'] == 50
    assert summary['p25_pnl'] == 30
    assert summary['criterion'] == 'distribution-v1'


@pytest.mark.parametrize('pnls,expected', [
    ([10, 50, 50, 90], Verdict.PASS),
    ([0, 50, 50, 90], Verdict.FAIL),
    ([-3, 0, 50, 90], Verdict.FAIL),
    ([1, 1, 1, 1], Verdict.FAIL),
])
def test_distribution_boundaries(pnls, expected):
    points = [{'offset': i + 1, 'pnl': pnl, 'status': 'VALID'} for i, pnl in enumerate(pnls)]
    evaluation = {'baseline': {'status': 'VALID', 'trades': 10, 'pnl': 100},
                  'n_invalid': 0, 'n_neighbours': len(points), 'per_point': points}
    assert oat_verdict(evaluation, 0.5, {'criterion': 'distribution-v1'}) == expected


def test_distribution_insufficient_baseline_trades_fails():
    evaluation = {'baseline': {'status': 'VALID', 'trades': 9, 'pnl': 100}, 'n_invalid': 0}
    assert oat_verdict(evaluation, 0.5, {'criterion': 'distribution-v1'}) == Verdict.FAIL
    evaluation['n_invalid'] = 1
    assert oat_verdict(evaluation, 0.5, {'criterion': 'distribution-v1'}) == Verdict.INCONCLUSIVE
