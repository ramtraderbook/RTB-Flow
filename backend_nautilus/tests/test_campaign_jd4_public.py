import hashlib
import sqlite3

from fastapi import FastAPI
import pytest

from backend_nautilus.tests.test_campaign_actions_api import request
from backend_nautilus.tests.test_campaign_performance import setup, gate, metrics
from backend_nautilus.tests.test_campaign_evidence_ingest import evidence, inputs


@pytest.mark.parametrize('override', [{'gate_status': 'failed'}, {'validation_status': 'WARNING'}, {'is_promotable': False}])
def test_legacy_pass_rejects_contradictory_replay_metrics(setup, override):
    client, db, tmp = setup
    gate(db, 'replay', metrics(tmp, **override))
    before = hashlib.sha256(open(db, 'rb').read()).digest()
    response = client.get('/api/campaigns/camp1/candidates/cand1/report')
    assert response.status_code == 409
    assert hashlib.sha256(open(db, 'rb').read()).digest() == before


def test_historical_replay_fail_is_not_reclassified_by_current_gate(setup):
    # Stored FAIL from an earlier gate policy: the current classifier reads this
    # checkout's fidelity status and would say INCONCLUSIVE. A non-PASS verdict
    # never grants anything, so the report keeps it instead of refusing.
    client, db, tmp = setup
    gate(db, 'replay', metrics(tmp, result_class='EXPERIMENTAL', gate_status='untested'),
         {'result_class': 'EXPERIMENTAL'})
    with sqlite3.connect(db) as conn:
        # Production shape: legacy details without the cause-aware `reason`.
        conn.execute("UPDATE campaign_gate_results SET verdict='FAIL', details_json=json_remove(details_json, '$.reason') WHERE gate_id='replay'")
    response = client.get('/api/campaigns/camp1/candidates/cand1/report')
    assert response.status_code == 200
    replay = [g for g in response.json()['stages'] if g['gate_id'] == 'replay'][0]
    assert replay['verdict'] == 'FAIL'


def test_reasoned_historical_replay_fail_is_not_reclassified(setup):
    client, db, tmp = setup
    gate(db, 'replay', metrics(tmp, result_class='EXPERIMENTAL', gate_status='untested'),
         {'result_class': 'EXPERIMENTAL', 'gate_status': 'untested', 'reason': 'old failure'})
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE campaign_gate_results SET verdict='FAIL' WHERE gate_id='replay'")
    response = client.get('/api/campaigns/camp1/candidates/cand1/report')
    assert response.status_code == 200, response.text
    assert next(g for g in response.json()['stages'] if g['gate_id'] == 'replay')['verdict'] == 'FAIL'


def test_production_shaped_historical_replay_fail(setup):
    client, db, tmp = setup
    ref = metrics(tmp, result_class='EXPERIMENTAL', gate_status='untested',
                  validation_status='VALIDATED', is_promotable=True, total_trades=38)
    details = {'result_class': 'EXPERIMENTAL', 'execution_mode': 'nautilus_trade_fill',
               'total_trades': 38, 'min_trades_check': {'min_trades': 10, 'total_trades': 38, 'below_min': False},
               'source_results_dir': str(tmp), 'search_cost': {}, 'funnel_decisive': {}}
    gate(db, 'replay', ref, details)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE campaign_gate_results SET verdict='FAIL' WHERE gate_id='replay'")
    before = hashlib.sha256(open(db, 'rb').read()).digest()
    response = client.get('/api/campaigns/camp1/candidates/cand1/report')
    assert response.status_code == 200, response.text
    replay = next(g for g in response.json()['stages'] if g['gate_id'] == 'replay')
    assert replay['verdict'] == 'FAIL'
    assert hashlib.sha256(open(db, 'rb').read()).digest() == before


@pytest.mark.parametrize('case', ['identity', 'class', 'missing'])
def test_report_rejects_unbound_replay(setup, case):
    client, db, tmp = setup
    kwargs = {'strategy_yaml_sha256': 'b' * 64} if case == 'identity' else {'result_class': 'SCREENING'} if case == 'class' else {}
    gate(db, 'replay', metrics(tmp, **kwargs))
    if case == 'missing':
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE campaign_gate_results SET artifact_path=NULL, artifact_sha256=NULL WHERE gate_id='replay'")
    before = hashlib.sha256(open(db, 'rb').read()).digest()
    response = client.get('/api/campaigns/camp1/candidates/cand1/report')
    assert response.status_code == 409
    assert hashlib.sha256(open(db, 'rb').read()).digest() == before


def test_report_rejects_nul_artifact_path(setup):
    client, db, tmp = setup
    gate(db, 'replay', metrics(tmp))
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE campaign_gate_results SET artifact_path=? WHERE gate_id='replay'", ('bad\x00path',))
    response = client.get('/api/campaigns/camp1/candidates/cand1/report')
    assert response.status_code == 409
    assert 'bad' not in response.text


def test_ingest_real_transaction_projects_redacted_session(evidence, tmp_path, monkeypatch):
    import json
    from backend_nautilus.api import campaign_actions, campaign_routes
    from backend_nautilus.campaign.evidence_signing import sign_snapshot
    db, session, replay, snapshot, _ = evidence
    with sqlite3.connect(db) as conn:
        reserved = conn.execute("SELECT oos_from FROM campaigns WHERE campaign_id='c'").fetchone()[0].replace('-', '')
    snapshot['session_id'] = reserved
    (session / 'snapshot.json').write_text(json.dumps(snapshot), encoding='utf-8')
    sign_snapshot(session / 'snapshot.json')
    monkeypatch.setattr(campaign_routes, '_DB_PATH', str(db))
    monkeypatch.setattr(campaign_actions, '_RESULTS_ROOT', tmp_path)
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    app = FastAPI()
    app.include_router(campaign_actions.router)
    url = '/api/campaigns/c/candidates/d/evidence'
    payload = {'kind':'paper', 'session_dir':str(session), 'replay_dir':str(replay)}
    for _ in range(2):
        response = request(app, url, method='POST', payload=payload)
        assert response.status_code == 200, response.text
        assert response.json()['session_id'] == '[reservado]'
        assert reserved not in response.text


def test_ingest_projects_in_ingest_transaction(tmp_path, monkeypatch):
    from backend_nautilus.api import campaign_actions, campaign_routes
    db = tmp_path / 'campaign.db'
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE campaigns (campaign_id TEXT, oos_from TEXT, oos_to TEXT)')
        conn.execute('CREATE TABLE campaign_candidates (campaign_id TEXT, candidate_id TEXT)')
        conn.execute("INSERT INTO campaigns VALUES ('c', '2026-05-01', '2026-05-31')")
        conn.execute("INSERT INTO campaign_candidates VALUES ('c', 'd')")
    row = {'evidence_id': 'a'*64, 'kind':'testnet', 'session_id':'20260501', 'snapshot_sha256':'b'*64, 'ingested_at_ms':1}
    def ingest(self, *args, **kwargs):
        with sqlite3.connect(db) as conn:
            conn.row_factory = sqlite3.Row
            callback = kwargs.get('project')
            result = callback(conn, row) if callback else row
            conn.execute("UPDATE campaigns SET oos_from='2026-06-01', oos_to='2026-06-30' WHERE campaign_id='c'")
            return result
    monkeypatch.setattr(campaign_routes, '_DB_PATH', str(db))
    monkeypatch.setattr(campaign_actions, '_RESULTS_ROOT', tmp_path)
    monkeypatch.setattr(campaign_actions, '_ensure_exists', lambda **kwargs: None)
    monkeypatch.setattr(campaign_actions.EvidenceIngestStore, 'ingest', ingest)
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    app = FastAPI()
    app.include_router(campaign_actions.router)
    response = request(app, '/api/campaigns/c/candidates/d/evidence', method='POST', payload={'kind':'testnet', 'session_dir':'s'})
    assert response.status_code == 200
    assert response.json()['session_id'] == '[reservado]'
    assert '20260501' not in response.text


def test_invalid_supersession_is_still_inactive(setup):
    client, db, _ = setup
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE campaign_ingested_evidence (evidence_id TEXT, campaign_id TEXT, candidate_id TEXT, kind TEXT, session_id TEXT, ingested_at_ms INTEGER, snapshot_sha256 TEXT, superseded_by TEXT)')
        conn.execute('INSERT INTO campaign_ingested_evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?)', ('a'*64, 'camp1', 'cand1', 'paper', 'session', 1, 'b'*64, 'C:/private/path'))
    response = client.get('/api/campaigns/camp1/candidates/cand1/evidence')
    assert response.status_code == 200
    assert response.json()[0]['superseded_by'] is None
    assert response.json()[0]['superseded'] is True
    assert 'C:/private/path' not in response.text


def test_candidate_approval_is_validated_not_timestamp_only(setup):
    client, db, _ = setup
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE campaign_candidates SET owner_approval_ts_ms=123 WHERE candidate_id='cand1'")
    response = client.get('/api/campaigns/camp1/candidates')
    assert response.status_code == 200
    assert response.json()[0]['inferred_parameters_approved'] is False
    from backend_nautilus.campaign.authoring import compute_params_sha256
    params = '{"x": 1}'
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE campaign_candidates SET params_json=?, approved_params_sha256=? WHERE candidate_id='cand1'", (params, compute_params_sha256(params)))
    assert client.get('/api/campaigns/camp1/candidates').json()[0]['inferred_parameters_approved'] is True


def test_candidate_timestamps_and_transition_states_are_typed(setup):
    client, db, _ = setup
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE campaign_candidates SET updated_at_ms=? WHERE candidate_id='cand1'", ('C:/private/path',))
        conn.execute("INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,ts_ms,actor) VALUES ('camp1','cand1',?,?,1,'operator')", ('C:/private/path', 'MINTED'))
    candidates = client.get('/api/campaigns/camp1/candidates')
    assert candidates.status_code == 200
    assert candidates.json()[0]['updated_at_ms'] is None
    assert 'C:/private/path' not in candidates.text
    transitions = client.get('/api/campaigns/camp1/candidates/cand1/transitions')
    assert transitions.status_code == 200
    assert transitions.json()[-1]['from_state'] is None
    assert transitions.json()[-1]['to_state'] == 'MINTED'
    assert 'C:/private/path' not in transitions.text


def test_transition_states_do_not_echo_paths(setup):
    client, db, _ = setup
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,ts_ms,actor) VALUES ('camp1','cand1',?,?,1,'operator')", ('C:/private/path', 'MINTED'))
    response = client.get('/api/campaigns/camp1/candidates/cand1/transitions')
    assert response.status_code == 200
    assert response.json()[-1]['from_state'] is None
    assert response.json()[-1]['to_state'] == 'MINTED'
    assert 'C:/private/path' not in response.text


@pytest.mark.parametrize('invalid', ['.', '..'])
def test_funnel_dot_segments_are_not_public(setup, monkeypatch, invalid):
    from backend_nautilus.api import campaign_actions
    from backend_nautilus.campaign.funnel import FunnelStore
    client, db, _ = setup
    funnel = FunnelStore(db)
    funnel.open_funnel('camp1', 2)
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE campaign_funnels SET winner_candidate_id=? WHERE campaign_id=?', (invalid, 'camp1'))
        conn.execute('INSERT INTO campaign_funnel_members VALUES (?, 0, ?, 1, 1, NULL)', ('camp1', invalid))
    monkeypatch.setattr(campaign_actions, '_funnel', lambda _: funnel)
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', 'test-token')
    headers = {'Host': 'localhost', 'X-RTB-Campaign-Action': '1', 'X-RTB-Live-Token': 'test-token'}
    for response in (client.get('/api/campaigns/camp1/funnel'), client.post('/api/campaigns/camp1/funnel/open', json={'k': 2}, headers=headers)):
        assert response.status_code == 200
        assert response.json()['funnel']['winner_candidate_id'] is None
        assert response.json()['members'][0]['candidate_id'] is None


def test_evidence_without_transaction_projection_fails_closed(setup, monkeypatch):
    from backend_nautilus.api import campaign_actions
    client, db, root = setup
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', 'test-token')
    monkeypatch.setattr(campaign_actions, '_RESULTS_ROOT', root)
    monkeypatch.setattr(campaign_actions.EvidenceIngestStore, 'ingest', lambda *args, **kwargs: {'session_id': '20260501'})
    before = hashlib.sha256(open(db, 'rb').read()).digest()
    response = client.post('/api/campaigns/camp1/candidates/cand1/evidence', json={'kind': 'paper', 'session_dir': str(root)}, headers={'Host': 'localhost', 'X-RTB-Campaign-Action': '1', 'X-RTB-Live-Token': 'test-token'})
    assert response.status_code == 409
    assert response.json() == {'detail': 'Campaign evidence integrity check failed'}
    assert hashlib.sha256(open(db, 'rb').read()).digest() == before


def test_funnel_policy_path_is_not_public(tmp_path, monkeypatch):
    from backend_nautilus.api import campaign_actions, campaign_routes
    from backend_nautilus.campaign.funnel import _DDL
    db = tmp_path / 'campaign.db'
    with sqlite3.connect(db) as conn:
        for sql in _DDL:
            conn.execute(sql)
        conn.execute('CREATE TABLE campaigns (campaign_id TEXT, oos_from TEXT, oos_to TEXT)')
        conn.execute("INSERT INTO campaigns VALUES ('c', '2026-05-01', '2026-05-31')")
        conn.execute("INSERT INTO campaign_funnels VALUES ('c', 'C:/private/path', 2, 'OPEN', NULL, NULL, 1)")
    monkeypatch.setattr(campaign_routes, '_DB_PATH', str(db))
    app = FastAPI()
    app.include_router(campaign_actions.router)
    response = request(app, '/api/campaigns/c/funnel')
    assert response.status_code == 200
    assert response.json()['funnel']['policy_version'] is None
    assert 'C:/private/path' not in response.text


def test_funnel_lifecycle_verdicts_remain_public(tmp_path, monkeypatch):
    from backend_nautilus.api import campaign_actions, campaign_routes
    from backend_nautilus.campaign.funnel import _DDL
    db = tmp_path / 'campaign.db'
    with sqlite3.connect(db) as conn:
        for sql in _DDL:
            conn.execute(sql)
        conn.execute('CREATE TABLE campaigns (campaign_id TEXT, oos_from TEXT, oos_to TEXT)')
        conn.execute("INSERT INTO campaigns VALUES ('c', '2026-05-01', '2026-05-31')")
        conn.execute("INSERT INTO campaign_funnels VALUES ('c', 'funnel-v1', 2, 'FROZEN', 1, NULL, 2)")
        conn.execute("INSERT INTO campaign_funnel_attempts VALUES ('c', 0, 'a', 1, 'REJECTED_DOWNSTREAM', NULL, 1)")
        conn.execute("INSERT INTO campaign_funnel_attempts VALUES ('c', 1, 'b', 2, 'SKIPPED', NULL, 1)")
    monkeypatch.setattr(campaign_routes, '_DB_PATH', str(db))
    app = FastAPI()
    app.include_router(campaign_actions.router)
    response = request(app, '/api/campaigns/c/funnel')
    assert response.status_code == 200
    assert [row['verdict'] for row in response.json()['attempts']] == ['REJECTED_DOWNSTREAM', 'SKIPPED']


def test_freeze_pending_error_is_fixed(monkeypatch):
    from backend_nautilus.api import campaign_actions
    from backend_nautilus.campaign.funnel import FunnelNotReady
    class Funnel:
        def freeze(self, *args):
            raise FunnelNotReady(['20260501'])
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    monkeypatch.setattr(campaign_actions, '_existing_funnel', lambda _: Funnel())
    app = FastAPI()
    app.include_router(campaign_actions.router)
    response = request(app, '/api/campaigns/c/funnel/freeze', method='POST')
    assert response.status_code == 409
    assert response.json() == {'detail': 'Cribado pending'}
    assert '20260501' not in response.text


def test_orphan_job_reads_refuse_without_disclosing_or_writing(tmp_path, monkeypatch):
    from backend_nautilus.api import campaign_actions, campaign_routes
    db = tmp_path / 'campaign.db'
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE campaigns (campaign_id TEXT, oos_from TEXT, oos_to TEXT)')
    monkeypatch.setattr(campaign_routes, '_DB_PATH', str(db))
    record = {'job_id': 'j', 'campaign_id': 'orphan', 'candidate_id': '20260501', 'result': None}
    monkeypatch.setattr(campaign_actions.job_runner, 'list', lambda campaign_id: [record])
    monkeypatch.setattr(campaign_actions.job_runner, 'get', lambda job_id: record)
    app = FastAPI()
    app.include_router(campaign_actions.router)
    before = hashlib.sha256(db.read_bytes()).digest()
    for url in ('/api/campaigns/jobs?campaign_id=orphan', '/api/campaigns/jobs/j'):
        response = request(app, url)
        assert response.status_code == 409
        assert response.json() == {'detail': 'Campaign evidence integrity check failed'}
        assert '20260501' not in response.text
    assert hashlib.sha256(db.read_bytes()).digest() == before


def test_job_reads_keep_valid_campaign_and_redact_window(tmp_path, monkeypatch):
    from backend_nautilus.api import campaign_actions, campaign_routes
    db = tmp_path / 'campaign.db'
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE campaigns (campaign_id TEXT, oos_from TEXT, oos_to TEXT)')
        conn.execute("INSERT INTO campaigns VALUES ('c', '2026-05-01', '2026-05-31')")
    monkeypatch.setattr(campaign_routes, '_DB_PATH', str(db))
    record = {'job_id': 'j', 'campaign_id': 'c', 'candidate_id': '20260501', 'result': None}
    monkeypatch.setattr(campaign_actions.job_runner, 'list', lambda campaign_id: [record])
    monkeypatch.setattr(campaign_actions.job_runner, 'get', lambda job_id: record)
    app = FastAPI()
    app.include_router(campaign_actions.router)
    for url in ('/api/campaigns/jobs?campaign_id=c', '/api/campaigns/jobs/j'):
        response = request(app, url)
        assert response.status_code == 200
        assert '20260501' not in response.text
        assert '[reservado]' in response.text
