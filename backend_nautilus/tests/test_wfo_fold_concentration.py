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


@pytest.mark.parametrize('threshold,share,expected', [(None, .8, Verdict.PASS), (.65, .8, Verdict.FAIL), (.65, .5, Verdict.PASS), (.65, None, Verdict.INCONCLUSIVE)])
def test_gate_and_reporting(tmp_path, threshold, share, expected):
    path = tmp_path / 'wfo.json'
    path.write_text(json.dumps({'run': {'strategy': 's', 'date_from': '2026-01-01', 'date_to': '2026-01-04'},
        'strategy_yaml_sha256': 'h', 'verdict': 'PASS', 'folds': [],
        'fold_profit_concentration': {'max_profitable_fold_share': share}}))
    ctx = GateContext(campaign_id='c', candidate_id='x', strategy_name='s', results_root='.', now_ms=0, minted_yaml_sha256='h')
    gate = WfoGate(Store(), accept_warning=False, max_fold_profit_share=threshold)
    result = gate.evaluate(ctx, wfo_json_path=str(path))
    assert result.verdict == expected
    assert result.details['max_profitable_fold_share'] == share
    assert _recompute_verdict('wfo', result.details, candidate_id='x') == expected
