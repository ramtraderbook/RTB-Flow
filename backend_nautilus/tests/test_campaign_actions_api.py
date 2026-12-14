import asyncio
import hashlib
import sqlite3

import httpx
import pytest
from fastapi import Depends, FastAPI


def request(app, path, host='127.0.0.1', headers=None, method='GET', payload=None):
    async def run():
        transport = httpx.ASGITransport(app=app, client=(host, 1234))
        defaults = {'Host': 'localhost', 'X-RTB-Campaign-Action': '1'} if method == 'POST' else {}
        defaults.update(headers or {})
        async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
            return await client.request(method, path, headers=defaults, json={} if method == 'POST' and payload is None else payload)
    return asyncio.run(run())


@pytest.mark.parametrize('token,host,headers,expected', [
    ('secret', '127.0.0.1', {}, 401),
    ('secret', '127.0.0.1', {'X-RTB-Live-Token': 'bad'}, 401),
    ('secret', '10.0.0.5', {'X-RTB-Live-Token': 'secret'}, 200),
    ('secret', '10.0.0.5', {'Authorization': 'Bearer secret'}, 200),
    ('', '127.0.0.1', {}, 200),
    ('', '::1', {}, 200),
    ('', '10.0.0.5', {}, 403),
    ('', 'testclient', {}, 403),
    ('', '10.0.0.5', {'X-Forwarded-For': '127.0.0.1'}, 403),
])
def test_mutation_access(monkeypatch, token, host, headers, expected):
    from backend_nautilus.api.campaign_actions import require_campaign_mutation_access
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', token)
    app = FastAPI()
    @app.post('/probe', dependencies=[Depends(require_campaign_mutation_access)])
    def probe():
        return {'ok': True}
    response = request(app, '/probe', host, headers, 'POST')
    assert response.status_code == expected
    if expected == 401:
        assert response.json() == {'detail': 'campaign mutation requires a valid live token'}
    if expected == 403:
        assert response.json() == {'detail': 'campaign mutations are loopback-only when RTB_LIVE_API_TOKEN is unset'}


@pytest.mark.parametrize('populated', [False, True])
def test_reads_are_read_only(tmp_path, monkeypatch, populated):
    from backend_nautilus.api import campaign_routes
    from backend_nautilus.campaign.funnel import FunnelStore
    db = tmp_path / 'campaign.db'
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE campaign_candidates (campaign_id TEXT, candidate_id TEXT)')
        if populated:
            from backend_nautilus.campaign.funnel import _DDL
            for ddl in _DDL:
                conn.execute(ddl)
            conn.execute('CREATE TABLE campaigns (campaign_id TEXT, oos_from TEXT, oos_to TEXT)')
            conn.execute("INSERT INTO campaigns VALUES ('c', '2026-05-01', '2026-05-31')")
            conn.execute("INSERT INTO campaign_funnels VALUES ('c', 'funnel-v1', 2, 'OPEN', NULL, NULL, 1)")
            conn.execute("INSERT INTO campaign_candidates VALUES ('c', 'a'), ('other', 'b')")
            conn.execute('CREATE TABLE campaign_stage_runs (run_id TEXT, campaign_id TEXT, candidate_id TEXT, stage TEXT, status TEXT, attempt INTEGER, heartbeat_at_ms INTEGER, deadline_at_ms INTEGER)')
            conn.execute("INSERT INTO campaign_stage_runs VALUES ('r','c','a','replay','RUNNING',1,10,20), ('s','other','b','replay','RUNNING',1,10,20)")
    expected_funnel = FunnelStore.__new__(FunnelStore)
    expected_funnel.db_path = str(db)
    expected = expected_funnel.status('c') if populated else {'funnel': None, 'members': [], 'attempts': [], 'discards': []}
    monkeypatch.setattr(campaign_routes, '_DB_PATH', str(db))
    app = FastAPI()
    app.include_router(campaign_routes.router)
    before = hashlib.sha256(db.read_bytes()).digest()
    funnel = request(app, '/api/campaigns/c/funnel')
    runs = request(app, '/api/campaigns/c/stage-runs')
    assert funnel.status_code == 200 and funnel.json() == expected
    assert runs.status_code == 200
    assert runs.json() == ([{'run_id': 'r', 'candidate_id': 'a', 'stage': 'replay', 'status': 'RUNNING', 'attempt': 1, 'heartbeat_at_ms': 10, 'deadline_at_ms': 20}] if populated else [])
    assert hashlib.sha256(db.read_bytes()).digest() == before
    with sqlite3.connect(db) as conn:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert ('campaign_funnels' in names) == populated
    assert ('campaign_stage_runs' in names) == populated


def test_orphan_reads_fail_closed_without_writes(tmp_path, monkeypatch):
    from backend_nautilus.api import campaign_routes
    from backend_nautilus.campaign.funnel import _DDL
    db = tmp_path / 'campaign.db'
    with sqlite3.connect(db) as conn:
        for ddl in _DDL:
            conn.execute(ddl)
        conn.execute("INSERT INTO campaign_funnels VALUES ('orphan', 'funnel-v1', 2, 'OPEN', NULL, NULL, 1)")
        conn.execute('CREATE TABLE campaign_stage_runs (campaign_id TEXT)')
        conn.execute("INSERT INTO campaign_stage_runs VALUES ('orphan')")
    monkeypatch.setattr(campaign_routes, '_DB_PATH', str(db))
    app = FastAPI()
    app.include_router(campaign_routes.router)
    before = hashlib.sha256(db.read_bytes()).digest()
    for endpoint in ('funnel', 'stage-runs'):
        response = request(app, '/api/campaigns/orphan/' + endpoint)
        assert response.status_code == 409
        assert response.json() == {'detail': 'Campaign evidence integrity check failed'}
    assert hashlib.sha256(db.read_bytes()).digest() == before


def test_multistep_web_argv_passes_cli_timestamp_guard(tmp_path):
    import subprocess
    from backend_nautilus.api import campaign_actions as actions

    body = actions.RunBody(max_steps=2, run_timeout_s=10, cleanup_timeout_s=2,
                           staging_root=str(tmp_path / 'staging'), examples=str(tmp_path / 'examples'),
                           smoke_from='2026-01-01', smoke_to='2026-01-02')
    argv = actions._build_run_argv(tmp_path / 'missing.db', 'c', 'd', 'cfg', body,
                                   {'staging_root': body.staging_root, 'examples': body.examples})
    assert '--ts-ms' not in argv
    result = subprocess.run(argv, cwd=actions._PROJECT_ROOT, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0  # Missing database, after parsing and the timestamp guard.
    assert '--ts-ms requires --max-steps 1' not in result.stdout + result.stderr
    assert 'database' in (result.stdout + result.stderr).lower()


def _job_read_db(tmp_path, monkeypatch):
    """Job reads redact the campaign's reserved window, so they need its row."""
    import sqlite3
    from backend_nautilus.api import campaign_routes
    db = tmp_path / 'jobs-campaign.db'
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE campaigns (campaign_id TEXT, oos_from TEXT, oos_to TEXT)')
        conn.execute("INSERT INTO campaigns VALUES ('c', '2026-05-01', '2026-05-31')")
    monkeypatch.setattr(campaign_routes, '_DB_PATH', str(db))


def test_job_result_public_projection(tmp_path, monkeypatch):
    _job_read_db(tmp_path, monkeypatch)
    from fastapi import FastAPI
    from backend_nautilus.api import campaign_actions as actions

    runner = actions.CampaignJobRunner()
    config = 'a' * 64
    runner.records['j'] = dict(job_id='j', campaign_id='c', candidate_id='d', status='done', exit_code=0,
        result={'status': 'OPTIMIZED', 'config_id': config, 'next_action': f'rerun with --config-id {config}',
                'error': 'C:/secret', 'steps': 2}, started_at=None, ended_at=None)
    monkeypatch.setattr(actions, 'job_runner', runner)
    app = FastAPI(); app.include_router(actions.router)
    expected = {'status': 'OPTIMIZED', 'config_id': config, 'next_action': 'rerun_with_config', 'steps': 2}
    assert request(app, '/api/campaigns/jobs/j').json()['result'] == expected
    assert request(app, '/api/campaigns/jobs?campaign_id=c').json()[0]['result'] == expected
    advisory = {'id': 'funding_table', 'severity': 'advisory', 'message': 'Funding coverage is incomplete or unavailable.'}
    runner.records['j']['result'] = {'status': 'STEP_LIMIT', 'advisories': [advisory]}
    assert request(app, '/api/campaigns/jobs/j').json()['result']['advisories'] == [advisory]
    assert request(app, '/api/campaigns/jobs?campaign_id=c').json()[0]['result']['advisories'] == [advisory]
    runner.records['j']['result'] = {'status': 'CONTROL', 'config_id': '../secret', 'next_action': 'C:/secret', 'steps': True}
    assert request(app, '/api/campaigns/jobs/j').json()['result'] == {'status': 'CONTROL'}
    runner.records['j']['result'] = {'status': 'BLOCKED', 'error': 'C:/secret'}
    assert request(app, '/api/campaigns/jobs/j').json()['result'] == {'status': 'BLOCKED'}


def test_web_job_lifecycle(tmp_path, monkeypatch):
    _job_read_db(tmp_path, monkeypatch)
    import json
    import threading
    import time
    from backend_nautilus.api import campaign_actions as actions
    gate = threading.Event()
    observed = {}

    class FakeProcess:
        def __init__(self, args, **kwargs):
            observed.update(args=args, kwargs=kwargs)
            kwargs['stdout'].write(b'noise\n{"status":"ok"}\n')
        def wait(self):
            gate.wait(5)
            return 3

    monkeypatch.setattr(actions, '_RESULTS_ROOT', tmp_path)
    monkeypatch.setattr(actions, '_ensure_exists', lambda **kwargs: None)
    monkeypatch.setattr(actions, '_config_for_candidate', lambda *args: 'cfg')
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', 'secret')
    monkeypatch.setattr(actions, 'job_runner', actions.CampaignJobRunner(FakeProcess))
    app = FastAPI()
    app.include_router(actions.router)
    url = '/api/campaigns/c/candidates/d/run'
    body = dict(max_steps=1, run_timeout_s=10, cleanup_timeout_s=2,
                staging_root=str(tmp_path / 'staging'), examples=str(tmp_path / 'examples'),
                smoke_from='2026-01-01', smoke_to='2026-01-02')
    assert request(app, url, method='POST', payload=body).status_code == 401
    headers = {'X-RTB-Live-Token': 'secret'}
    assert request(app, url, method='POST', payload={**body, 'examples': str(tmp_path.parent / 'outside')}, headers=headers).status_code == 422
    assert request(app, url, method='POST', payload={}, headers=headers).status_code == 422
    response = request(app, url, method='POST', payload=body, headers=headers)
    assert response.status_code == 202
    job_id = response.json()['job_id']
    assert request(app, url, method='POST', payload=body, headers=headers).status_code == 409
    gate.set()
    for _ in range(200):
        job = request(app, '/api/campaigns/jobs/' + job_id).json()
        if job['status'] in ('done', 'error', 'timeout'):
            break
        time.sleep(.01)
    assert job['status'] == 'error' and job['exit_code'] == 3 and job['result'] == {}
    assert request(app, '/api/campaigns/jobs?campaign_id=c').json()[0]['job_id'] == job_id
    assert 'RTB_LIVE_API_TOKEN' not in observed['kwargs']['env']
    import sys
    args = observed['args']
    assert args[:4] == [sys.executable, '-B', 'scripts/run_campaign.py', 'run']
    assert args[4:12] == ['--db', str(actions.Path(actions._db_path()).resolve()), '--config-id', 'cfg', '--campaign-id', 'c', '--candidate-id', 'd']
    assert args[12:22] == ['--results-root', str(tmp_path.resolve()), '--smoke-from', '2026-01-01', '--smoke-to', '2026-01-02', '--actor', 'web-operator', '--max-steps', '1']
    assert args[22:] == ['--run-timeout-s', '10.0', '--cleanup-timeout-s', '2.0', '--staging-root', str(tmp_path / 'staging'), '--examples', str(tmp_path / 'examples')]
    assert 'secret' not in repr(args)
    assert 'secret' not in (tmp_path / 'campaign_web_jobs' / (job_id + '.log')).read_text()
    assert not actions.job_runner.list('other')
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    assert request(app, url, host='10.0.0.5', method='POST', payload=body).status_code == 403
    assert len(actions.job_runner.list('c')) == 1
    for change in ({'max_steps': 0}, {'max_steps': 21}, {'run_timeout_s': 0},
                   {'cleanup_timeout_s': 3601}, {'smoke_from': '2026-01-03'},
                   {'actor': 'bad actor'}, {'replay_results_dir': str(tmp_path.parent / 'outside')}):
        assert request(app, url, method='POST', payload={**body, **change}).status_code == 422
    assert len(actions.job_runner.list('c')) == 1


@pytest.mark.parametrize('code', [0, 3, 4])
def test_runner_exit_codes(tmp_path, monkeypatch, code):
    import time
    from backend_nautilus.api import campaign_actions as actions
    class Process:
        def __init__(self, args, **kwargs):
            assert isinstance(args, list)
            kwargs['stdout'].write(b'{"ok":true}\n')
        def wait(self):
            return code
    monkeypatch.setattr(actions, '_RESULTS_ROOT', tmp_path)
    runner = actions.CampaignJobRunner(Process)
    body = actions.RunBody(max_steps=1, run_timeout_s=1, cleanup_timeout_s=1,
                           staging_root='s', examples='e', smoke_from='2026-01-01', smoke_to='2026-01-01')
    job_id = runner.start('c', 'd', ['program'], body)
    for _ in range(200):
        job = runner.get(job_id)
        if job['ended_at']:
            break
        time.sleep(.01)
    assert (job['exit_code'], job['status'], job['result']) == (code, 'done' if code == 0 else 'error', {'ok': True})
    assert job['started_at'] and job['ended_at']


def test_run_security_and_thresholds(tmp_path, monkeypatch):
    from backend_nautilus.api import campaign_actions as actions
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    monkeypatch.setattr(actions, '_RESULTS_ROOT', tmp_path)
    monkeypatch.setattr(actions, '_ensure_exists', lambda **kw: None)
    monkeypatch.setattr(actions, '_config_for_candidate', lambda *args: 'cfg')
    calls = []
    monkeypatch.setattr(actions.job_runner, 'start', lambda *args: calls.append(args) or 'job')
    app = FastAPI()
    app.include_router(actions.router)
    url = '/api/campaigns/c/candidates/d/run'
    body = dict(max_steps=3, run_timeout_s=10, cleanup_timeout_s=2, staging_root='s', examples='e', smoke_from='2026-01-01', smoke_to='2026-01-01')
    evidence = tmp_path / 'evidence'
    evidence.mkdir()
    outside = tmp_path.parent / 'outside-metrics-test.json'
    outside.write_text('{}')
    try:
        (evidence / 'metrics.json').symlink_to(outside)
    except OSError:
        pytest.skip('symlink creation unavailable')
    assert request(app, url, method='POST', payload={**body, 'cribado_results_dir': 'evidence'}).status_code == 422
    assert not calls
    for value in ('\\\\server\\share', 'bad\x00name', '.', 'CON', 'C:foo'):
        assert request(app, url, method='POST', payload={**body, 'examples': value}).status_code == 422
    response = request(app, url, method='POST', payload={**body, 'dsr_min': 0.8, 'sensitivity_n_trials': 3})
    assert response.status_code == 202
    argv = calls[-1][2]
    assert argv[argv.index('--dsr-min') + 1] == '0.8'
    assert argv[argv.index('--sensitivity-n-trials') + 1] == '3'


def test_run_wfo_and_producer_roots(tmp_path, monkeypatch):
    from backend_nautilus.api import campaign_actions as actions
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    monkeypatch.setattr(actions, '_RESULTS_ROOT', tmp_path)
    monkeypatch.setattr(actions, '_ensure_exists', lambda **kw: None)
    monkeypatch.setattr(actions, '_config_for_candidate', lambda *args: 'cfg')
    calls = []
    monkeypatch.setattr(actions.job_runner, 'start', lambda *args: calls.append(args) or 'job')
    app = FastAPI(); app.include_router(actions.router)
    url = '/api/campaigns/c/candidates/d/run'
    body = dict(max_steps=1, run_timeout_s=1, cleanup_timeout_s=1, staging_root='s', examples='e', smoke_from='2026-01-01', smoke_to='2026-01-01')
    for value in (0, -0.1, 1.1, 'nan'):
        assert request(app, url, method='POST', payload={**body, 'wfo_max_fold_profit_share': value}).status_code == 422
    for field in ('latency_results_root', 'scenarios_results_root'):
        assert request(app, url, method='POST', payload={**body, field: '../outside'}).status_code == 422
    assert not calls
    for value in (0.65, 1):
        response = request(app, url, method='POST', payload={**body, 'latency_results_root': 'latency', 'scenarios_results_root': 'scenarios', 'wfo_max_fold_profit_share': value})
        assert response.status_code == 202
        argv = calls[-1][2]
        assert argv[argv.index('--latency-results-root') + 1] == str(tmp_path / 'latency')
        assert argv[argv.index('--scenarios-results-root') + 1] == str(tmp_path / 'scenarios')
        assert float(argv[argv.index('--wfo-max-fold-profit-share') + 1]) == value


def test_evidence_api_security_paths_and_read_only(tmp_path, monkeypatch):
    from backend_nautilus.api import campaign_actions as actions, campaign_routes
    from backend_nautilus.campaign.evidence_ingest import EvidenceRejected, EvidenceIngestStore
    root, sessions = tmp_path / 'results', tmp_path / 'logs' / 'sessions'
    root.mkdir()
    sessions.mkdir(parents=True)
    db = tmp_path / 'db.sqlite'
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE sentinel (value TEXT)')
        conn.execute('CREATE TABLE campaigns (campaign_id TEXT, oos_from TEXT, oos_to TEXT)')
        conn.execute("INSERT INTO campaigns VALUES ('c', '2026-05-01', '2026-05-31')")
        conn.execute('CREATE TABLE campaign_candidates (campaign_id TEXT, candidate_id TEXT)')
        conn.execute("INSERT INTO campaign_candidates VALUES ('c', 'd')")
    monkeypatch.setattr(campaign_routes, '_DB_PATH', str(db))
    monkeypatch.setattr(actions, '_RESULTS_ROOT', root)
    monkeypatch.setattr(actions, '_PROJECT_ROOT', tmp_path)
    monkeypatch.setattr(actions, '_ensure_exists', lambda **kw: None)
    calls = []
    def ingest(self, *args, **kwargs):
        calls.append((args, kwargs))
        if args[3].name == 'bad':
            raise EvidenceRejected('bad evidence')
        # The real store projects inside its transaction; stubs must do the same.
        with sqlite3.connect(db) as conn:
            conn.row_factory = sqlite3.Row
            return kwargs['project'](conn, {'kind': args[0]})
    monkeypatch.setattr(EvidenceIngestStore, 'ingest', ingest)
    app = FastAPI()
    app.include_router(actions.router)
    url = '/api/campaigns/c/candidates/d/evidence'
    before = db.read_bytes()
    assert request(app, url).json() == []
    assert db.read_bytes() == before
    body = {'kind': 'testnet', 'session_dir': str(sessions / 'one')}
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', 'secret')
    assert request(app, url, method='POST', payload=body).status_code == 401
    assert request(app, url, method='POST', payload=body, headers={'X-RTB-Live-Token': 'secret', 'Origin': 'https://evil.example'}).status_code == 403
    assert request(app, url, method='POST', payload=body, headers={'X-RTB-Live-Token': 'secret', 'X-RTB-Campaign-Action': '0'}).status_code == 403
    assert request(app, url, host='10.0.0.5', method='POST', payload=body, headers={'Authorization': 'Bearer secret'}).status_code == 200
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    assert request(app, url, host='10.0.0.5', method='POST', payload=body).status_code == 403
    assert request(app, url, method='POST', payload=body, headers={'Host': 'evil.example'}).status_code == 403
    assert request(app, url, method='POST', payload={**body, 'session_dir': str(root / 'one'), 'replay_dir': str(sessions / 'two')}).status_code == 200
    assert calls[-1][1]['evidence_root'] == root.resolve()
    for bad in (str(tmp_path / 'outside'), '../outside', 'CON'):
        assert request(app, url, method='POST', payload={**body, 'session_dir': bad}).status_code == 422
    refusal = request(app, url, method='POST', payload={**body, 'session_dir': str(root / 'bad')})
    assert refusal.status_code == 409 and refusal.json() == {'detail': 'bad evidence'}
    assert db.read_bytes() == before
    with sqlite3.connect(db) as conn:
        assert {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")} == {'sentinel', 'campaigns', 'campaign_candidates'}


def test_evidence_real_refusal_preserves_database(tmp_path, monkeypatch):
    from backend_nautilus.api import campaign_actions as actions, campaign_routes
    db = tmp_path / 'db.sqlite'
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE sentinel (value TEXT)')
    monkeypatch.setattr(campaign_routes, '_DB_PATH', str(db))
    monkeypatch.setattr(actions, '_RESULTS_ROOT', tmp_path)
    monkeypatch.setattr(actions, '_ensure_exists', lambda **kw: None)
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    app = FastAPI()
    app.include_router(actions.router)
    before = db.read_bytes()
    response = request(app, '/api/campaigns/c/candidates/d/evidence', method='POST',
                       payload={'kind': 'testnet', 'session_dir': 'missing'})
    assert response.status_code == 409 and response.json() == {'detail': 'session directory missing'}
    assert db.read_bytes() == before


@pytest.mark.parametrize('reason,cause,expected', [
    ('unsigned', 'key_unavailable', 'key_unavailable'),
    ('unsigned', 'signing_failed', 'signing_failed'),
    ('unsigned', 'signing_disabled', 'signing_disabled'),
    ('unsigned', 'signature_missing', 'signature_missing'),
    ('unsigned', None, None),
    ('unsigned', 'private secret', None),
    ('identity mismatch', 'key_unavailable', None),
])
def test_evidence_signing_diagnostic_header(tmp_path, monkeypatch, reason, cause, expected):
    from backend_nautilus.api import campaign_actions as actions
    from backend.lab_app import LAB_CORS_ORIGINS
    from fastapi.middleware.cors import CORSMiddleware
    db = tmp_path / 'sentinel.db'
    db.write_bytes(b'unchanged')
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    monkeypatch.setattr(actions, '_RESULTS_ROOT', tmp_path)
    monkeypatch.setattr(actions, '_db_path', lambda: db)
    monkeypatch.setattr(actions, '_ensure_exists', lambda **kw: None)
    def reject(*args, **kwargs):
        exc = actions.EvidenceRejected(reason, signing_cause=cause)
        exc.signing_cause = cause  # Exercise the API boundary independently of the producer.
        raise exc
    monkeypatch.setattr(actions.EvidenceIngestStore, 'ingest', reject)
    app = FastAPI()
    app.add_middleware(CORSMiddleware, allow_origins=LAB_CORS_ORIGINS, allow_credentials=True, allow_methods=['*'], allow_headers=['*'])
    app.include_router(actions.router)
    response = request(app, '/api/campaigns/c/candidates/d/evidence', method='POST',
                       headers={'Origin': 'http://localhost:5173'}, payload={'kind': 'testnet', 'session_dir': 's'})
    assert response.status_code == 409 and response.json() == {'detail': reason}
    assert response.headers.get('X-RTB-Evidence-Signing-Cause') == expected
    if expected:
        assert 'x-rtb-evidence-signing-cause' in response.headers.get('access-control-expose-headers', '').lower()
    assert db.read_bytes() == b'unchanged'


def test_lab_factory_session_sidecar_exception_is_narrow(tmp_path, monkeypatch):
    from backend.lab_app import create_lab_app
    from backend_nautilus.api import campaign_actions as actions
    monkeypatch.setenv('RTB_DB_PATH', str(tmp_path / 'db.sqlite'))
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    monkeypatch.delenv('RTB_LAB_GENERATOR', raising=False)
    monkeypatch.delenv('RTB_LAB_AI', raising=False)
    monkeypatch.setattr(actions, '_RESULTS_ROOT', tmp_path)
    monkeypatch.setattr(actions, '_ensure_exists', lambda **kwargs: None)
    session = tmp_path / 'session'
    session.mkdir()
    target = tmp_path / 'target'
    target.write_text('untouched')
    try:
        (session / 'snapshot.json.signing_error.json').symlink_to(target)
    except OSError:
        pytest.skip('symlink unavailable')
    def reject(*args, **kwargs):
        raise actions.EvidenceRejected('unsigned', signing_cause='signature_missing')
    monkeypatch.setattr(actions.EvidenceIngestStore, 'ingest', reject)
    app = create_lab_app()
    url = '/api/campaigns/c/candidates/d/evidence'
    headers = {'Origin': 'http://localhost:5173'}
    body = {'kind': 'paper', 'session_dir': str(session)}
    response = request(app, url, method='POST', headers=headers, payload=body)
    assert response.status_code == 409
    assert response.headers['x-rtb-evidence-signing-cause'] == 'signature_missing'
    assert 'x-rtb-evidence-signing-cause' in response.headers['access-control-expose-headers'].lower()
    response = request(app, url, method='POST', payload={**body, 'replay_dir': str(session)})
    assert response.status_code == 422
    nested = session / 'nested'
    nested.mkdir()
    (nested / 'snapshot.json.signing_error.json').symlink_to(target)
    assert request(app, url, method='POST', payload=body).status_code == 422
    assert target.read_text() == 'untouched'


def test_postpaper_run_policy_flags(tmp_path, monkeypatch):
    from backend_nautilus.api import campaign_actions as actions
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    monkeypatch.setattr(actions, '_RESULTS_ROOT', tmp_path)
    monkeypatch.setattr(actions, '_ensure_exists', lambda **kw: None)
    monkeypatch.setattr(actions, '_config_for_candidate', lambda *args: 'cfg')
    calls = []
    monkeypatch.setattr(actions.job_runner, 'start', lambda *args: calls.append(args) or 'job')
    app = FastAPI()
    app.include_router(actions.router)
    body = dict(max_steps=1, run_timeout_s=1, cleanup_timeout_s=1, staging_root='s', examples='e',
                smoke_from='2026-01-01', smoke_to='2026-01-01', testnet_min_sessions=20,
                testnet_max_age_days=30, allow_real_approval_evidence=True)
    response = request(app, '/api/campaigns/c/candidates/d/run', method='POST', payload=body)
    assert response.status_code == 202
    argv = calls[0][2]
    assert argv[argv.index('--testnet-min-sessions') + 1] == '20'
    assert argv[argv.index('--testnet-max-age-days') + 1] == '30'
    assert '--allow-real-approval-evidence' in argv


def test_lexical_rejection_before_resolve(tmp_path, monkeypatch):
    from backend_nautilus.api import campaign_actions as actions
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    monkeypatch.setattr(actions, '_RESULTS_ROOT', tmp_path)
    app = FastAPI()
    app.include_router(actions.router)
    body = dict(max_steps=1, run_timeout_s=1, cleanup_timeout_s=1, staging_root='s', examples='\\\\server\\share', smoke_from='2026-01-01', smoke_to='2026-01-01')
    monkeypatch.setattr(actions.Path, 'resolve', lambda *args, **kwargs: pytest.fail('resolve called'))
    assert request(app, '/api/campaigns/c/candidates/d/run', method='POST', payload=body).status_code == 422


def test_junction_rejected(tmp_path, monkeypatch):
    import os
    import subprocess
    if os.name != 'nt': pytest.skip('Windows junction')
    from backend_nautilus.api import campaign_actions as actions
    target = tmp_path / 'target'
    target.mkdir()
    junction = tmp_path / 'junction'
    result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(junction), str(target)], capture_output=True)
    if result.returncode: pytest.skip('junction creation unavailable')
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    monkeypatch.setattr(actions, '_RESULTS_ROOT', tmp_path)
    app = FastAPI()
    app.include_router(actions.router)
    body = dict(max_steps=1, run_timeout_s=1, cleanup_timeout_s=1, staging_root='s', examples='junction', smoke_from='2026-01-01', smoke_to='2026-01-01')
    assert request(app, '/api/campaigns/c/candidates/d/run', method='POST', payload=body).status_code == 422


def test_outside_path_rejected_before_inspection(tmp_path, monkeypatch):
    import os
    from backend_nautilus.api import campaign_actions as actions
    root = tmp_path / 'results'
    root.mkdir()
    outside = tmp_path / 'outside'
    outside.mkdir()
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    monkeypatch.setattr(actions, '_RESULTS_ROOT', root)
    scanned = []
    original = os.scandir
    def scandir(path):
        scanned.append(str(path))
        return original(path)
    monkeypatch.setattr(actions.os, 'scandir', scandir)
    app = FastAPI()
    app.include_router(actions.router)
    body = dict(max_steps=1, run_timeout_s=1, cleanup_timeout_s=1, staging_root=str(outside),
                examples='e', smoke_from='2026-01-01', smoke_to='2026-01-01')
    response = request(app, '/api/campaigns/c/candidates/d/run', method='POST', payload=body)
    assert response.status_code == 422
    assert not scanned


def test_outer_deadline(tmp_path, monkeypatch):
    import time
    from backend_nautilus.api import campaign_actions as actions
    observed = {}
    class Process:
        def __init__(self, args, **kwargs): observed.update(kwargs)
        def wait(self): return 0
    monkeypatch.setattr(actions, '_RESULTS_ROOT', tmp_path)
    runner = actions.CampaignJobRunner(Process)
    body = actions.RunBody(max_steps=3, run_timeout_s=10, cleanup_timeout_s=2, staging_root='s', examples='e', smoke_from='2026-01-01', smoke_to='2026-01-01')
    job = runner.start('c', 'd', [], body)
    for _ in range(200):
        if runner.get(job)['ended_at']: break
        time.sleep(.01)
    assert observed['run_timeout_s'] >= 1e100
    assert observed['cleanup_timeout_s'] == 62


def test_real_containment_launcher(tmp_path, monkeypatch):
    import sys
    import time
    from backend_nautilus.api import campaign_actions as actions
    monkeypatch.setattr(actions, '_RESULTS_ROOT', tmp_path)
    monkeypatch.setattr(actions, '_ensure_exists', lambda **kwargs: None)
    monkeypatch.setattr(actions, '_config_for_candidate', lambda *args: 'cfg')
    monkeypatch.setattr(actions, '_build_run_argv', lambda *args: [sys.executable, '-c', 'print(\'{"status": "ok"}\')'])
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    monkeypatch.setattr(actions, 'job_runner', actions.CampaignJobRunner())
    app = FastAPI()
    app.include_router(actions.router)
    body = dict(max_steps=1, run_timeout_s=10, cleanup_timeout_s=5, staging_root='s', examples='e',
                smoke_from='2026-01-01', smoke_to='2026-01-01')
    response = request(app, '/api/campaigns/c/candidates/d/run', method='POST', payload=body)
    assert response.status_code == 202
    job_id = response.json()['job_id']
    for _ in range(500):
        job = actions.job_runner.get(job_id)
        if job['ended_at']:
            break
        time.sleep(.01)
    assert job['status'] == 'done' and job['exit_code'] == 0 and job['result'] == {'status': 'ok'}


@pytest.mark.parametrize('headers,content,expected', [
    ({'Origin': 'https://evil.example'}, b'', 403),
    ({'Origin': 'https://evil.example', 'Content-Type': 'text/plain'}, b'{}', 403),
    ({'Origin': 'https://evil.example', 'Content-Type': 'application/x-www-form-urlencoded'}, b'x=1', 403),
    ({'Host': 'attacker.example:8001', 'X-RTB-Campaign-Action': '1', 'Content-Type': 'application/json'}, b'{}', 403),
    ({'Host': 'localhost', 'Content-Type': 'application/json'}, b'{}', 403),
    ({'Host': 'localhost', 'X-RTB-Campaign-Action': '1', 'Content-Type': 'text/plain'}, b'{}', 415),
    ({'Host': 'localhost', 'X-RTB-Campaign-Action': '1', 'Content-Type': 'application/json'}, b'', 422),
    ({'Host': 'localhost', 'Origin': 'http://localhost:5173', 'X-RTB-Campaign-Action': '1', 'Content-Type': 'application/json'}, b'{}', 200),
])
def test_browser_mutation_boundary(tmp_path, monkeypatch, headers, content, expected):
    from fastapi.middleware.cors import CORSMiddleware
    from backend.lab_app import LAB_CORS_ORIGINS
    from backend_nautilus.api import campaign_actions as actions
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    db = tmp_path / 'sentinel.db'
    db.write_bytes(b'unchanged')
    calls = []
    class Store:
        def freeze(self, *args): calls.append(args)
        def status(self, campaign_id): return {'ok': True}
    monkeypatch.setattr(actions, '_existing_funnel', lambda campaign_id: Store())
    monkeypatch.setattr(actions, 'funnel_status', lambda campaign_id: {'ok': True})
    app = FastAPI()
    app.add_middleware(CORSMiddleware, allow_origins=LAB_CORS_ORIGINS, allow_methods=['*'], allow_headers=['*'])
    app.include_router(actions.router)
    async def run():
        transport = httpx.ASGITransport(app=app, client=('127.0.0.1', 1234))
        async with httpx.AsyncClient(transport=transport, base_url='http://localhost') as client:
            return await client.post('/api/campaigns/c/funnel/freeze', headers=headers, content=content)
    response = asyncio.run(run())
    assert response.status_code == expected
    assert bool(calls) == (expected == 200)
    assert db.read_bytes() == b'unchanged'


def test_token_mode_enforces_browser_contract(monkeypatch):
    from backend_nautilus.api import campaign_actions as actions
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', 'secret')
    app = FastAPI()
    app.include_router(actions.router)
    url = '/api/campaigns/c/funnel/freeze'
    for headers in (
        {'X-RTB-Live-Token': 'secret', 'Origin': 'https://evil.example'},
        {'X-RTB-Live-Token': 'secret', 'X-RTB-Campaign-Action': '0'},
    ):
        assert request(app, url, method='POST', headers=headers, payload={}).status_code == 403


def test_mutation_workflow(tmp_path, monkeypatch):
    import json
    from backend_nautilus.api import campaign_routes
    from backend_nautilus.campaign.intake import prepare, persist
    from backend_nautilus.tests.test_campaign_parameters_cli import BRIEF
    db = tmp_path / 'campaign.db'
    yaml = b'name: example\nparameters: {}\n'
    digest = hashlib.sha256(yaml).hexdigest()
    config = persist(str(db), 'example', yaml, digest, prepare('example', yaml, digest, json.dumps(BRIEF).encode()))['config_id']
    variant_yaml = yaml + b'# variant\n'
    variant_digest = hashlib.sha256(variant_yaml).hexdigest()
    variant_config = persist(str(db), 'example', variant_yaml, variant_digest, prepare('example', variant_yaml, variant_digest, json.dumps(BRIEF).encode()))['config_id']
    monkeypatch.setattr(campaign_routes, '_DB_PATH', str(db))
    monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
    app = FastAPI()
    app.include_router(campaign_routes.router)
    base = '/api/campaigns'
    steps = [('/actions/create', {'config_id': config, 'campaign_id': 'c', 'candidate_id': 'd'}),
             ('/c/variants', {'config_id': variant_config, 'candidate_id': 'e'}),
             ('/c/candidates/d/approve-parameters', {'config_id': config, 'params': {'campaign_oos_policy': {'version': 1, 'min_trades': 10, 'min_total_pnl_haircut_exclusive': 0}}, 'expected_yaml_sha256': digest}),
             ('/c/candidates/d/preflight', {'stage': 'replay'}),
             ('/c/funnel/open', {'k': 2}),
             ('/c/funnel/discard', {'candidate_id': 'd', 'reason': 'test'}),
             ('/c/funnel/discard', {'candidate_id': 'e', 'reason': 'test'}),
             ('/c/funnel/freeze', {})]
    for path, payload in steps:
        before = db.read_bytes()
        denied = request(app, base + path, host='10.0.0.5', method='POST', payload=payload)
        assert denied.status_code == 403 and db.read_bytes() == before
        monkeypatch.setenv('RTB_LIVE_API_TOKEN', 'secret')
        denied = request(app, base + path, method='POST', payload=payload)
        assert denied.status_code == 401 and db.read_bytes() == before
        monkeypatch.setenv('RTB_LIVE_API_TOKEN', '')
        response = request(app, base + path, method='POST', payload=payload)
        assert response.status_code == 200, (path, response.text)
        if path.endswith('preflight'):
            assert set(response.json()) == {'ok', 'items'}
        conflicts = []
        if path == '/actions/create':
            conflicts.append((path, payload))
        if path == '/c/variants':
            conflicts.extend([(path, payload), ('/c/funnel/freeze', {})])
        if path.endswith('approve-parameters'):
            conflicts.append((path, {**payload, 'expected_yaml_sha256': '0' * 64}))
        if path.endswith('/discard'):
            conflicts.append((path, payload))
        for conflict_path, conflict_payload in conflicts:
            before = db.read_bytes()
            refused = request(app, base + conflict_path, method='POST', payload=conflict_payload)
            assert refused.status_code == 409, (conflict_path, refused.text)
            assert refused.json()['detail']
            assert db.read_bytes() == before
    assert request(app, base + '/release-run', method='POST', payload={}).status_code in (404, 405)

    for path, payload in [('/missing/variants', {'config_id': config, 'candidate_id': 'x'}),
                          ('/c/candidates/missing/preflight', {}),
                          ('/actions/create', {'config_id': 'missing', 'campaign_id': 'x', 'candidate_id': 'x'})]:
        before = db.read_bytes()
        response = request(app, base + path, method='POST', payload=payload)
        assert response.status_code == 404, response.text
        assert db.read_bytes() == before
    for path, payload in [('/c/funnel/open', {'k': 0}),
                          ('/c/funnel/open', {'k': 1, 'extra': True}),
                          ('/c/candidates/d/preflight', {'stage': 'invalid'})]:
        before = db.read_bytes()
        response = request(app, base + path, method='POST', payload=payload)
        assert response.status_code == 422, response.text
        assert db.read_bytes() == before

