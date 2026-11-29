import sqlite3

from backend_nautilus.tests.test_campaign_performance import setup


URL = '/api/campaigns/camp1/candidates/cand1/evidence'


def seed_evidence(db, session='session-2026-05-01', digest='a' * 64):
    from backend_nautilus.campaign.evidence_ingest import _DDL
    with sqlite3.connect(db) as conn:
        conn.execute(_DDL)
        conn.execute('ALTER TABLE campaign_ingested_evidence ADD COLUMN superseded_by TEXT')
        conn.execute('INSERT INTO campaign_ingested_evidence VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                     ('b' * 64, 'camp1', 'cand1', 'testnet', session, digest,
                      '/private/copy', None, 1, 2, 'testnet', 3, None, '/private/ref'))


def test_evidence_get_projects_only_safe_identifiers_and_digests(setup):
    client, db, _ = setup
    seed_evidence(db, session='/private/session', digest='/private/digest')
    response = client.get(URL)
    assert response.status_code == 200
    row = response.json()[0]
    assert row['session_id'] is None and row['snapshot_sha256'] is None and row['superseded_by'] is None
    assert '/private' not in response.text


def test_evidence_get_preserves_valid_dotted_session_id(setup):
    client, db, _ = setup
    seed_evidence(db, session='session.v1')
    response = client.get(URL)
    assert response.status_code == 200
    assert response.json()[0]['session_id'] == 'session.v1'


def test_evidence_get_uses_one_snapshot_during_campaign_replacement(setup, monkeypatch):
    from backend_nautilus.api import campaign_routes
    client, db, _ = setup
    with sqlite3.connect(db) as conn:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute("UPDATE campaigns SET oos_from='2026-05-01', oos_to='2026-05-31' WHERE campaign_id='camp1'")
    seed_evidence(db)
    original = campaign_routes._redact_campaign
    def replace(store, campaign_id, payload):
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE campaigns SET oos_from='2030-01-01', oos_to='2030-01-31' WHERE campaign_id='camp1'")
        return original(store, campaign_id, payload)
    monkeypatch.setattr(campaign_routes, '_redact_campaign', replace)
    response = client.get(URL)
    assert response.status_code == 200
    assert '2026-05-01' not in response.text
    assert '[reservado]' in response.text


def test_orphan_evidence_fails_closed(setup):
    client, db, _ = setup
    seed_evidence(db)
    with sqlite3.connect(db) as conn:
        conn.execute('PRAGMA foreign_keys=OFF')
        conn.execute("DELETE FROM campaigns WHERE campaign_id='camp1'")
    response = client.get(URL)
    assert response.status_code == 409
    assert response.json() == {'detail': 'Campaign evidence integrity check failed'}


def test_run_report_invalid_approved_parameters_are_unavailable(setup):
    client, db, _ = setup
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE campaign_candidates SET params_json=?, approved_params_sha256=?, owner_approval_ts_ms=1 WHERE candidate_id='cand1'", ('[]', 'a' * 64))
    response = client.get('/api/campaigns/camp1/candidates/cand1/run-report')
    assert response.status_code == 200
    assert response.json()['inferred_parameters_approved'] is False
    assert response.json()['inferred_parameters_json'] is None


def test_funnel_open_response_matches_safe_get(setup, monkeypatch):
    from backend_nautilus.api import campaign_actions as actions
    from backend_nautilus.campaign.funnel import FunnelStore
    client, db, _ = setup
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', 'test-token')
    funnel = FunnelStore(db)
    funnel.open_funnel('camp1', 2)
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO campaign_funnel_discards VALUES ('camp1','cand1','/private/2026-05-01',1)")
    monkeypatch.setattr(actions, '_funnel', lambda campaign_id: funnel)
    response = client.post('/api/campaigns/camp1/funnel/open', json={'k': 2}, headers={'Host': 'localhost', 'X-RTB-Campaign-Action': '1', 'X-RTB-Live-Token': 'test-token'})
    assert response.status_code == 200
    assert response.json() == client.get('/api/campaigns/camp1/funnel').json()
    assert '/private' not in response.text

    class Existing:
        def freeze(self, *args): pass
        def discard(self, *args): pass
    monkeypatch.setattr(actions, '_existing_funnel', lambda campaign_id: Existing())
    headers = {'Host': 'localhost', 'X-RTB-Campaign-Action': '1', 'X-RTB-Live-Token': 'test-token'}
    for path, body in [('freeze', {}), ('discard', {'candidate_id': 'cand1', 'reason': 'operator'})]:
        response = client.post('/api/campaigns/camp1/funnel/' + path, json=body, headers=headers)
        assert response.status_code == 200
        assert response.json() == client.get('/api/campaigns/camp1/funnel').json()
        assert '/private' not in response.text


def test_evidence_post_never_exposes_private_copy_paths(setup, monkeypatch):
    from backend_nautilus.api import campaign_actions as actions
    from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore
    client, db, root = setup
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', 'test-token')
    monkeypatch.setattr(actions, '_RESULTS_ROOT', root)
    def ingest(*args, **kwargs):
        row = {'evidence_id': 'a' * 64, 'kind': 'paper', 'session_id': 'session-1',
               'snapshot_sha256': 'b' * 64, 'snapshot_copy_path': '/private/snapshot',
               'replay_copy_dir': '/private/replay', 'ingested_at_ms': 1}
        with sqlite3.connect(db) as conn:
            conn.row_factory = sqlite3.Row
            return kwargs['project'](conn, row)
    monkeypatch.setattr(EvidenceIngestStore, 'ingest', ingest)
    response = client.post(URL, json={'kind': 'paper', 'session_dir': str(root)}, headers={'Host': 'localhost', 'X-RTB-Campaign-Action': '1', 'X-RTB-Live-Token': 'test-token'})
    assert response.status_code == 200
    assert '/private' not in response.text and 'snapshot_copy_path' not in response.json()
    assert response.json()['session_id'] == 'session-1'


def test_job_reads_project_child_result(setup, monkeypatch):
    from backend_nautilus.api import campaign_actions as actions
    client, _, _ = setup
    row = {'job_id': 'j', 'campaign_id': 'camp1', 'candidate_id': 'cand1', 'status': 'done',
           'exit_code': 0, 'started_at': None, 'ended_at': None,
           'result': {'status': 'BLOCKED', 'reason': '/private/exception', 'kind': 'paper', 'count': 3}}
    monkeypatch.setattr(actions.job_runner, 'get', lambda job_id: row)
    monkeypatch.setattr(actions.job_runner, 'list', lambda campaign_id: [row])
    for path in ('/api/campaigns/jobs/j', '/api/campaigns/jobs?campaign_id=camp1'):
        response = client.get(path)
        assert response.status_code == 200
        assert '/private' not in response.text
        result = response.json()[0]['result'] if isinstance(response.json(), list) else response.json()['result']
        assert result['status'] == 'BLOCKED' and result['kind'] == 'paper'
