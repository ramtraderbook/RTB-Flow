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
