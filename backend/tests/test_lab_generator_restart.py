"""Recovery of persisted Generator workers after a Lab restart."""
import asyncio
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
        stopped = client.post('/api/generator/stop', json={'run_id': run_id})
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
        assert conn.execute('PRAGMA user_version').fetchone()[0] == 18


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
        assert 'exit cannot be verified' in stopped.json()['detail']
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
