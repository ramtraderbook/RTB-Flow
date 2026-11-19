"""Recovery of persisted Generator workers after a Lab restart."""
import asyncio
import sqlite3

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
