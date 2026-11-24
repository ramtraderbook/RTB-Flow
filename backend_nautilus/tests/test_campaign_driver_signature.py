import hashlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend_nautilus.tests.test_campaign_evidence_ingest import evidence, ingest
from backend_nautilus.tests.test_campaign_library_execution import inputs


@pytest.mark.parametrize('kind', ['paper', 'testnet'])
def test_approval_revalidates_signatures(evidence, tmp_path, kind):
    from backend_nautilus.campaign.driver import CampaignDriver
    paper = ingest(evidence)
    evidence[3]['mode'] = 'testnet'
    (evidence[1] / 'snapshot.json').write_text(json.dumps(evidence[3]))
    testnet = ingest(evidence, 'testnet', False)
    def ref(path):
        return {'path': str(path), 'sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest()}
    snapshot = ref(paper['snapshot_copy_path'])
    metrics = ref(Path(paper['replay_copy_dir']) / 'metrics.json')
    trades = ref(Path(paper['replay_copy_dir']) / 'trades.json')
    replay = ref(tmp_path / 'replay' / 'metrics.json')
    test = ref(testnet['snapshot_copy_path'])
    evidence_file = tmp_path / 'accepted.json'
    evidence_file.write_text(json.dumps({'sessions': [{'snapshot_path': str(Path(test['path']).relative_to(tmp_path)), 'snapshot_sha256': test['sha256']}]}))
    test_ref = ref(evidence_file)
    def row(gate, artifact, details):
        return {'gate_id': gate, 'verdict': 'PASS', 'artifact_path': artifact['path'], 'artifact_sha256': artifact['sha256'], 'details_json': json.dumps(details)}
    rows = [row('replay', replay, {}), row('paper', snapshot, {'artifact_refs': {'snapshot': snapshot, 'metrics': metrics, 'trades': trades}}), row('testnet', test_ref, {'accepted_sessions': [{'session_id': 's1', 'snapshot_path': test['path'], 'snapshot_sha256': test['sha256']}], 'sessions_root': str(tmp_path), 'min_sessions': 1, 'max_age_days': 1, 'policy': {'min_sessions': 1, 'max_age_days': 1, 'now_ms': 1704067300000}})]
    driver = object.__new__(CampaignDriver)
    driver._store = SimpleNamespace(_db_path=str(evidence[0]), list_gate_results=lambda _: rows)
    driver._campaign_id, driver._candidate_id = 'c', 'd'
    assert driver._verify_approval_artifacts() is None
    path = Path(paper['snapshot_copy_path'] if kind == 'paper' else testnet['snapshot_copy_path'])
    path.with_name(path.name + '.sig').write_text('{}')
    assert driver._verify_approval_artifacts() is not None


@pytest.mark.parametrize('case', ['enough', 'below', 'legacy_only', 'stale', 'missing_policy'])
def test_approval_excludes_legacy_and_enforces_policy(evidence, tmp_path, caplog, case):
    from backend_nautilus.campaign.driver import CampaignDriver
    paper = ingest(evidence)
    evidence[3]['mode'] = 'testnet'
    (evidence[1] / 'snapshot.json').write_text(json.dumps(evidence[3]))
    signed = ingest(evidence, 'testnet', False)
    evidence[3]['session_id'] = 'old'
    (evidence[1] / 'snapshot.json').write_text(json.dumps(evidence[3]))
    legacy = ingest(evidence, 'testnet', False)
    with sqlite3.connect(evidence[0]) as conn:
        conn.execute('UPDATE campaign_ingested_evidence SET signing_key_id=NULL WHERE evidence_id=?', (legacy['evidence_id'],))
    def ref(path):
        return {'path': str(path), 'sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest()}
    snapshot = ref(paper['snapshot_copy_path'])
    metrics = ref(Path(paper['replay_copy_dir']) / 'metrics.json')
    trades = ref(Path(paper['replay_copy_dir']) / 'trades.json')
    sessions = []
    for item in ([legacy] if case == 'legacy_only' else [legacy, signed]):
        sessions.append({'session_id': item['session_id'], 'snapshot_path': item['snapshot_copy_path'], 'snapshot_sha256': item['snapshot_sha256']})
    evidence_file = tmp_path / 'accepted.json'
    evidence_file.write_text(json.dumps({'sessions': [{'snapshot_path': str(Path(s['snapshot_path']).relative_to(tmp_path)), 'snapshot_sha256': s['snapshot_sha256']} for s in sessions]}))
    minimum = 2 if case == 'below' else 1
    now = 1704067300000 + (2 * 86400000 if case == 'stale' else 0)
    details = {'accepted_sessions': sessions, 'sessions_root': str(tmp_path), 'min_sessions': minimum, 'max_age_days': 1, 'policy': {'min_sessions': minimum, 'max_age_days': 1, 'now_ms': now}}
    if case == 'missing_policy':
        del details['policy']
    def row(gate, artifact, detail):
        return {'gate_id': gate, 'verdict': 'PASS', 'artifact_path': artifact['path'], 'artifact_sha256': artifact['sha256'], 'details_json': json.dumps(detail)}
    rows = [row('replay', metrics, {}), row('paper', snapshot, {'artifact_refs': {'snapshot': snapshot, 'metrics': metrics, 'trades': trades}}), row('testnet', ref(evidence_file), details)]
    driver = object.__new__(CampaignDriver)
    driver._store = SimpleNamespace(_db_path=str(evidence[0]), list_gate_results=lambda _: rows)
    driver._campaign_id, driver._candidate_id = 'c', 'd'
    before = evidence[0].read_bytes()
    result = driver._verify_approval_artifacts()
    if case == 'enough':
        assert result is None
        assert 'unsigned_legacy' in caplog.text
    else:
        assert result is not None
        assert ('policy' if case == 'missing_policy' else 'threshold') in result
    assert evidence[0].read_bytes() == before
