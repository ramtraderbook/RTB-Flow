"""Feature flags across HTTP admission, persisted config and worker launch."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend.api import generator_routes as routes
from backend.generator.features import GeneratorFeatures
from backend.generator.storage import GeneratorStorage
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.models import LLMRunConfig
from backend.storage.database import Database
from backend.tests.generator.test_classic_run_recovery import mock_launch_dependencies


@pytest_asyncio.fixture
async def client_storage(tmp_path, monkeypatch):
    db = Database(str(tmp_path / 'generator.db'))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    monkeypatch.setattr(routes, '_storage', storage)
    monkeypatch.setattr(routes, '_llm_start_lock', asyncio.Lock())
    monkeypatch.setattr(routes, '_current_run_id', None)
    monkeypatch.setattr(routes, '_current_process', None)
    monkeypatch.setattr(routes, '_current_task', None)
    mock_launch_dependencies(monkeypatch, tmp_path)
    app = FastAPI()
    app.include_router(routes.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        yield client, storage
    await db.close()


async def reconstructed(config_json, monkeypatch):
    from backend.generator import worker
    conn = MagicMock()
    conn.execute = AsyncMock()
    conn.commit = AsyncMock()
    conn.close = AsyncMock()
    row = {'run_id': 'worker_test', 'run_type': 'llm', 'source': 'web', 'direction': 'LONG',
           'backtest_mode': 'precise', 'date_from': '2026-01-01', 'date_to': '2026-01-10',
           'max_iterations': 2, 'initial_capital': 1000, 'leverage': 2, 'config_json': config_json}
    engine = MagicMock()
    engine.is_paused = False
    engine.run_llm = AsyncMock(return_value=SimpleNamespace(stop_reason=None, best_fitness=0,
                              passed_count=0, failed_count=0, total_cost_usd=0))
    with patch.object(worker, '_open_db', AsyncMock(return_value=conn)), \
         patch.object(worker, '_fetch_run_row', AsyncMock(return_value=row)), \
         patch('backend.storage.database.Database'), \
         patch('backend.generator.storage.GeneratorStorage'), \
         patch('backend.registry_bootstrap.build_backtest_registry', return_value=(MagicMock(), None, None)), \
         patch('backend.generator.engine.GeneratorEngine', return_value=engine):
        await worker._run('worker_test', 'unused', 'unused')
    assert engine.run_llm.await_count == 1
    return engine.run_llm.await_args.args[1]


@pytest.mark.asyncio
@pytest.mark.parametrize('feature_values', [None, {'exploration_progress_v1': True, 'memory_evidence_tiers_v1': True}])
async def test_launch_persists_features_and_worker_reconstructs(client_storage, monkeypatch, feature_values):
    client, storage = client_storage
    payload = {'strategy_brief': 'Order-flow scalping', 'run_config': {'indicator_filters': {'modules': ['general']}}}
    if feature_values is not None:
        payload['generator_features'] = feature_values
    response = await client.post('/api/generator/llm/runs', json=payload)
    assert response.status_code == 200, response.text
    run_id = response.json()['run_id']
    detail = await storage.get_run_detail(run_id)
    expected = GeneratorFeatures.from_mapping(feature_values or {})
    worker_config = await reconstructed(json.dumps(detail['config']), monkeypatch)
    assert worker_config.features == expected
    assert 'generator_features' not in detail['config'].get('fitness_targets', {})


@pytest.mark.asyncio
async def test_old_persisted_designer_config_defaults_off(monkeypatch):
    cfg = await reconstructed(json.dumps({'use_nautilus': True, 'designer': {}}), monkeypatch)
    assert cfg.features == GeneratorFeatures()


@pytest.mark.asyncio
@pytest.mark.parametrize('flags', [None, [], {'unknown_flag': True}, {'exploration_progress_v1': 1}])
async def test_malformed_persisted_features_fall_back_with_warning(monkeypatch, caplog, flags):
    cfg = await reconstructed(json.dumps({'use_nautilus': True, 'designer': {'features': flags}}), monkeypatch)
    assert cfg.features == GeneratorFeatures()
    assert 'features' in caplog.text.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(('flags', 'key'), [({'not_a_flag': True}, 'not_a_flag'),
                                            ({'exploration_progress_v1': 1}, 'exploration_progress_v1'),
                                            ({'memory_evidence_tiers_v1': 'true'}, 'memory_evidence_tiers_v1')])
async def test_invalid_flags_are_422_and_do_not_write(client_storage, flags, key):
    client, storage = client_storage
    before = await storage.get_recoverable_classic_runs()
    response = await client.post('/api/generator/llm/runs', json={
        'strategy_brief': 'Order-flow scalping', 'generator_features': flags})
    assert response.status_code == 422
    assert key in response.text
    assert await storage.get_recoverable_classic_runs() == before


@pytest.mark.asyncio
async def test_screening_payload_is_identical_with_flags_on_or_off():
    iterator = object.__new__(StrategyIterator)
    iterator._run = LLMRunConfig(run_id='test', strategy_brief='test', date_from='2026-01-01',
                                date_to='2026-01-10', indicator_filters={'modules': ['general']})
    iterator._storage = MagicMock()
    iterator._storage.save_manual_run_config = AsyncMock(side_effect=RuntimeError('synthetic stop before spawn'))
    payloads = []
    for flags in ({}, {'exploration_progress_v1': True, 'memory_evidence_tiers_v1': True}):
        iterator._cfg = DesignerConfig(features=GeneratorFeatures.from_mapping(flags))
        _, _, error, _ = await iterator._eval_via_nautilus_subprocess({'name': 'x'}, 'x', 1, 'unused')
        assert 'synthetic stop' in error
        payloads.append(json.loads(iterator._storage.save_manual_run_config.await_args.kwargs['config_json']))
    assert payloads[0] == payloads[1]
    encoded = json.dumps(payloads[1])
    assert 'generator_features' not in encoded
    assert 'exploration_progress_v1' not in encoded and 'memory_evidence_tiers_v1' not in encoded
