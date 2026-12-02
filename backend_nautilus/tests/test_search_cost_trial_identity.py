import hashlib
import json

from backend_nautilus.approval.optimization_checkpoint import _dispatches
from backend_nautilus.campaign.search_cost import SearchCostStore
from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at


def test_optimization_dispatch_and_gate_share_identity(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'MINTED')
    metrics = {'capital': 1000, 'leverage': 5, 'slippage_pct': 0.02, 'fees_pct': 0.05,
               'maker_fees_pct': 0.02, 'latency_model_ms': {'base': 0},
               'date_from': '2026-02-01', 'date_to': '2026-02-28',
               'strategy_yaml_sha256': 'abc', 'execution_mode': 'nautilus_trade_fill'}
    raw = json.dumps(metrics).encode()
    result = tmp_path / 'result'
    result.mkdir()
    (result / 'metrics.json').write_bytes(raw)
    cribado = tmp_path / 'cribado'
    cribado.mkdir()
    cribado_raw = json.dumps({**metrics, 'execution_mode': 'compat_fixed_slippage',
                              'fill_model': 'n/a_compat_mode'}).encode()
    (cribado / 'metrics.json').write_bytes(cribado_raw)
    artifact = {'points': [{'point_id': 'p0000', 'yaml_sha256': 'abc',
        'cribado': {'result_dir': str(cribado), 'metrics_sha256': hashlib.sha256(cribado_raw).hexdigest()},
        'replay': {'result_dir': str(result), 'metrics_sha256': hashlib.sha256(raw).hexdigest()}}]}
    dispatches = _dispatches(artifact, ('2026-02-01', '2026-02-28'))
    store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id='optimization',
        verdict='PASS', artifact_path=None, artifact_sha256=None,
        details_json=json.dumps({'dispatches': dispatches}), produced_at_ms=1)
    details = {'identity_version': 2, 'yaml_sha256': 'abc', 'window_from': '2026-02-01',
        'window_to': '2026-02-28', 'execution_config': {'capital': 1000, 'leverage': 5,
        'slippage_pct': 0.02, 'fees_pct': 0.05}, 'config_complete': True}
    store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id='replay',
        verdict='PASS', artifact_path=None, artifact_sha256=None,
        details_json=json.dumps({'search_cost': details}), produced_at_ms=2)
    assert SearchCostStore(db).count_trials('camp1') == 1
    details['execution_config']['leverage'] = 7
    store.record_gate_evidence_only(campaign_id='camp1', candidate_id='cand1', gate_id='cribado',
        verdict='PASS', artifact_path=None, artifact_sha256=None,
        details_json=json.dumps({'search_cost': details}), produced_at_ms=3)
    assert SearchCostStore(db).count_trials('camp1') == 2
