import hashlib
import json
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
    rows = [row('replay', replay, {}), row('paper', snapshot, {'artifact_refs': {'snapshot': snapshot, 'metrics': metrics, 'trades': trades}}), row('testnet', test_ref, {'accepted_sessions': [{'snapshot_path': test['path'], 'snapshot_sha256': test['sha256']}], 'sessions_root': str(tmp_path)})]
    driver = object.__new__(CampaignDriver)
    driver._store = SimpleNamespace(_db_path=str(evidence[0]), list_gate_results=lambda _: rows)
    driver._campaign_id, driver._candidate_id = 'c', 'd'
    assert driver._verify_approval_artifacts() is None
    path = Path(paper['snapshot_copy_path'] if kind == 'paper' else testnet['snapshot_copy_path'])
    path.with_name(path.name + '.sig').write_text('{}')
    assert driver._verify_approval_artifacts() is not None
