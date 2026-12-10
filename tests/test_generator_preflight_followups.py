"""Preflight must price the execution selected at admission."""
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.api import generator_routes as routes
from backend.tests.generator.strategy_intent_test_helpers import request_payload


def check(body):
    app = FastAPI()
    app.include_router(routes.router)
    with patch.object(routes, '_ensure_nautilus_cache_coverage_or_400'), \
         patch.object(routes, '_preflight_launch_checks', return_value={'milestone_configured': True,
             'engine_available': True, 'run_in_progress': None, 'config_errors': []}), \
         patch('backend.llm.factory.list_available_providers', return_value=[{'provider': 'openai', 'configured': True}]), \
         TestClient(app) as client:
        result = client.post('/api/generator/llm/preflight', json=body)
    assert result.status_code == 200, result.text
    return result.json()


def test_structured_iterations_are_priced():
    body = {'run_config': {'max_iterations': 10}, 'designer': {'provider': 'openai', 'model': 'gpt-6.1-terra', 'max_tokens': 1000},
            'strategy_request': request_payload()}
    result = check(body)
    assert result['cost']['output_only_upper_usd'] == pytest.approx(3 * 1000 * 5 / 1e6)
    assert result['cost']['breakdown']['designer'] == pytest.approx(3 * 3 * (1049000 + 5000) / 1e6)


def test_direct_provider_uses_configured_compatible_default(monkeypatch):
    import backend.config as config
    settings = config.Settings(_env_file=None, binance_api_key='test', binance_api_secret='test', llm_default_model='gpt-6.1-terra')
    monkeypatch.setitem(config.__dict__, 'settings', settings)
    result = check({'strategy_brief': 'scalping', 'designer': {'provider': 'openai', 'max_tokens': 1000}, 'run_config': {'max_iterations': 1}})
    assert result['provider']['model'] == 'gpt-6.1-terra'
    assert result['cost']['output_only_upper_usd'] == pytest.approx(0.005)
