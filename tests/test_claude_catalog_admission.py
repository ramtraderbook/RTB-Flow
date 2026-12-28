"""Current Claude admission and historical run access."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.tests.generator.holdout_oi_test_helpers import seed_holdout_oi
from backend.api import generator_routes as routes


@pytest.mark.parametrize('provider', ['anthropic', 'opencode_zen'])
def test_retired_claude_is_rejected_before_launch_and_reported_by_preflight(provider, tmp_path, monkeypatch):
    seed_holdout_oi(monkeypatch, tmp_path / 'holdout', '2026-03-10')
    body = {'strategy_brief': 'scalping', 'designer': {'provider': provider, 'model': 'claude-sonnet-4-5'}}
    app = FastAPI()
    app.include_router(routes.router)
    with patch.object(routes, '_ensure_nautilus_cache_coverage_or_400'), \
         patch.object(routes, '_preflight_launch_checks', return_value={'milestone_configured': True, 'engine_available': True, 'run_in_progress': None, 'config_errors': []}), \
         patch('backend.llm.factory.list_available_providers', return_value=[{'provider': provider, 'configured': True}]), \
         TestClient(app) as client:
        preflight = client.post('/api/generator/llm/preflight', json=body)
        launch = client.post('/api/generator/llm/runs', json=body)
    assert preflight.status_code == 200
    assert preflight.json()['ready'] is False
    assert launch.status_code == 400
    message = launch.json()['detail']
    assert preflight.json()['launch']['config_errors'] == [message]
    for model in ('claude-sonnet-5-6', 'claude-opus-5-6', 'claude-sonnet-5-5', 'claude-opus-5-5', 'claude-fable-5-2', 'claude-haiku-5-5'):
        assert model in message
    assert 'claude-sonnet-4-5' in message


def test_historical_run_detail_keeps_retired_model_id():
    stored = {'run_id': 'historical', 'config_json': {'designer': {'provider': 'anthropic', 'model': 'claude-sonnet-4-5'}}, 'strategies': []}
    storage = SimpleNamespace(
        get_run_detail=AsyncMock(return_value=stored),
        get_run_config_dict=AsyncMock(return_value={}),
    )
    app = FastAPI()
    app.include_router(routes.router)
    with patch.object(routes, '_get_storage', return_value=storage), TestClient(app) as client:
        response = client.get('/api/generator/runs/historical')
    assert response.status_code == 200
    assert response.json() == {
        'run_id': 'historical',
        'config_json': {'designer': {'provider': 'anthropic', 'model': 'claude-sonnet-4-5'}},
        'strategies': [],
        'full_replay_window': {'date_from': None, 'date_to': None},
    }
    storage.get_run_detail.assert_awaited_once_with('historical')
    storage.get_run_config_dict.assert_awaited_once_with('historical')
