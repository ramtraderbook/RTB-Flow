"""Public admission uses the catalog compatible with Nautilus Cribado."""
import asyncio
import json
from unittest.mock import MagicMock
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend.tests.generator.holdout_oi_test_helpers import seed_holdout_oi
from backend.api import generator_routes as routes
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


@pytest_asyncio.fixture
async def context(tmp_path, monkeypatch):
    db = Database(str(tmp_path / 'generator.db'))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    engine = MagicMock()
    engine.data_dir = str(tmp_path)
    engine.combinator.generate_auto.return_value = []
    monkeypatch.setattr(routes, '_storage', storage)
    monkeypatch.setattr(routes, '_engine', engine)
    monkeypatch.setattr(routes, '_llm_start_lock', asyncio.Lock())
    monkeypatch.setattr(routes, '_current_run_id', None)
    monkeypatch.setattr(routes, '_current_process', None)
    monkeypatch.setattr(routes, '_current_task', None)
    monkeypatch.setattr(routes, '_get_nautilus_venv_python', lambda: 'python')
    monkeypatch.setattr(routes, '_fidelity_gate_ready', lambda: True)
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *a, **k: None)
    monkeypatch.setattr(routes, '_validate_manual_yaml_or_raise', lambda *a: None)
    monkeypatch.setattr(routes, '_resolve_llm_logs_root', lambda: str(tmp_path))
    process = MagicMock(pid=99999)
    process.poll.return_value = None
    monkeypatch.setattr(routes, '_launch_nautilus_worker', lambda *a: (process, str(tmp_path / 'log')))
    monkeypatch.setattr(routes.subprocess, 'Popen', lambda *a, **k: process)
    catalog = MagicMock(side_effect=lambda **kw: {'general': [{
        'name': 'trade_aware' if kw['backtest_mode'] == 'precise' else 'legacy',
        'module': 'general', 'type': 'float', 'description': 'fixture',
    }]})
    monkeypatch.setattr(routes, 'build_allowed_catalog_from_registry', catalog)
    def no_task(coro, *args, **kwargs):
        coro.close()
        return MagicMock()
    monkeypatch.setattr(routes.asyncio, 'create_task', no_task)
    app = FastAPI()
    app.include_router(routes.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test/api/generator') as client:
        yield client, storage, engine, catalog
    await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['fast', None])
async def test_auto_admission_uses_precise(context, mode):
    client, storage, engine, _ = context
    response = await client.post('run', json={'combinator': {} if mode is None else {'backtest_mode': mode}})
    assert response.status_code == 200, response.text
    assert engine.combinator.generate_auto.call_args.args[0].backtest_mode == 'precise'
    row = await storage.get_run_detail(response.json()['run_id'])
    assert row['backtest_mode'] == 'precise'
    assert json.loads(row['config_json'])['combinator']['backtest_mode'] == 'precise'


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['fast', None])
async def test_llm_admission_uses_precise(context, mode):
    client, storage, _, catalog = context
    response = await client.post('llm/runs', json={'strategy_brief': 'Trade order flow',
        'run_config': {'indicator_filters': {'modules': ['orderflow']},
                       **({} if mode is None else {'backtest_mode': mode})}})
    assert response.status_code == 200, response.text
    assert catalog.call_args.kwargs['backtest_mode'] == 'precise'
    run = await storage.get_llm_run_config(response.json()['run_id'])
    assert run.backtest_mode == 'precise'
    assert run.catalog_snapshot['backtest_mode'] == 'precise'


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['fast', None])
async def test_manual_admission_persists_precise(context, mode):
    client, storage, _, _ = context
    response = await client.post('run-manual', json={'yaml_content': 'name: test',
        'combinator': {} if mode is None else {'backtest_mode': mode}})
    assert response.status_code == 200, response.text
    row = await storage.get_run_detail(response.json()['run_id'])
    assert row['backtest_mode'] == 'precise'
    assert json.loads(row['config_json'])['combinator']['backtest_mode'] == 'precise'


@pytest.mark.asyncio
async def test_full_rejected_by_llm_without_persistence(context):
    client, storage, _, _ = context
    before = await storage.get_runs()
    response = await client.post('llm/runs', json={'strategy_brief': 'order flow',
        'run_config': {'backtest_mode': 'full', 'indicator_filters': {'modules': ['general']}}})
    assert response.status_code == 400
    assert "backtest_mode='full' RETIRADO" in response.json()['detail']
    assert await storage.get_runs() == before


@pytest.mark.asyncio
@pytest.mark.parametrize('endpoint,extra', [('run', {}), ('run-manual', {'yaml_content': 'name: test'})])
async def test_classic_full_matches_llm_rejection(context, endpoint, extra):
    client, storage, engine, _ = context
    before = await storage.get_runs()
    llm = await client.post('llm/runs', json={'strategy_brief': 'order flow', 'run_config': {
        'backtest_mode': 'full', 'indicator_filters': {'modules': ['general']}}})
    response = await client.post(endpoint, json={**extra, 'combinator': {'backtest_mode': 'full'}})
    assert response.status_code == llm.status_code == 400
    assert response.json() == llm.json()
    assert await storage.get_runs() == before
    engine.combinator.generate_auto.assert_not_called()


@pytest.mark.asyncio
async def test_milestone_omitted_modules_uses_defaults(context, monkeypatch, tmp_path):
    seed_holdout_oi(monkeypatch, tmp_path / 'holdout', '2026-03-10')
    client, storage, _, _ = context
    monkeypatch.setattr(routes, '_milestone_coordinator', MagicMock())
    response = await client.post('llm/milestones', json={'strategy_brief': 'Trade order flow'})
    assert response.status_code == 200, response.text
    assert (await storage.get_llm_run_config(response.json()['run_id'])).indicator_filters['modules']


@pytest.mark.asyncio
async def test_structured_fast_and_precise_have_same_identity(context):
    client, storage, _, _ = context
    request = {'original_instruction': 'order flow', 'strategy_brief': 'order flow',
        'direction': 'LONG', 'allowed_modules': ['general'], 'trigger_timeframes': ['5m'],
        'context_timeframes': ['4h'], 'date_window': {'date_from': '2026-01-01', 'date_to': '2026-01-10'},
        'economics': {'initial_capital': 1000, 'leverage': 1, 'slippage_pct': 0.01,
                      'taker_fee': 0.00055, 'maker_fee': 0.0002},
        'execution_constraints': {'backtest_mode': 'fast', 'max_iterations': 3, 'use_nautilus': True},
        'mode': 'staged', 'ambiguities': ['operator decision'], 'idempotency_key': 'normalize-1'}
    first = await client.post('llm/runs', json={'strategy_request': request})
    assert first.status_code == 200, first.text
    request['execution_constraints']['backtest_mode'] = 'precise'
    second = await client.post('llm/runs', json={'strategy_request': request})
    assert second.status_code == 200, second.text
    assert second.json()['run_id'] == first.json()['run_id']
    assert second.json()['request_id'] == first.json()['request_id']
    assert second.json()['idempotent_replay'] is True
    assert (await storage.get_llm_run_config(first.json()['run_id'])).backtest_mode == 'precise'


def _historical_request():
    return {'original_instruction': 'order flow', 'strategy_brief': 'order flow',
        'direction': 'LONG', 'allowed_modules': ['general'], 'trigger_timeframes': ['5m'],
        'context_timeframes': ['4h'], 'date_window': {'date_from': '2026-01-01', 'date_to': '2026-01-10'},
        'economics': {'initial_capital': 1000, 'leverage': 1, 'slippage_pct': 0.01,
                      'taker_fee': 0.00055, 'maker_fee': 0.0002},
        'execution_constraints': {'backtest_mode': 'fast', 'max_iterations': 3, 'use_nautilus': True},
        'mode': 'staged', 'ambiguities': ['operator decision'], 'idempotency_key': 'historical-fast'}


@pytest.mark.asyncio
async def test_q1_historical_fast_request_replays_without_rewrite(context):
    client, storage, _, _ = context
    request = _historical_request()
    body = routes.LLMRunBody.model_validate({'strategy_request': request})
    body.strategy_request = routes.StrategyRequest.model_validate_json(json.dumps(request))
    first = await routes.start_llm_run(body)
    db = Path(storage._db._path)
    paths = [db, Path(str(db) + '-wal')]
    before = [p.read_bytes() if p.exists() else None for p in paths]
    replay = await client.post('llm/runs', json={'strategy_request': request})
    assert replay.status_code == 200, replay.text
    assert replay.json()['run_id'] == first['run_id']
    assert replay.json()['request_id'] == first['request_id']
    assert replay.json()['idempotent_replay'] is True
    assert (await storage.get_llm_run_config(first['run_id'])).backtest_mode == 'fast'
    assert [p.read_bytes() if p.exists() else None for p in paths] == before
    request['strategy_brief'] = 'different order flow'
    request['original_instruction'] = 'different order flow'
    changed = await client.post('llm/runs', json={'strategy_request': request})
    assert changed.status_code == 409
    assert [p.read_bytes() if p.exists() else None for p in paths] == before


@pytest.mark.asyncio
@pytest.mark.parametrize('status', ['staged', 'error'])
async def test_historical_resume_reports_sealed_fast_mode(context, status):
    client, storage, _, catalog = context
    request = _historical_request()
    request['ambiguities'] = []
    body = routes.LLMRunBody.model_validate({'strategy_request': request})
    body.strategy_request = routes.StrategyRequest.model_validate_json(json.dumps(request))
    first = await routes.start_llm_run(body)
    if status == 'error':
        await storage.mark_run_error(first['run_id'], 'interrupted')
    catalog.reset_mock()
    response = await client.post('llm/runs', json={'strategy_request': request})
    assert response.status_code == 200, response.text
    assert response.json()['run_id'] == first['run_id']
    assert response.json()['backtest_mode'] == 'fast'
    assert (await storage.get_llm_run_config(first['run_id'])).backtest_mode == 'fast'
    assert [call.kwargs['backtest_mode'] for call in catalog.call_args_list] == ['precise', 'fast']


@pytest.mark.asyncio
async def test_historical_replay_rejects_precise_catalog_for_fast(context):
    client, storage, _, catalog = context
    request = _historical_request()
    body = routes.LLMRunBody.model_validate({'strategy_request': request})
    body.strategy_request = routes.StrategyRequest.model_validate_json(json.dumps(request))
    first = await routes.start_llm_run(body)
    before = await storage.get_run_detail(first['run_id'])
    catalog.side_effect = lambda **kw: {'general': [{
        'name': 'trade_aware', 'module': 'general', 'type': 'float', 'description': 'fixture',
    }]}
    response = await client.post('llm/runs', json={'strategy_request': request})
    assert response.status_code == 409
    assert response.json() == {'detail': 'idempotency_key is already bound to different executable configuration'}
    assert await storage.get_run_detail(first['run_id']) == before


@pytest.mark.asyncio
async def test_historical_admission_mismatch_reports_executable_configuration(context):
    client, storage, _, catalog = context
    request = _historical_request()
    body = routes.LLMRunBody.model_validate({'strategy_request': request})
    body.strategy_request = routes.StrategyRequest.model_validate_json(json.dumps(request))
    first = await routes.start_llm_run(body)
    before = await storage.get_run_detail(first['run_id'])
    catalog.side_effect = lambda **kw: {'general': [{'name': 'changed', 'module': 'general', 'type': 'float', 'description': 'fixture'}]}
    response = await client.post('llm/runs', json={'strategy_request': request})
    assert response.status_code == 409
    assert response.json() == {'detail': 'idempotency_key is already bound to different executable configuration'}
    assert await storage.get_run_detail(first['run_id']) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['fast', None])
async def test_q1_milestone_uses_precise_catalog(context, monkeypatch, mode, tmp_path):
    seed_holdout_oi(monkeypatch, tmp_path / 'holdout', '2026-03-10')
    client, storage, _, catalog = context
    monkeypatch.setattr(routes, '_milestone_coordinator', MagicMock())
    response = await client.post('llm/milestones', json={'strategy_brief': 'Trade order flow',
        'run_config': {'indicator_filters': {'modules': ['orderflow']},
                       **({} if mode is None else {'backtest_mode': mode})}})
    assert response.status_code == 200, response.text
    assert catalog.call_args.kwargs['backtest_mode'] == 'precise'
    run = await storage.get_llm_run_config(response.json()['run_id'])
    assert run.backtest_mode == 'precise'
    assert run.catalog_snapshot['backtest_mode'] == 'precise'


@pytest.mark.asyncio
async def test_q1_milestone_full_matches_llm_rejection(context, monkeypatch):
    client, _, _, _ = context
    monkeypatch.setattr(routes, '_milestone_coordinator', MagicMock())
    payload = {'strategy_brief': 'order flow', 'run_config': {
        'backtest_mode': 'full', 'indicator_filters': {'modules': ['general']}}}
    llm = await client.post('llm/runs', json=payload)
    milestone = await client.post('llm/milestones', json=payload)
    assert milestone.status_code == llm.status_code == 400
    assert milestone.json() == llm.json()


@pytest.mark.asyncio
async def test_historical_fast_remains_visible(context):
    client, storage, _, _ = context
    run = LLMRunConfig(run_id='llm_historical', backtest_mode='fast', status='completed',
                       strategy_brief='order flow', indicator_filters={'modules': ['general']},
                       date_from='2026-01-01', date_to='2026-01-03')
    await storage.save_llm_run(run)
    response = await client.get('runs/llm_historical')
    assert response.status_code == 200
    assert response.json()['backtest_mode'] == 'fast'
    assert (await storage.get_llm_run_config('llm_historical')).backtest_mode == 'fast'
