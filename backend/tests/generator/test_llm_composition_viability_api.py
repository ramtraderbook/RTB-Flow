import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import generator_routes as routes


@pytest.mark.parametrize('lane', ['classic', 'milestone'])
@pytest.mark.parametrize('composition,expected', [({'required_indicator_patterns': ['missing_*']}, 'missing_*'), ({'forbidden_indicator_patterns': ['*']}, '*')])
def test_impossible_composition_rejected_before_persistence(monkeypatch, tmp_path, lane, composition, expected):
    storage = MagicMock()
    storage.get_recoverable_classic_runs = AsyncMock(return_value=[])
    storage.get_running_batch_run = AsyncMock(return_value=None)
    storage.save_llm_run = AsyncMock()
    storage.admit_screening_milestone = AsyncMock()
    for key, value in {'_storage': storage, '_engine': MagicMock(data_dir=str(tmp_path)),
                       '_milestone_coordinator': MagicMock(), '_current_run_id': None,
                       '_current_process': None, '_current_task': None}.items():
        monkeypatch.setattr(routes, key, value)
    monkeypatch.setattr(routes, '_fidelity_gate_ready', lambda: True)
    monkeypatch.setattr(routes, '_get_nautilus_venv_python', lambda: 'python')
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *a, **k: None)
    monkeypatch.setattr(routes, '_ensure_holdout_oi_or_400', lambda *a: None)
    monkeypatch.setattr(routes, '_holdout_oi_error', lambda *a: None)
    def populate(run, *args, **kwargs):
        run.catalog_snapshot['allowed_catalog'] = {'technical': [{'name': 'macd_4h'}]}
        return {}
    monkeypatch.setattr(routes, '_populate_runtime_catalog', populate)
    monkeypatch.setattr(routes, '_preflight_prompt_tokens', lambda *a: 100)
    app = FastAPI()
    app.include_router(routes.router)
    body = {'strategy_brief': 'scalping', 'run_config': {'date_from': '2026-03-01',
        'date_to': '2026-03-31', 'composition': composition}}
    with patch('backend.llm.factory.list_available_providers', return_value=[]), \
         patch.object(routes.subprocess, 'Popen') as spawn, TestClient(app) as client:
        preflight = client.post(f'/api/generator/llm/preflight?lane={lane}', json=body)
        assert preflight.status_code == 200
        assert not preflight.json()['ready']
        assert any(expected in e for e in preflight.json()['launch']['config_errors'])
        path = 'runs' if lane == 'classic' else 'milestones'
        response = client.post(f'/api/generator/llm/{path}', json=body)
        assert response.status_code == 400
        assert expected in response.json()['detail']
        storage.save_llm_run.assert_not_awaited()
        storage.admit_screening_milestone.assert_not_awaited()
        spawn.assert_not_called()


@pytest.mark.parametrize('lane', ['classic', 'milestone'])
def test_preflight_warmup_catalog_matches_lane(monkeypatch, tmp_path, lane):
    monkeypatch.setattr(routes, '_engine', MagicMock(data_dir=str(tmp_path)))
    def populate(run, *args, **kwargs):
        run.catalog_snapshot['allowed_catalog'] = {'technical': [
            {'name': 'ema_1D_20', 'module': 'technical', 'type': 'numeric', 'description': ''}]}
        return {}
    monkeypatch.setattr(routes, '_populate_runtime_catalog', populate)
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *a, **k: None)
    monkeypatch.setattr(routes, '_holdout_oi_error', lambda *a: None)
    monkeypatch.setattr(routes, '_preflight_prompt_tokens', lambda *a: 100)
    monkeypatch.setattr(routes, '_preflight_launch_checks', lambda *a: {'milestone_configured': True, 'engine_available': True, 'run_in_progress': None, 'config_errors': []})
    app = FastAPI()
    app.include_router(routes.router)
    body = {'strategy_brief': 'scalping', 'run_config': {'date_from': '2026-03-01', 'date_to': '2026-03-31',
        'composition': {'required_indicator_patterns': ['ema_1D_20']}}}
    with patch('backend.llm.factory.list_available_providers', return_value=[]), TestClient(app) as client:
        response = client.post(f'/api/generator/llm/preflight?lane={lane}', json=body)
    assert response.status_code == 200
    errors = response.json()['launch']['config_errors']
    assert bool(errors) == (lane == 'milestone'), errors
    if errors:
        assert 'ema_1D_20' in errors[0]


@pytest.mark.asyncio
@pytest.mark.parametrize('lane', ['classic', 'milestone'])
@pytest.mark.parametrize('composition', ['impossible', 'contradiction', 'all_forbidden', 'viable', 'absent'])
async def test_real_sqlite_admission(monkeypatch, tmp_path, lane, composition):
    from backend.generator.storage import GeneratorStorage
    from backend.storage.database import Database

    db = Database(str(tmp_path / 'generator.db'))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    process = MagicMock(pid=1234)
    process.poll.return_value = None
    spawn = MagicMock(return_value=process)
    provider = MagicMock(side_effect=AssertionError('provider must not be called'))
    catalog = {'technical': [{'name': 'macd_4h', 'module': 'technical', 'type': 'numeric', 'description': ''}]}
    def populate(run, *args, **kwargs):
        run.catalog_snapshot['allowed_catalog'] = catalog
        return {}
    async def watcher(*args):
        await asyncio.Event().wait()
    for name, value in {'_storage': storage, '_engine': MagicMock(data_dir=str(tmp_path)),
                        '_ws_manager': None, '_current_run_id': None, '_current_process': None,
                        '_current_task': None, '_llm_start_lock': asyncio.Lock(),
                        '_milestone_coordinator': MagicMock(), '_fidelity_gate_ready': lambda: True,
                        '_get_nautilus_venv_python': lambda: 'python',
                        '_ensure_holdout_oi_or_400': lambda *a: None,
                        '_ensure_nautilus_cache_coverage_or_400': lambda *a, **k: None,
                        '_populate_runtime_catalog': populate,
                        '_resolve_llm_logs_root': lambda: str(tmp_path),
                        'wait_for_generator_worker': watcher}.items():
        monkeypatch.setattr(routes, name, value)
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
    monkeypatch.setattr('backend.llm.factory.get_provider', provider)
    app = FastAPI()
    app.include_router(routes.router)
    body = {'strategy_brief': 'scalping', 'run_config': {'date_from': '2026-03-01', 'date_to': '2026-03-31'}}
    if composition != 'absent':
        body['run_config']['composition'] = {'required_indicator_patterns': ['missing_*' if composition == 'impossible' else 'macd_4h']}
        if composition == 'contradiction':
            body['run_config']['composition']['forbidden_indicator_patterns'] = ['macd_*']
        elif composition == 'all_forbidden':
            body['run_config']['composition'] = {'forbidden_indicator_patterns': [' * ']}
    async def counts():
        result = []
        for table in ('generator_runs', 'generator_milestones'):
            async with db._conn.execute(f'SELECT COUNT(*) FROM {table}') as cursor:
                result.append((await cursor.fetchone())[0])
        return result
    try:
        before = await counts()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.post('/api/generator/llm/' + ('runs' if lane == 'classic' else 'milestones'), json=body)
        if composition in ('impossible', 'contradiction', 'all_forbidden'):
            assert response.status_code == 400, response.text
            expected = ('La regla required_indicator_patterns: missing_* no coincide con claves del catálogo efectivo'
                        if composition == 'impossible' else
                        'El catálogo efectivo queda sin claves por forbidden_indicator_patterns: *' if composition == 'all_forbidden' else
                        'La regla required_indicator_patterns: macd_4h queda sin claves por forbidden_indicator_patterns: macd_*')
            assert response.json()['detail'] == expected
            assert await counts() == before == [0, 0]
            spawn.assert_not_called()
        else:
            assert response.status_code == 200, response.text
            assert response.json()['status'] == 'started'
            assert await counts() == [1, int(lane == 'milestone')]
            spawn.assert_called_once()
        provider.assert_not_called()
    finally:
        if routes._current_task is not None:
            routes._current_task.cancel()
            await asyncio.gather(routes._current_task, return_exceptions=True)
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('contradiction', [False, True, 'same', 'all_forbidden'])
async def test_reserved_milestone_retry_checks_persisted_composition(monkeypatch, tmp_path, contradiction):
    from backend.generator.storage import GeneratorStorage
    from backend.generator.strategy_intent import StrategyIntent
    from backend.storage.database import Database
    from backend.tests.generator.strategy_intent_test_helpers import request_payload

    db = Database(str(tmp_path / 'generator.db'))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    payload = request_payload(mode='staged', ambiguities=[])
    body = routes.LLMRunBody.model_validate({'strategy_request': payload})
    run = routes._build_llm_run_config(body, 'reserved')
    run.status = 'staged'
    run.composition = ({'required_indicator_patterns': ['price'], 'forbidden_indicator_patterns': ['price*']}
                       if contradiction else {'required_indicator_patterns': ['missing_*']})
    if contradiction == 'same':
        run.composition['forbidden_indicator_patterns'] = ['price']
    elif contradiction == 'all_forbidden':
        run.composition = {'forbidden_indicator_patterns': [' * ']}
    run.catalog_snapshot['allowed_catalog'] = {'general': [{'name': 'price', 'module': 'general', 'type': 'numeric', 'description': ''}]}
    await storage.admit_screening_milestone(run, StrategyIntent.seal(body.strategy_request), {'designer': {}, 'use_nautilus': True})
    spawn = MagicMock()
    provider = MagicMock(side_effect=AssertionError('provider must not be called'))
    def populate(run_config, *args, **kwargs):
        run_config.catalog_snapshot['allowed_catalog'] = {'general': [{'name': 'price', 'module': 'general', 'type': 'numeric', 'description': ''}]}
        return {}
    for name, value in {'_storage': storage, '_engine': MagicMock(data_dir=str(tmp_path)),
                        '_ws_manager': None, '_current_run_id': None, '_current_process': None,
                        '_current_task': None, '_llm_start_lock': asyncio.Lock(),
                        '_milestone_coordinator': MagicMock(), '_get_nautilus_venv_python': lambda: 'python',
                        '_ensure_nautilus_cache_coverage_or_400': lambda *a, **k: None,
                        '_populate_runtime_catalog': populate, '_resolve_llm_logs_root': lambda: str(tmp_path)}.items():
        monkeypatch.setattr(routes, name, value)
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
    monkeypatch.setattr('backend.llm.factory.get_provider', provider)
    app = FastAPI()
    app.include_router(routes.router)
    try:
        async def snapshot():
            rows = []
            for table in ('generator_runs', 'generator_milestones'):
                async with db._conn.execute(f'SELECT * FROM {table}') as cursor:
                    rows.append(await cursor.fetchall())
            return rows
        before = await snapshot()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.post('/api/generator/llm/runs', json={'strategy_request': payload})
        assert response.status_code == 400, response.text
        assert await snapshot() == before
        expected = ('El patrón price figura como requerido y prohibido' if contradiction == 'same' else
                    'El catálogo efectivo queda sin claves por forbidden_indicator_patterns: *' if contradiction == 'all_forbidden' else
                    'La regla required_indicator_patterns: price queda sin claves por forbidden_indicator_patterns: price*'
                    if contradiction else 'La regla required_indicator_patterns: missing_* no coincide con claves del catálogo efectivo')
        assert response.json()['detail'] == expected
        assert (await storage.get_llm_run_config('reserved')).status == 'staged'
        async with db._conn.execute('SELECT COUNT(*) FROM generator_runs') as cursor:
            assert (await cursor.fetchone())[0] == 1
        async with db._conn.execute('SELECT COUNT(*) FROM generator_milestones') as cursor:
            assert (await cursor.fetchone())[0] == 1
        spawn.assert_not_called()
        provider.assert_not_called()
        if contradiction == 'same':
            monkeypatch.setattr(routes, '_current_run_id', 'reserved')
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                resumed = await client.post('/api/generator/llm/runs/reserved/resume')
            assert resumed.status_code == 400
            assert resumed.json()['detail'] == expected
            assert await snapshot() == before
            routes._engine.request_resume.assert_not_called()
    finally:
        if routes._current_task is not None:
            routes._current_task.cancel()
            await asyncio.gather(routes._current_task, return_exceptions=True)
        await db.close()
