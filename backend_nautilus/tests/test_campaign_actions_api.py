import asyncio
import hashlib
import sqlite3

import httpx
import pytest
from fastapi import Depends, FastAPI


def request(app, path, host='127.0.0.1', headers=None, method='GET', payload=None):
    async def run():
        transport = httpx.ASGITransport(app=app, client=(host, 1234))
        async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
            return await client.request(method, path, headers=headers, json=payload)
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


def test_web_job_lifecycle(tmp_path, monkeypatch):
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
    assert job['status'] == 'error' and job['exit_code'] == 3 and job['result'] == {'status': 'ok'}
    assert request(app, '/api/campaigns/jobs?campaign_id=c').json()[0]['job_id'] == job_id
    assert 'RTB_LIVE_API_TOKEN' not in observed['kwargs']['env']
    import sys
    args = observed['args']
    assert args[:4] == [sys.executable, '-B', 'scripts/run_campaign.py', 'run']
    assert args[4:12] == ['--db', str(actions.Path(actions._db_path()).resolve()), '--config-id', 'cfg', '--campaign-id', 'c', '--candidate-id', 'd']
    assert args[12:24] == ['--results-root', str(tmp_path.resolve()), '--smoke-from', '2026-01-01', '--smoke-to', '2026-01-02', '--actor', 'web-operator', '--ts-ms', args[21], '--max-steps', '1']
    assert args[24:] == ['--run-timeout-s', '10.0', '--cleanup-timeout-s', '2.0', '--staging-root', str(tmp_path / 'staging'), '--examples', str(tmp_path / 'examples')]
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
             ('/c/candidates/d/approve-parameters', {'config_id': config, 'params': {}, 'expected_yaml_sha256': digest}),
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

