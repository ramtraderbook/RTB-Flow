"""Recovery of persisted Generator workers after a Lab restart."""
import asyncio
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from backend.storage.database import Database


@pytest.mark.parametrize('run_id', ['gen_123', 'gen_manual_123'])
def test_legacy_running_worker_blocks_until_explicit_stop(monkeypatch, tmp_path, run_id):
    path = tmp_path / 'shared.db'

    async def initialize():
        db = Database(str(path))
        await db.connect()
        from backend.generator.storage import GeneratorStorage
        await GeneratorStorage(db).initialize()
        await db.close()

    asyncio.run(initialize())
    with sqlite3.connect(path) as conn:
        conn.execute("""INSERT INTO generator_runs
            (run_id, status, mode, run_type, config_json, created_at)
            VALUES (?, 'in_progress', 'manual', 'manual', '{}', '2026-01-01')""", (run_id,))
    monkeypatch.setenv('RTB_LAB_GENERATOR', '1')
    monkeypatch.setenv('RTB_DB_PATH', str(path))
    from backend.lab_app import create_lab_app
    with TestClient(create_lab_app()) as client:
        status = client.get('/api/generator/status')
        assert status.status_code == 200
        assert status.json()['status'] == 'running'
        assert status.json()['progress']['run_id'] == run_id
        response = client.post('/api/generator/run', json={})
        assert response.status_code == 409
        assert response.json()['detail'] == f'Ya hay un run en curso: {run_id}. Usa POST /stop primero.'
        stopped = client.post('/api/generator/stop', json={'run_id': run_id, 'force': True})
        assert stopped.status_code == 200
        assert stopped.json()['worker_exit_verified'] is False
        assert client.get('/api/generator/status').json()['status'] == 'idle'


def test_batch_worker_migration_preserves_legacy_rows(tmp_path):
    path = tmp_path / 'legacy.db'
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE generator_runs (id INTEGER PRIMARY KEY, run_id TEXT UNIQUE NOT NULL, status TEXT NOT NULL, run_type TEXT, created_at TEXT)")
        conn.execute("INSERT INTO generator_runs (run_id, status, run_type) VALUES ('legacy', 'in_progress', 'manual')")
        conn.execute('PRAGMA user_version = 17')

    async def check():
        from backend.generator.storage import GeneratorStorage
        db = Database(str(path))
        await db.connect()
        storage = GeneratorStorage(db)
        await storage.initialize()
        assert await storage.get_batch_worker_liveness('legacy') == {
            'worker_pid': None, 'worker_created': None, 'worker_heartbeat_at': None,
        }
        assert await storage.get_batch_worker_liveness('missing') is None
        await storage.initialize()
        await db.close()

    asyncio.run(check())
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT status FROM generator_runs WHERE run_id='legacy'").fetchone() == ('in_progress',)
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 19


def _recovered_app(monkeypatch, tmp_path, *, heartbeat, probe, run_type='manual'):
    path = tmp_path / 'shared.db'
    async def initialize():
        from backend.generator.storage import GeneratorStorage
        db = Database(str(path))
        await db.connect()
        await GeneratorStorage(db).initialize()
        await db.close()
    asyncio.run(initialize())
    with sqlite3.connect(path) as conn:
        conn.execute("""INSERT INTO generator_runs
            (run_id, status, mode, run_type, config_json, created_at, worker_pid, worker_created, worker_heartbeat_at)
            VALUES ('gen_manual_recovered', 'in_progress', 'manual', ?, '{}', '2026-01-01', 12345, 42, ?)""", (run_type, heartbeat))
    monkeypatch.setenv('RTB_LAB_GENERATOR', '1')
    monkeypatch.setenv('RTB_DB_PATH', str(path))
    from backend.api import generator_routes
    monkeypatch.setattr(generator_routes, '_probe_batch_identity', lambda pid, created: probe, raising=False)
    monkeypatch.setattr(generator_routes, '_BATCH_POLL_SECONDS', 0.01, raising=False)
    monkeypatch.setattr(generator_routes, '_terminate_recovered_batch', lambda *args: False, raising=False)
    from backend.lab_app import create_lab_app
    return path, create_lab_app()


def test_alive_recovered_worker_broadcasts_completion_once(monkeypatch, tmp_path):
    from backend.api.ws_server import ConnectionManager
    messages = []
    monkeypatch.setattr(ConnectionManager, 'send_generator_progress', lambda self, message: messages.append(message))
    path, app = _recovered_app(monkeypatch, tmp_path, heartbeat='2020-01-01T00:00:00+00:00', probe='alive')
    with TestClient(app) as client:
        assert client.get('/api/generator/status').json()['status'] == 'running'
        assert client.post('/api/generator/run', json={}).status_code == 409
        with sqlite3.connect(path) as conn:
            conn.execute("UPDATE generator_runs SET status='completed', total_tested=3 WHERE run_id='gen_manual_recovered'")
        deadline = time.monotonic() + 3
        while not messages and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(messages) == 1
        assert messages[0]['status'] == 'completed'
        assert messages[0]['tested'] == 3
        time.sleep(0.1)
        assert len(messages) == 1


def test_dead_stale_worker_is_interrupted_and_does_not_block(monkeypatch, tmp_path):
    path, app = _recovered_app(monkeypatch, tmp_path, heartbeat='2020-01-01T00:00:00+00:00', probe='dead')
    with TestClient(app) as client:
        assert client.get('/api/generator/status').json()['status'] == 'idle'
        assert client.post('/api/generator/run', json={}).status_code != 409
        with sqlite3.connect(path) as conn:
            assert conn.execute('SELECT status FROM generator_runs').fetchone()[0] == 'interrupted'


def test_fresh_heartbeat_unknown_pid_blocks_and_stop_does_not_kill(monkeypatch, tmp_path):
    heartbeat = datetime.now(timezone.utc).isoformat()
    _, app = _recovered_app(monkeypatch, tmp_path, heartbeat=heartbeat, probe='unknown')
    with TestClient(app) as client:
        assert client.get('/api/generator/status').json()['status'] == 'running'
        assert client.post('/api/generator/run', json={}).status_code == 409
        stopped = client.post('/api/generator/stop', json={'run_id': 'gen_manual_recovered'})
        assert stopped.status_code == 409
        assert stopped.json()['detail'] == 'liveness known but identity unverifiable; wait for exit or lease expiry'
        assert client.get('/api/generator/status').json()['status'] == 'running'
        assert client.post('/api/generator/run', json={}).status_code == 409


@pytest.mark.parametrize('status', ['pending', 'in_progress'])
def test_recovered_identity_blocks_stop_and_delete(monkeypatch, tmp_path, status):
    path, app = _recovered_app(monkeypatch, tmp_path, heartbeat='2020-01-01T00:00:00+00:00', probe='alive')
    with sqlite3.connect(path) as conn:
        conn.execute('UPDATE generator_runs SET status=?', (status,))
    with TestClient(app) as client:
        assert client.get('/api/generator/status').json()['status'] == 'running'
        assert client.post('/api/generator/run', json={}).status_code == 409
        stopped = client.post('/api/generator/stop', json={'run_id': 'gen_manual_recovered'})
        assert stopped.status_code == 409
        assert 'exit cannot be verified' in stopped.json()['detail']
        assert client.delete('/api/generator/runs/gen_manual_recovered').status_code == 409
        # The alternate LLM delete route removes from the same table: it must refuse too.
        assert client.delete('/api/generator/llm/runs/gen_manual_recovered').status_code == 409
        with sqlite3.connect(path) as conn:
            assert conn.execute('SELECT status FROM generator_runs').fetchone() == (status,)
        assert client.post('/api/generator/run', json={}).status_code == 409


def test_verified_recovered_stop_terminates_and_marks_stopped(monkeypatch, tmp_path):
    from backend.api import generator_routes as routes
    path, app = _recovered_app(monkeypatch, tmp_path, heartbeat=None, probe='alive')
    seen = []
    monkeypatch.setattr(routes, '_terminate_recovered_batch', lambda pid, created: seen.append((pid, created)) or True, raising=False)
    with TestClient(app) as client:
        response = client.post('/api/generator/stop', json={'run_id': 'gen_manual_recovered'})
        assert response.status_code == 200
        assert response.json() == {'status': 'stopped', 'worker_exit_verified': True}
        assert seen == [(12345, 42)]
        with sqlite3.connect(path) as conn:
            assert conn.execute('SELECT status FROM generator_runs').fetchone()[0] == 'stopped'


@pytest.mark.parametrize('kind', ['heartbeat', 'lease'])
def test_unidentified_active_stop_and_deletes_remain_blocked(monkeypatch, tmp_path, kind):
    path, app = _recovered_app(monkeypatch, tmp_path, heartbeat=None, probe='unknown')
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE generator_runs SET status='pending', worker_pid=NULL, worker_created=NULL, worker_heartbeat_at=?, launch_nonce=?, launch_started_at=?", (now if kind == 'heartbeat' else None, 'n' if kind == 'lease' else None, now if kind == 'lease' else None))
    with TestClient(app) as client:
        response = client.post('/api/generator/stop', json={'run_id': 'gen_manual_recovered', 'force': True})
        assert response.status_code == 409
        assert 'identity unverifiable' in response.json()['detail']
        assert client.post('/api/generator/run', json={}).status_code == 409
        assert client.delete('/api/generator/runs/gen_manual_recovered').status_code == 409
        assert client.delete('/api/generator/llm/runs/gen_manual_recovered').status_code == 409
        with sqlite3.connect(path) as conn:
            assert conn.execute('SELECT status FROM generator_runs').fetchone()[0] == 'pending'


def test_legacy_stop_requires_force(monkeypatch, tmp_path):
    path, app = _recovered_app(monkeypatch, tmp_path, heartbeat=None, probe='unknown')
    with sqlite3.connect(path) as conn:
        conn.execute('UPDATE generator_runs SET worker_pid=NULL, worker_created=NULL')
    with TestClient(app) as client:
        assert client.post('/api/generator/stop', json={'run_id': 'gen_manual_recovered'}).status_code == 409
        assert client.post('/api/generator/run', json={}).status_code == 409
        response = client.post('/api/generator/stop', json={'run_id': 'gen_manual_recovered', 'force': True})
        assert response.status_code == 200
        assert response.json()['worker_exit_verified'] is False


def test_poller_interrupts_dead_worker_without_http(monkeypatch, tmp_path):
    from backend.api import generator_routes
    from backend.api.ws_server import ConnectionManager
    messages = []
    monkeypatch.setattr(ConnectionManager, 'send_generator_progress', lambda self, message: messages.append(message))
    path, app = _recovered_app(monkeypatch, tmp_path, heartbeat='2020-01-01T00:00:00+00:00', probe='alive')
    with TestClient(app):
        monkeypatch.setattr(generator_routes, '_probe_batch_identity', lambda pid, created: 'dead')
        deadline = time.monotonic() + 3
        while not messages and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(messages) == 1
        assert messages[0]['status'] == 'interrupted'
        with sqlite3.connect(path) as conn:
            assert conn.execute('SELECT status FROM generator_runs').fetchone()[0] == 'interrupted'
        time.sleep(0.1)
        assert len(messages) == 1


def test_shutdown_cancels_recovered_poller(monkeypatch, tmp_path):
    _, app = _recovered_app(monkeypatch, tmp_path, heartbeat='2020-01-01T00:00:00+00:00', probe='alive')
    from backend.api import generator_routes
    with TestClient(app):
        task = generator_routes._recovered_batch_tasks['gen_manual_recovered']
        assert not task.done()
    assert task.cancelled()
    assert not generator_routes._recovered_batch_tasks


@pytest.mark.parametrize('endpoint,body', [
    ('/api/generator/run', {'mode': 'auto'}),
    ('/api/generator/run', {'mode': 'manual', 'manual_yaml': 'name: test'}),
    ('/api/generator/run-manual', {'yaml_content': 'name: test'}),
])
def test_spawned_batch_is_recovered_before_worker_identity(monkeypatch, tmp_path, endpoint, body):
    from backend.api import generator_routes as routes
    from backend_nautilus.generator.nautilus_batch_worker import _process_creation_time
    from backend.lab_app import create_lab_app

    async def initialize():
        from backend.generator.storage import GeneratorStorage
        db = Database(str(tmp_path / 'shared.db'))
        await db.connect()
        await GeneratorStorage(db).initialize()
        await db.close()
    asyncio.run(initialize())
    monkeypatch.setenv('RTB_LAB_GENERATOR', '1')
    monkeypatch.setenv('RTB_DB_PATH', str(tmp_path / 'shared.db'))
    monkeypatch.setattr(routes, '_get_nautilus_venv_python', lambda: 'fake-python')
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *a, **kw: None)
    monkeypatch.setattr(routes, '_validate_manual_yaml_or_raise', lambda *a: {})
    monkeypatch.setattr(routes, '_partition_screenable_strategies', lambda strategies, catalog: (strategies, 0, [], 0))
    class PausedWorker:
        pid = os.getpid()
        def poll(self):
            return None
    monkeypatch.setattr(routes, '_launch_nautilus_worker', lambda *a: (PausedWorker(), 'fake.log'))
    with TestClient(create_lab_app()) as client:
        monkeypatch.setattr(routes._engine.combinator, 'generate_auto', lambda *a: [{'name': 'test'}])
        monkeypatch.setattr(routes._engine.combinator, 'generate_manual', lambda *a: [{'name': 'test'}])
        response = client.post(endpoint, json=body)
        assert response.status_code == 200, response.text
        run_id = response.json()['run_id']
        with sqlite3.connect(tmp_path / 'shared.db') as conn:
            assert conn.execute('SELECT status, worker_pid, worker_created FROM generator_runs WHERE run_id=?', (run_id,)).fetchone() == ('pending', os.getpid(), _process_creation_time(os.getpid()))
    with TestClient(create_lab_app()) as client:
        assert client.get('/api/generator/status').json()['progress']['run_id'] == run_id
        assert client.get('/api/generator/status').json()['status'] == 'running'
        response = client.post('/api/generator/run', json={})
        assert response.status_code == 409
        assert response.json()['detail'] == f'Ya hay un run en curso: {run_id}. Usa POST /stop primero.'


def test_worker_identity_disagreement_is_logged_and_worker_wins(monkeypatch, tmp_path, caplog):
    from backend_nautilus.generator import nautilus_batch_worker as worker
    path = tmp_path / 'batch.db'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE generator_runs (run_id TEXT, worker_pid INTEGER, worker_created INTEGER, worker_heartbeat_at TEXT)')
        conn.execute("INSERT INTO generator_runs VALUES ('run', 123, 456, NULL)")
    monkeypatch.setattr(worker, '_process_creation_time', lambda pid: 789)
    worker._BatchHeartbeat(str(path), 'run').start_identity()
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT worker_pid, worker_created FROM generator_runs').fetchone() == (os.getpid(), 789)
    assert 'Batch identity disagreement' in caplog.text


@pytest.mark.parametrize('endpoint,body', [('/api/generator/run', {'mode': 'auto'}), ('/api/generator/run-manual', {'yaml_content': 'name: test'})])
def test_identity_persistence_failure_keeps_local_worker_blocked(monkeypatch, tmp_path, caplog, endpoint, body):
    from backend.api import generator_routes as routes
    from backend.generator.storage import GeneratorStorage
    from backend.lab_app import create_lab_app
    async def initialize():
        db = Database(str(tmp_path / 'shared.db'))
        await db.connect()
        await GeneratorStorage(db).initialize()
        await db.close()
    asyncio.run(initialize())
    monkeypatch.setenv('RTB_LAB_GENERATOR', '1')
    monkeypatch.setenv('RTB_DB_PATH', str(tmp_path / 'shared.db'))
    monkeypatch.setattr(routes, '_get_nautilus_venv_python', lambda: 'fake')
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *a, **kw: None)
    monkeypatch.setattr(routes, '_validate_manual_yaml_or_raise', lambda *a: {})
    monkeypatch.setattr(routes, '_partition_screenable_strategies', lambda strategies, catalog: (strategies, 0, [], 0))
    class PausedWorker:
        pid = os.getpid()
        def poll(self):
            return None
    proc = PausedWorker()
    monkeypatch.setattr(routes, '_launch_nautilus_worker', lambda *a: (proc, 'fake.log'))
    async def fail(*args):
        raise RuntimeError('identity persistence failed')
    monkeypatch.setattr(GeneratorStorage, 'record_batch_launch_identity', fail)
    with TestClient(create_lab_app(), raise_server_exceptions=False) as client:
        monkeypatch.setattr(routes._engine.combinator, 'generate_auto', lambda *a: [{'name': 'test'}])
        response = client.post(endpoint, json=body)
        assert response.status_code == 200
        assert response.json()['status'] == 'started'
        assert routes._current_process is proc
        assert routes._current_run_id is not None
        assert client.post('/api/generator/run', json={}).status_code == 409
        assert 'identity persistence failed' in caplog.text


@pytest.mark.parametrize('age,expected', [(0, 'running'), (121, 'idle')])
def test_pending_launch_lease_recovery(monkeypatch, tmp_path, age, expected):
    path = tmp_path / 'shared.db'
    async def initialize():
        from backend.generator.storage import GeneratorStorage
        db = Database(str(path))
        await db.connect()
        await GeneratorStorage(db).initialize()
        await db.close()
    asyncio.run(initialize())
    started = (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat()
    with sqlite3.connect(path) as conn:
        conn.execute("""INSERT INTO generator_runs
            (run_id, status, mode, run_type, config_json, created_at, launch_nonce, launch_started_at)
            VALUES ('leased', 'pending', 'manual', 'manual', '{}', '2026-01-01', 'nonce', ?)""", (started,))
    monkeypatch.setenv('RTB_LAB_GENERATOR', '1')
    monkeypatch.setenv('RTB_DB_PATH', str(path))
    from backend.lab_app import create_lab_app
    with TestClient(create_lab_app()) as client:
        assert client.get('/api/generator/status').json()['status'] == expected
        response = client.post('/api/generator/run', json={})
        assert (response.status_code == 409) == (age == 0)
        with sqlite3.connect(path) as conn:
            assert conn.execute("SELECT status FROM generator_runs WHERE run_id='leased'").fetchone()[0] == ('pending' if age == 0 else 'interrupted')


def test_expired_launch_fences_delayed_worker(monkeypatch, tmp_path):
    from backend.api import generator_routes as routes
    from backend.generator.storage import GeneratorStorage
    from backend.lab_app import create_lab_app
    from backend_nautilus.generator import nautilus_batch_worker as worker
    path = tmp_path / 'shared.db'

    async def initialize():
        db = Database(str(path))
        await db.connect()
        await GeneratorStorage(db).initialize()
        await db.close()
    asyncio.run(initialize())
    monkeypatch.setenv('RTB_LAB_GENERATOR', '1')
    monkeypatch.setenv('RTB_DB_PATH', str(path))
    monkeypatch.setattr(routes, '_get_nautilus_venv_python', lambda: 'fake')
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *a, **kw: None)
    monkeypatch.setattr(routes, '_partition_screenable_strategies', lambda strategies, catalog: (strategies, 0, [], 0))
    class PausedWorker:
        pid = os.getpid()
        def poll(self):
            return None
    monkeypatch.setattr(routes, '_launch_nautilus_worker', lambda *a: (PausedWorker(), 'fake.log'))
    async def fail(*args):
        raise RuntimeError('identity failure')
    monkeypatch.setattr(GeneratorStorage, 'record_batch_launch_identity', fail)
    with TestClient(create_lab_app()) as client:
        monkeypatch.setattr(routes._engine.combinator, 'generate_auto', lambda *a: [{'name': 'test'}])
        response = client.post('/api/generator/run', json={})
        assert response.status_code == 200
        run_id = response.json()['run_id']
    with sqlite3.connect(path) as conn:
        before = conn.execute('SELECT status, launch_nonce, worker_pid FROM generator_runs WHERE run_id=?', (run_id,)).fetchone()
    with TestClient(create_lab_app()) as client:
        assert client.post('/api/generator/run', json={}).status_code == 409
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT status, launch_nonce, worker_pid FROM generator_runs WHERE run_id=?', (run_id,)).fetchone() == before
        conn.execute('UPDATE generator_runs SET launch_started_at=? WHERE run_id=?', ((datetime.now(timezone.utc) - timedelta(seconds=121)).isoformat(), run_id))
    with TestClient(create_lab_app()) as client:
        monkeypatch.setattr(routes._engine.combinator, 'generate_auto', lambda *a: [{'name': 'test'}])
        assert client.post('/api/generator/run', json={}).status_code == 200
        with pytest.raises(SystemExit):
            worker._run(run_id, str(path), '', launch_nonce=before[1])
        with sqlite3.connect(path) as conn:
            assert conn.execute('SELECT status FROM generator_runs WHERE run_id=?', (run_id,)).fetchone() == ('interrupted',)
            assert conn.execute("SELECT COUNT(*) FROM generator_runs WHERE status IN ('pending','in_progress','running')").fetchone() == (1,)


def test_force_refuses_incomplete_worker_identity(monkeypatch, tmp_path):
    from backend.api import generator_routes as routes
    path, app = _recovered_app(monkeypatch, tmp_path, heartbeat='2020-01-01T00:00:00+00:00', probe='unknown')
    with sqlite3.connect(path) as conn:
        conn.execute('UPDATE generator_runs SET worker_pid=?, worker_created=NULL', (os.getpid(),))
        before = conn.execute('SELECT status, worker_pid, worker_created, worker_heartbeat_at, launch_nonce FROM generator_runs').fetchone()
    signals = []
    monkeypatch.setattr(routes, '_terminate_recovered_batch', lambda *args: signals.append(args))
    with TestClient(app) as client:
        assert client.post('/api/generator/stop', json={'run_id': 'gen_manual_recovered'}).status_code == 409
        assert client.post('/api/generator/stop', json={'run_id': 'gen_manual_recovered', 'force': True}).status_code == 409
        assert client.post('/api/generator/run', json={}).status_code == 409
        assert client.delete('/api/generator/runs/gen_manual_recovered').status_code == 409
        assert client.delete('/api/generator/llm/runs/gen_manual_recovered').status_code == 409
        assert not signals
        with sqlite3.connect(path) as conn:
            assert conn.execute('SELECT status, worker_pid, worker_created, worker_heartbeat_at, launch_nonce FROM generator_runs').fetchone() == before


@pytest.mark.parametrize('age,pid,expected', [(61, None, 200), (0, None, 409), (61, 12345, 409)])
def test_force_stale_unidentified_heartbeat(monkeypatch, tmp_path, age, pid, expected):
    heartbeat = (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat()
    path, app = _recovered_app(monkeypatch, tmp_path, heartbeat=heartbeat, probe='unknown')
    with sqlite3.connect(path) as conn:
        conn.execute('UPDATE generator_runs SET worker_pid=?, worker_created=NULL', (pid,))
        before = conn.execute('SELECT * FROM generator_runs').fetchone()
    with TestClient(app) as client:
        response = client.post('/api/generator/stop', json={'run_id': 'gen_manual_recovered', 'force': True})
        assert response.status_code == expected
        if expected == 200:
            assert response.json()['worker_exit_verified'] is False
        with sqlite3.connect(path) as conn:
            after = conn.execute('SELECT * FROM generator_runs').fetchone()
            if expected == 409:
                assert after == before
            else:
                assert conn.execute('SELECT status FROM generator_runs').fetchone() == ('stopped',)


def test_pending_batch_does_not_report_running(monkeypatch, tmp_path):
    path = tmp_path / 'shared.db'

    async def initialize():
        from backend.generator.storage import GeneratorStorage
        db = Database(str(path))
        await db.connect()
        await GeneratorStorage(db).initialize()
        await db.close()

    asyncio.run(initialize())
    with sqlite3.connect(path) as conn:
        conn.execute("""INSERT INTO generator_runs
            (run_id, status, mode, run_type, config_json, created_at)
            VALUES ('gen_pending', 'pending', 'manual', 'manual', '{}', '2026-01-01')""")
    monkeypatch.setenv('RTB_LAB_GENERATOR', '1')
    monkeypatch.setenv('RTB_DB_PATH', str(path))
    from backend.lab_app import create_lab_app
    with TestClient(create_lab_app()) as client:
        assert client.get('/api/generator/status').json()['status'] == 'idle'
