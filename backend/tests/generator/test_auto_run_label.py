from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI

from backend.api import generator_routes as routes
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['auto', 'manual'])
async def test_run_labels_survive_storage_and_progress(tmp_path, monkeypatch, mode):
    db = Database(str(tmp_path / 'runs.db'))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    engine = MagicMock()
    strategy = {'name': 'test', 'version': '2.0', 'direction': 'LONG'}
    engine.combinator.generate_auto.return_value = [strategy]
    engine.combinator.generate_manual.return_value = [strategy]
    proc = MagicMock(pid=1234)
    proc.poll.return_value = None
    monkeypatch.setattr(routes, '_storage', storage)
    monkeypatch.setattr(routes, '_engine', engine)
    monkeypatch.setattr(routes, '_current_run_id', None)
    monkeypatch.setattr(routes, '_current_process', None)
    monkeypatch.setattr(routes, '_current_task', None)
    monkeypatch.setattr(routes, '_ws_manager', None)
    monkeypatch.setattr(routes, '_get_nautilus_venv_python', lambda: 'python')
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *a, **k: None)
    monkeypatch.setattr(routes, '_validate_manual_yaml_or_raise', lambda *a: None)
    monkeypatch.setattr(routes, '_partition_screenable_strategies', lambda s, **k: (s, 0, [], 0))
    monkeypatch.setattr(routes, '_launch_nautilus_worker', lambda *a: (proc, 'stub'))
    monkeypatch.setattr(routes, '_record_batch_launch', AsyncMock())
    def no_task(coro, **kwargs):
        coro.close()
        return MagicMock()
    monkeypatch.setattr(routes.asyncio, 'create_task', no_task)
    app = FastAPI()
    app.include_router(routes.router)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.post('/api/generator/run', json={'mode': mode, 'manual_yaml': 'name: test\n'})
            assert response.status_code == 200, response.text
            run_id = response.json()['run_id']
            detail = await storage.get_run_detail(run_id)
            assert (detail['mode'], detail['run_type']) == (mode, mode)
            assert detail['config']['mode'] == 'auto'
            assert detail['config']['launch_mode'] == mode
            listed = await client.get('/api/generator/runs')
            assert listed.status_code == 200
            row = next(r for r in listed.json() if r['run_id'] == run_id)
            assert (row['mode'], row['run_type'], row['launch_mode']) == (mode, mode, mode)
            status = await client.get('/api/generator/status')
            assert status.status_code == 200
            assert status.json()['progress']['run_type'] == 'auto'
            manager = MagicMock()
            await routes._complete_batch_watch(storage, manager, run_id, 'auto')
            assert manager.send_generator_progress.call_args.args[0]['run_type'] == 'auto'
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_history_exposes_legacy_config_without_relabeling(tmp_path, monkeypatch):
    db = Database(str(tmp_path / 'history.db'))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    monkeypatch.setattr(routes, '_storage', storage)
    try:
        await storage.save_manual_run_config('gen_old', '{"mode":"auto"}')
        await storage.save_manual_run_config('gen_bad', 'not json')
        app = FastAPI()
        app.include_router(routes.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.get('/api/generator/runs')
        assert response.status_code == 200
        rows = {r['run_id']: r for r in response.json()}
        assert (rows['gen_old']['mode'], rows['gen_old']['run_type'], rows['gen_old']['launch_mode']) == ('manual', 'manual', 'auto')
        assert rows['gen_bad']['launch_mode'] is None
    finally:
        await db.close()
