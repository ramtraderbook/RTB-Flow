"""Generator hosting in the opt-in Lab application."""

import asyncio
import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient


def test_lab_generator_lifespan_and_progress(monkeypatch, tmp_path):
    monkeypatch.setenv("RTB_LAB_GENERATOR", "1")
    db_path = tmp_path / "main.db"
    monkeypatch.setenv("RTB_DB_PATH", str(db_path))
    from backend.storage.database import Database
    async def initialize():
        db = Database(str(db_path))
        await db.connect()
        await db.close()
    asyncio.run(initialize())
    import backend.api.generator_routes as routes
    calls = []
    async def recovery(owner):
        calls.append(owner)
        return []
    monkeypatch.setattr(routes, "run_milestone_recovery_pass", recovery)
    import backend.lab_app as lab
    app = lab.create_lab_app()
    with TestClient(app) as client:
        assert client.get("/api/generator/status").status_code == 200
        assert db_path.is_file()
        assert routes._storage._db._path == str(db_path.resolve())
        assert calls == ["startup-recovery"]
        assert os.environ["RTB_DB_PATH"] == str(db_path.resolve())
        client.portal.call(asyncio.sleep, 1.1)
        assert "background-recovery" in calls
        with client.websocket_connect("/ws/lab/generator") as ws:
            client.portal.call(app.state.generator_broadcaster.send_generator_progress, {"run_id": "r1"})
            assert ws.receive_json() == {"type": "generator_progress", "data": {"run_id": "r1"}}
    assert app.state.generator_db._conn is None
    assert routes._engine is None


@pytest.mark.asyncio
async def test_recovery_survives_transient_listing_failure(monkeypatch, tmp_path, caplog):
    from backend.api import generator_routes as routes
    from backend.lab_app import create_lab_app
    from backend.storage.database import Database

    monkeypatch.setenv('RTB_LAB_GENERATOR', '1')
    monkeypatch.setenv('RTB_DB_PATH', str(tmp_path / 'shared.db'))
    db = Database(str(tmp_path / 'shared.db'))
    await db.connect()
    await db.close()
    calls = []
    recovered = asyncio.Event()
    async def recovery(owner):
        calls.append(owner)
        if calls == ['startup-recovery', 'background-recovery']:
            raise RuntimeError('temporary database failure')
        if owner == 'background-recovery':
            recovered.set()
    monkeypatch.setattr(routes, 'run_milestone_recovery_pass', recovery)
    async with create_lab_app().router.lifespan_context(create_lab_app()):
        await asyncio.wait_for(recovered.wait(), timeout=5)
    assert calls == ['startup-recovery', 'background-recovery', 'background-recovery']
    assert 'temporary database failure' in caplog.text


@pytest.mark.asyncio
async def test_data_split_skips_generator_initialization(monkeypatch):
    import backend.main as data
    monkeypatch.setenv("RTB_LAB_EXTERNAL", "1")
    def forbidden(*args, **kwargs):
        raise AssertionError("Generator must not be initialized")
    monkeypatch.setattr(data, "GeneratorEngine", forbidden)
    monkeypatch.setattr(data, "GeneratorStorage", forbidden)
    monkeypatch.setattr(data, "run_milestone_recovery_pass", forbidden)
    assert await data._initialize_data_generator() is False


def test_all_in_one_keeps_cwd_db_default(monkeypatch, tmp_path):
    from backend.main import resolve_data_db_path

    monkeypatch.delenv("RTB_LAB_EXTERNAL", raising=False)
    monkeypatch.delenv("RTB_DB_PATH", raising=False)
    monkeypatch.chdir(tmp_path)
    assert Path(resolve_data_db_path()).resolve() == tmp_path / "rtbflow.db"


def test_data_and_lab_resolve_same_absolute_db(monkeypatch, tmp_path):
    import backend.main as data
    from backend.api.lab_generator import resolve_lab_db_path

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RTB_LAB_EXTERNAL", "1")
    expected = tmp_path / "shared.db"
    monkeypatch.setenv("RTB_DB_PATH", str(expected))
    assert data.resolve_data_db_path() == resolve_lab_db_path() == str(expected.resolve())


@pytest.mark.asyncio
async def test_shutdown_cancels_worker_watcher_without_terminating_worker(monkeypatch, tmp_path):
    from backend.api import generator_routes as routes
    from backend.lab_app import create_lab_app

    monkeypatch.setenv("RTB_LAB_GENERATOR", "1")
    monkeypatch.setenv("RTB_DB_PATH", str(tmp_path / "shared.db"))
    from backend.storage.database import Database
    db = Database(str(tmp_path / "shared.db"))
    await db.connect()
    await db.close()
    proc = MagicMock()
    proc.poll.return_value = None
    app = create_lab_app()
    async with app.router.lifespan_context(app):
        watcher = asyncio.create_task(routes.wait_for_generator_worker(proc))
        routes._current_task = watcher
        routes._current_process = proc
        routes._current_run_id = "test"
        await asyncio.sleep(0)
    assert watcher.cancelled()
    assert app.state.generator_db._conn is None
    proc.terminate.assert_not_called()
    proc.kill.assert_not_called()
    proc.wait.assert_not_called()
    routes._current_task = routes._current_process = routes._current_run_id = None


def test_lab_without_flag_omits_generator(monkeypatch):
    monkeypatch.delenv("RTB_LAB_GENERATOR", raising=False)
    from backend.lab_app import create_lab_app
    with TestClient(create_lab_app()) as client:
        assert client.get("/api/generator/status").status_code == 404
