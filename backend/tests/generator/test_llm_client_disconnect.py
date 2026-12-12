"""Exercise real ASGI disconnect messages during admission."""
import asyncio
import json
import threading
import aiosqlite
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI

from backend.api import generator_routes as routes
from backend.tests.generator.strategy_intent_test_helpers import request_payload
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


@pytest.mark.asyncio
@pytest.mark.parametrize('lane', ['classic', 'milestone', 'staged'])
async def test_disconnect_during_coverage_never_launches(monkeypatch, tmp_path, lane):
    entered, release = threading.Event(), threading.Event()
    def coverage(*args, **kwargs):
        entered.set()
        release.wait(5)

    storage = MagicMock()
    storage.get_recoverable_classic_runs = AsyncMock(return_value=[])
    storage.get_running_batch_run = AsyncMock(return_value=None)
    storage.find_idempotent_request = AsyncMock(return_value=('reserved', 'request') if lane == 'staged' else None)
    storage.get_llm_run_config = AsyncMock(return_value=MagicMock(status='staged', catalog_snapshot={}, holdout_window=None))
    storage.admit_request_aware_llm_run = AsyncMock(return_value=('reserved', 'request', False))
    storage.admit_screening_milestone = AsyncMock(side_effect=lambda run, intent, runtime: (run.run_id, intent.request_id, True))
    storage.save_llm_run = AsyncMock()
    storage.merge_run_config_json = AsyncMock()
    storage.prepare_request_run_retry = AsyncMock(return_value=True)
    storage.record_worker_launch = AsyncMock()
    storage._db._path = str(tmp_path / 'unused.db')
    spawn = MagicMock(return_value=MagicMock(pid=1234))
    for name, value in {'_storage': storage, '_engine': MagicMock(data_dir=str(tmp_path)), '_ws_manager': None,
                        '_current_run_id': None, '_current_process': None, '_current_task': None,
                        '_llm_start_lock': asyncio.Lock(), '_milestone_coordinator': MagicMock(),
                        '_fidelity_gate_ready': lambda: True, '_get_nautilus_venv_python': lambda: 'python',
                        '_ensure_holdout_oi_or_400': lambda *a: None,
                        '_ensure_nautilus_cache_coverage_or_400': coverage,
                        '_populate_runtime_catalog': lambda *a, **k: {},
                        '_resolve_llm_logs_root': lambda: str(tmp_path)}.items():
        monkeypatch.setattr(routes, name, value)
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
    app = FastAPI()
    app.include_router(routes.router)
    payload = {'strategy_brief': 'Order-flow scalping', 'run_config': {'date_from': '2026-03-01', 'date_to': '2026-03-31'}}
    if lane == 'staged':
        payload = {'strategy_request': request_payload(mode='staged', ambiguities=[])}
    messages = asyncio.Queue()
    await messages.put({'type': 'http.request', 'body': json.dumps(payload).encode(), 'more_body': False})
    sent = []
    async def send(message):
        sent.append(message)
    scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.3'}, 'http_version': '1.1',
             'method': 'POST', 'scheme': 'http', 'path': '/api/generator/llm/milestones' if lane == 'milestone' else '/api/generator/llm/runs',
             'raw_path': b'/', 'query_string': b'', 'headers': [(b'content-type', b'application/json')],
             'server': ('test', 80), 'client': ('test', 123), 'root_path': ''}
    task = asyncio.create_task(app(scope, messages.get, send))
    try:
        for _ in range(100):
            if entered.is_set():
                break
            await asyncio.sleep(.01)
        assert entered.is_set()
        await messages.put({'type': 'http.disconnect'})
    finally:
        release.set()
    await asyncio.wait_for(task, 5)
    assert [message['status'] for message in sent if message['type'] == 'http.response.start'] == [499]
    assert json.loads(next(message['body'] for message in sent if message['type'] == 'http.response.body')) == {
        'detail': 'Client disconnected before admission'
    }
    storage.save_llm_run.assert_not_awaited()
    storage.merge_run_config_json.assert_not_awaited()
    storage.prepare_request_run_retry.assert_not_awaited()
    storage.record_worker_launch.assert_not_awaited()
    storage.admit_screening_milestone.assert_not_awaited()
    spawn.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('lane', ['request', 'classic', 'staged'])
async def test_disconnect_while_sqlite_writer_lock_is_held(monkeypatch, tmp_path, lane):
    db = Database(str(tmp_path / 'generator.db'))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    blocker = await aiosqlite.connect(db._path)
    spawn = MagicMock(return_value=MagicMock(pid=77))
    for name, value in {'_storage': storage, '_engine': MagicMock(data_dir=str(tmp_path)),
                        '_ws_manager': None, '_current_run_id': None, '_current_process': None,
                        '_current_task': None, '_llm_start_lock': asyncio.Lock(),
                        '_get_nautilus_venv_python': lambda: 'python',
                        '_ensure_nautilus_cache_coverage_or_400': lambda *a, **k: None,
                        '_populate_runtime_catalog': lambda *a, **k: {},
                        '_resolve_llm_logs_root': lambda: str(tmp_path)}.items():
        monkeypatch.setattr(routes, name, value)
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
    app = FastAPI()
    app.include_router(routes.router)
    payload = ({'strategy_brief': 'Order-flow scalping', 'run_config': {'date_from': '2026-03-01', 'date_to': '2026-03-31'}}
               if lane == 'classic' else {'strategy_request': request_payload(**({'mode': 'staged', 'ambiguities': []} if lane == 'staged' else {}))})
    messages = asyncio.Queue()
    sent = []
    async def send(message):
        sent.append(message)
    scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.3'},
             'http_version': '1.1', 'method': 'POST', 'scheme': 'http',
             'path': '/api/generator/llm/runs', 'raw_path': b'/', 'query_string': b'',
             'headers': [(b'content-type', b'application/json')], 'server': ('test', 80),
             'client': ('test', 123), 'root_path': ''}
    async def start():
        await messages.put({'type': 'http.request', 'body': json.dumps(payload).encode(), 'more_body': False})
        return asyncio.create_task(app(scope, messages.get, send))
    if lane == 'staged':
        initial = await start()
        await asyncio.wait_for(initial, 5)
        assert next(m['status'] for m in sent if m['type'] == 'http.response.start') == 200
        sent.clear()
    before = await storage.list_runs()
    assert len(before) == (1 if lane == 'staged' else 0)
    entered = asyncio.Event()
    execute = aiosqlite.Connection.execute
    def observed_execute(connection, sql, *args, **kwargs):
        if connection is not blocker and sql == 'BEGIN IMMEDIATE':
            entered.set()
        return execute(connection, sql, *args, **kwargs)
    monkeypatch.setattr(aiosqlite.Connection, 'execute', observed_execute)
    await blocker.execute('BEGIN IMMEDIATE')
    task = await start()
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert not task.done()
        async with aiosqlite.connect(db._path) as reader:
            async with reader.execute('SELECT COUNT(*) FROM generator_runs') as cursor:
                assert (await cursor.fetchone())[0] == len(before)
        await messages.put({'type': 'http.disconnect'})
        await blocker.rollback()
        await asyncio.wait_for(task, 5)
        assert [m['status'] for m in sent if m['type'] == 'http.response.start'] == [499]
        assert json.loads(next(m['body'] for m in sent if m['type'] == 'http.response.body')) == {'detail': 'Client disconnected before admission'}
        assert await storage.list_runs() == before
        spawn.assert_not_called()
    finally:
        if routes._current_task is not None:
            routes._current_task.cancel()
            await asyncio.gather(routes._current_task, return_exceptions=True)
        await blocker.close()
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('disconnect_at', ['coverage', 'accepted'])
async def test_disconnect_preserves_sqlite_admission_boundary(monkeypatch, tmp_path, disconnect_at):
    db = Database(str(tmp_path / 'generator.db'))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    entered, release = threading.Event(), threading.Event()
    accepted, continue_launch = asyncio.Event(), asyncio.Event()
    admission = storage.admit_request_aware_llm_run

    def coverage(*args, **kwargs):
        if disconnect_at == 'coverage':
            entered.set()
            release.wait(5)

    async def admit(*args, **kwargs):
        result = await admission(*args, **kwargs)
        if disconnect_at == 'accepted' and result[2]:
            accepted.set()
            await continue_launch.wait()
        return result

    async def wait_for_worker(proc):
        await asyncio.Event().wait()

    monkeypatch.setattr(storage, 'admit_request_aware_llm_run', admit)
    process = MagicMock(pid=1234)
    process.poll.return_value = None
    spawn = MagicMock(return_value=process)
    for name, value in {'_storage': storage, '_engine': MagicMock(data_dir=str(tmp_path)),
                        '_ws_manager': None, '_current_run_id': None, '_current_process': None,
                        '_current_task': None, '_llm_start_lock': asyncio.Lock(),
                        '_get_nautilus_venv_python': lambda: 'python',
                        '_ensure_nautilus_cache_coverage_or_400': coverage,
                        '_populate_runtime_catalog': lambda *a, **k: {},
                        '_resolve_llm_logs_root': lambda: str(tmp_path),
                        'wait_for_generator_worker': wait_for_worker}.items():
        monkeypatch.setattr(routes, name, value)
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
    app = FastAPI()
    app.include_router(routes.router)
    payload = {'strategy_request': request_payload()}

    async def request(disconnect=False):
        messages = asyncio.Queue()
        await messages.put({'type': 'http.request', 'body': json.dumps(payload).encode(), 'more_body': False})
        sent = []
        async def send(message):
            sent.append(message)
        scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.3'},
                 'http_version': '1.1', 'method': 'POST', 'scheme': 'http',
                 'path': '/api/generator/llm/runs', 'raw_path': b'/', 'query_string': b'',
                 'headers': [(b'content-type', b'application/json')], 'server': ('test', 80),
                 'client': ('test', 123), 'root_path': ''}
        task = asyncio.create_task(app(scope, messages.get, send))
        if disconnect:
            if disconnect_at == 'coverage':
                for _ in range(100):
                    if entered.is_set():
                        break
                    await asyncio.sleep(.01)
                assert entered.is_set()
            else:
                await asyncio.wait_for(accepted.wait(), 5)
            await messages.put({'type': 'http.disconnect'})
            release.set()
            continue_launch.set()
        await asyncio.wait_for(task, 5)
        status = next(m['status'] for m in sent if m['type'] == 'http.response.start')
        body = json.loads(next(m['body'] for m in sent if m['type'] == 'http.response.body'))
        return status, body

    try:
        before = await storage.list_runs()
        status, body = await request(disconnect=True)
        if disconnect_at == 'coverage':
            assert (status, body) == (499, {'detail': 'Client disconnected before admission'})
            assert await storage.list_runs() == before
            spawn.assert_not_called()
        else:
            assert status == 200
            assert body['status'] == 'started'
            assert body['subprocess_pid'] == 1234
            runs = await storage.list_runs()
            assert len(runs) == len(before) + 1
            run_id = body['run_id']
            detail = await storage.get_run_detail(run_id)
            assert detail['status'] == 'in_progress'
            spawn.assert_called_once()
            retry_status, retry = await request()
            assert retry_status == 200
            assert retry['run_id'] == run_id
            assert retry['idempotent_replay'] is True
            assert await storage.list_runs() == runs
            assert await storage.get_run_detail(run_id) == detail
            spawn.assert_called_once()
    finally:
        release.set()
        continue_launch.set()
        if routes._current_task is not None:
            routes._current_task.cancel()
            await asyncio.gather(routes._current_task, return_exceptions=True)
        await db.close()
