import json
from dataclasses import asdict

import pytest

from backend_nautilus.analysis.wfo.contracts import FoldResult, SegmentMetrics, WfoRunIdentity
from backend_nautilus.analysis.wfo.report import build_report
from backend_nautilus.campaign.gates.analysis_gates import WfoGate
from backend_nautilus.campaign.gates.base import GateContext
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.reporting import _recompute_verdict


def segment(profit):
    return SegmentMetrics(total_pnl_pct=profit, total_pnl=profit, total_trades=1,
                          win_rate=1, sharpe_ratio=1, execution_mode='nautilus_trade_fill',
                          validation_status='VALIDATED', source_dir='fixture')


def report(profits):
    folds = [FoldResult(i, segment(10), segment(p), 0, ['2026-01-01', '2026-01-02'],
                        ['2026-01-03', '2026-01-04'], 0) for i, p in enumerate(profits)]
    identity = WfoRunIdentity('s', '2026-01-01', '2026-01-04', len(folds), 2, 2, 0, 0, False)
    return build_report(folds, identity=identity)


@pytest.mark.parametrize('profits,positive,share', [([8, 2, -3, 0], [8., 2.], .8), ([1, 1], [1., 1.], .5), ([-1, 0], [], None), ([3], [3.], 1.)])
def test_report_concentration(profits, positive, share):
    result = report(profits)
    payload = json.loads(json.dumps(asdict(result)))
    assert payload['fold_profit_concentration'] == {'max_profitable_fold_share': share,
        'profitable_fold_profits': positive, 'total_positive_profit': sum(positive),
        'n_profitable_folds': len(positive)}
    assert result.verdict == 'FAIL'  # all examples have at least 60% decay


class Store:
    def assert_window_is_in_sample(self, **kwargs):
        pass




def evaluate(tmp_path, payload, threshold=.65, accept_warning=False):
    path = tmp_path / 'wfo.json'
    payload['strategy_yaml_sha256'] = 'h'
    path.write_text(json.dumps(payload))
    ctx = GateContext(campaign_id='c', candidate_id='x', strategy_name='s', results_root='.', now_ms=0, minted_yaml_sha256='h')
    return WfoGate(Store(), accept_warning=accept_warning, max_fold_profit_share=threshold).evaluate(ctx, wfo_json_path=str(path))


def test_tampered_share_refused(tmp_path):
    from backend_nautilus.campaign.errors import ReportIntegrityError
    payload = asdict(report([100, 10]))
    payload['verdict'] = 'PASS'
    payload['fold_profit_concentration']['max_profitable_fold_share'] = .5
    result = evaluate(tmp_path, payload)
    assert result.verdict == Verdict.ENGINE_ERROR
    details = {'wfo_verdict': 'PASS', 'max_fold_profit_share': .65,
               'max_profitable_fold_share': .5, 'folds': payload['folds']}
    with pytest.raises(ReportIntegrityError):
        _recompute_verdict('wfo', details, candidate_id='x')


def test_fail_remains_fail(tmp_path):
    result = evaluate(tmp_path, asdict(report([-10, -10])))
    assert result.verdict == Verdict.FAIL
    assert _recompute_verdict('wfo', result.details, candidate_id='x') == Verdict.FAIL


@pytest.mark.parametrize('base,accept,profits,expected', [
    ('PASS', False, [10, 10], Verdict.PASS),
    ('WARNING', False, [10, 10], Verdict.INCONCLUSIVE),
    ('WARNING', True, [10, 10], Verdict.PASS),
    ('WARNING', True, [100, 10], Verdict.FAIL),
    ('PASS', False, [-1, -1], Verdict.INCONCLUSIVE),
])
def test_threshold_and_legacy(tmp_path, base, accept, profits, expected):
    payload = asdict(report(profits))
    payload['verdict'] = base
    del payload['fold_profit_concentration']
    result = evaluate(tmp_path, payload, accept_warning=accept)
    assert result.verdict == expected
    assert _recompute_verdict('wfo', result.details, candidate_id='x') == expected


def test_reporting_tampered_share_refused():
    from backend_nautilus.campaign.errors import ReportIntegrityError
    details = {'wfo_verdict': 'PASS', 'max_fold_profit_share': .65,
               'max_profitable_fold_share': .5, 'folds': asdict(report([100, 10]))['folds']}
    with pytest.raises(ReportIntegrityError):
        _recompute_verdict('wfo', details, candidate_id='x')


def test_reporting_fail_remains_fail():
    details = {'wfo_verdict': 'FAIL', 'max_fold_profit_share': .65,
               'max_profitable_fold_share': None, 'folds': asdict(report([-10, -10]))['folds']}
    assert _recompute_verdict('wfo', details, candidate_id='x') == Verdict.FAIL
