"""True-WFO forward evidence safety."""
import hashlib
import json

from backend_nautilus.campaign import true_wfo


def _seal(value):
    raw = json.dumps(value).encode()
    return raw, hashlib.sha256(raw).hexdigest()


def test_machine_true_wfo_is_opt_in_and_sensitivity_requires_it(tmp_path):
    import pytest
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    from backend_nautilus.campaign.machine import apply_gate_result
    from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at

    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'c')
    _seed_candidate_at(db, 'c', 'd', 'WFO_PASSED')
    def result(gate):
        return GateResult(gate_id=gate, campaign_id='c', candidate_id='d', verdict=Verdict.PASS,
                          artifact_path=None, artifact_sha256=None, details={}, produced_at_ms=0)
    with pytest.raises(Exception):
        apply_gate_result(store, result('true_wfo'), ts_ms=0)
    assert store.get_candidate('d')['state'] == 'WFO_PASSED'
    store._conn.execute('UPDATE campaign_candidates SET params_json=? WHERE candidate_id=?',
                        (json.dumps({'true_wfo': {}}), 'd'))
    with pytest.raises(Exception):
        apply_gate_result(store, result('sensitivity'), ts_ms=0)
    assert store.get_candidate('d')['state'] == 'WFO_PASSED'
    gate_id = apply_gate_result(store, result('true_wfo'), ts_ms=0)
    assert store.get_candidate('d')['state'] == 'WFO_PASSED'
    row = next(row for row in store.list_gate_results('d') if row['id'] == gate_id)
    assert row['verdict'] == 'ENGINE_ERROR'
    store.close()


def test_open_forward_position_is_inconclusive():
    metrics, metrics_hash = _seal({'native_open_trades': 1})
    trades, trades_hash = _seal([])
    result = true_wfo.forward_trade_integrity(metrics, metrics_hash, trades, trades_hash, holding_bound_days=1)
    assert result == {'ok': False, 'reason': 'open position at forward window end (entry time not exported)'}


def test_forward_evidence_requires_verified_hashes_and_bounded_trades():
    metrics, mh = _seal({'native_open_trades': 0})
    trades, th = _seal([{'entry_time': 1704067200000, 'exit_time': 1704240000000}])
    assert not true_wfo.forward_trade_integrity(metrics, mh, trades, th, holding_bound_days=1)['ok']
    assert not true_wfo.forward_trade_integrity(metrics, '0' * 64, trades, th, holding_bound_days=3)['ok']
    assert true_wfo.forward_trade_integrity(metrics, mh, trades, th, holding_bound_days=3)['ok']
