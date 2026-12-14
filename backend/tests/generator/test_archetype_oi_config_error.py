import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI

from backend.api import generator_routes as routes


@pytest.mark.asyncio
@pytest.mark.parametrize('lane', ['classic', 'milestone'])
@pytest.mark.parametrize('composition', [False, True])
async def test_excluded_oi_only_archetype_is_configuration_error(tmp_path, monkeypatch, lane, composition):
    storage = MagicMock()
    storage.get_recoverable_classic_runs = AsyncMock(return_value=[])
    storage.get_running_batch_run = AsyncMock(return_value=None)
    storage.save_llm_run = AsyncMock()
    storage.admit_screening_milestone = AsyncMock()
    for key, value in {'_storage': storage, '_engine': MagicMock(data_dir=str(tmp_path)),
                       '_ws_manager': None, '_current_run_id': None, '_current_process': None,
                       '_current_task': None, '_llm_start_lock': asyncio.Lock(),
                       '_milestone_coordinator': MagicMock()}.items():
        monkeypatch.setattr(routes, key, value)
    monkeypatch.setattr(routes, '_fidelity_gate_ready', lambda: True)
    monkeypatch.setattr(routes, '_get_nautilus_venv_python', lambda: 'python')
    monkeypatch.setattr(routes, '_ensure_nautilus_cache_coverage_or_400', lambda *a, **k: None)
    monkeypatch.setattr(routes, '_ensure_holdout_oi_or_400', lambda *a, **k: None)
    monkeypatch.setattr(routes, '_holdout_oi_error', lambda *a, **k: None)
    monkeypatch.setattr(routes, '_feed_exclusions', lambda *a: {})
    monkeypatch.setattr(routes, '_preflight_prompt_tokens', lambda *a: 100)
    monkeypatch.setattr(routes, '_preflight_launch_checks', lambda *a: {'milestone_configured': True, 'engine_available': True, 'run_in_progress': None, 'config_errors': []})
    monkeypatch.setattr('backend.llm.factory.list_available_providers', lambda: [{'provider': 'opencode_zen', 'configured': True}])
    def catalog(run, *args, **kwargs):
        run.catalog_snapshot = {'excluded_families': {'oi': {'reason': 'excluida'}}, 'allowed_catalog': {'general': []}}
        return run.catalog_snapshot['excluded_families']
    monkeypatch.setattr(routes, '_populate_runtime_catalog', catalog)
    spawn = MagicMock()
    monkeypatch.setattr(routes.subprocess, 'Popen', spawn)
    run = {'date_from': '2026-03-01', 'date_to': '2026-03-31',
           'indicator_filters': {'exclude_families': ['oi']},
           'enabled_archetypes': ['positioning_squeeze_continuation']}
    if composition:
        run['composition'] = {}
    body = {'strategy_brief': 'scalping', 'run_config': run}
    app = FastAPI()
    app.include_router(routes.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        preflight = await client.post(f'/api/generator/llm/preflight?lane={lane}', json=body)
        admission = await client.post('/api/generator/llm/milestones' if lane == 'milestone' else '/api/generator/llm/runs', json=body)
    assert preflight.status_code == 200, preflight.text
    assert preflight.json()['ready'] is False
    assert any('arquetipo seleccionado requiere OI' in error for error in preflight.json()['launch']['config_errors'])
    assert admission.status_code == 400, admission.text
    assert 'arquetipo seleccionado requiere OI' in admission.json()['detail']
    storage.save_llm_run.assert_not_awaited()
    storage.admit_screening_milestone.assert_not_awaited()
    spawn.assert_not_called()
