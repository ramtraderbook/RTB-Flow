import hashlib
import json
from pathlib import Path

import pytest

from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.tests.test_campaign_evidence_ingest import evidence, ingest
from backend_nautilus.tests.test_campaign_library_execution import inputs
from backend_nautilus.tests.test_campaign_driver import (
    _make_store, _seed_campaign, _seed_candidate_at, _make_driver,
    _FakeJobManager, _write_metrics, _run, _NOW_MS, _OOS_FROM, _OOS_TO,
    _seed_dual_replay_proof, _seed_dual_wfo_proof,
)


def test_oos_recovers_after_bind_crash(tmp_path, monkeypatch):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'cand1', 'CRIBADO_PASSED')
    _seed_dual_replay_proof(store, tmp_path)
    _seed_dual_wfo_proof(store, tmp_path)
    store._conn.execute("UPDATE campaign_candidates SET state='LATENCY_PASSED' WHERE candidate_id='cand1'")
    output = tmp_path / 'oos'
    _write_metrics(output, {'date_from': _OOS_FROM, 'date_to': _OOS_TO, 'result_class': 'VALIDATED'})
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
    def crash(*args):
        raise RuntimeError('interrupted')
    monkeypatch.setattr(driver, '_bind_oos_verdict_if_consuming', crash)
    with pytest.raises(RuntimeError):
        _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(oos_results_dir=str(output))))
    assert store.get_oos_status('camp1') == (True, False)
    fresh = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]))
    _run(fresh.advance(now_ms=_NOW_MS))
    assert store.get_oos_status('camp1') == (True, True)


def _seed_approval_replay(store, tmp_path, yaml_digest, strategy):
    from backend_nautilus.tests import test_campaign_driver as helpers
    from backend_nautilus.campaign.driver import CampaignDriver
    original = helpers._write_metrics
    def write_metrics(path, payload):
        original(path, {**payload, 'strategy': strategy, 'strategy_yaml_sha256': yaml_digest})
    def make_driver(store, tmp_path, *, job_manager, campaign_id, candidate_id):
        return CampaignDriver(store, campaign_id=campaign_id, candidate_id=candidate_id,
                              strategy_name=strategy, strategies_dir=str(tmp_path / 'strategies'),
                              results_root=str(tmp_path / 'results'), logs_dir=str(tmp_path / 'logs'),
                              job_manager=job_manager)
    store._conn.execute("UPDATE campaign_candidates SET state='CRIBADO_PASSED' WHERE candidate_id='d'")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(helpers, '_write_metrics', write_metrics)
        patch.setattr(helpers, '_make_driver', make_driver)
        patch.setattr(helpers, '_STRATEGY', strategy)
        _seed_dual_replay_proof(store, tmp_path, campaign_id='c', candidate_id='d')
        _seed_dual_wfo_proof(store, tmp_path, campaign_id='c', candidate_id='d')


@pytest.mark.parametrize('damage', ['none', 'missing_snapshot', 'changed_replay', 'changed_paper', 'changed_testnet'])
def test_approval_checks_artifacts(tmp_path, damage, evidence, monkeypatch):
    paper = ingest(evidence)
    evidence[3]['mode'] = 'testnet'
    (evidence[1] / 'snapshot.json').write_text(json.dumps(evidence[3]))
    testnet = ingest(evidence, 'testnet', False)
    db = str(evidence[0])
    store = CampaignStore(db)
    _seed_approval_replay(store, tmp_path, evidence[3]['strategy_yaml_sha256'], evidence[3]['strategy'])
    store._conn.execute("UPDATE campaign_candidates SET state='TESTNET_PASSED' WHERE candidate_id='d'")
    snapshot = Path(paper['snapshot_copy_path'])
    testnet_snapshot = Path(testnet['snapshot_copy_path'])
    digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    ref = {'path': str(snapshot), 'sha256': digest(snapshot)}
    session = {'snapshot_path': str(testnet_snapshot), 'snapshot_sha256': digest(testnet_snapshot)}
    paths = {}
    for gate in ('paper', 'testnet'):
        path = tmp_path / (gate + '.json')
        paths[gate] = path
        path.write_text(json.dumps({'sessions': [{'snapshot_path': str(testnet_snapshot.relative_to(tmp_path)), 'snapshot_sha256': digest(testnet_snapshot)}]}) if gate == 'testnet' else '{}')
        details = {'accepted_sessions': [session], 'sessions_root': str(tmp_path), 'min_sessions': 1, 'max_age_days': 30, 'policy': {'min_sessions': 1, 'max_age_days': 30, 'now_ms': int(evidence[3].get('heartbeat_ts', 0)) + 1}} if gate == 'testnet' else ({'artifact_refs': {name: ref for name in ('metrics', 'trades', 'snapshot')}} if gate == 'paper' else {})
        store._conn.execute('INSERT INTO campaign_gate_results (campaign_id,candidate_id,gate_id,verdict,artifact_path,artifact_sha256,details_json,produced_at_ms) VALUES (?,?,?,?,?,?,?,?)', ('c','d',gate,'PASS',str(path),digest(path),json.dumps(details),0))
    if damage == 'missing_snapshot':
        snapshot.unlink()
    elif damage.startswith('changed_') and damage != 'changed_replay':
        paths[damage.removeprefix('changed_')].write_text('tampered')
    driver = _make_driver(store, tmp_path, job_manager=_FakeJobManager([]), campaign_id='c', candidate_id='d')
    if damage == 'changed_replay':
        replay_path = Path(store._conn.execute("SELECT artifact_path FROM campaign_gate_results WHERE candidate_id='d' AND gate_id='replay' AND verdict='PASS'").fetchone()[0])
        original = driver._approval_evidence_links
        def tamper_after_guard():
            links = original()
            replay_path.write_text('tampered')
            return links
        monkeypatch.setattr(driver, '_approval_evidence_links', tamper_after_guard)
    result = _run(driver.advance(now_ms=_NOW_MS, allow_approved_for_real=True))
    assert result.verdict == (Verdict.PASS if damage == 'none' else Verdict.INCONCLUSIVE)
    if damage == 'changed_replay':
        assert 'artifact hash mismatch' in result.details['reason']
