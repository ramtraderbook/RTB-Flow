"""Launch readiness is read-only, content-based, and never calls an LLM."""
import json
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.api import generator_routes as routes
from backend.generator.models import LLMRunConfig

GATES = dict(min_trades_floor=2, min_trades_per_day=0.4,
             max_trades_per_day=8, min_active_bucket_pct=0.6)
BODY = dict(strategy_brief='Order-flow scalping', run_config=dict(
    date_from='2026-03-01', date_to='2026-03-10', max_iterations=10),
    designer=dict(provider='opencode_zen', model='gpt-6.1-sol', max_tokens=1000, max_budget_usd=5))


def call_preflight(*, configured=True, cache_error=None, model='gpt-6.1-sol'):
    app = FastAPI()
    app.include_router(routes.router)
    storage = MagicMock()
    engine = MagicMock()
    routes.set_generator_components(engine, storage, ws_manager=None)
    with patch.object(routes, '_ensure_nautilus_cache_coverage_or_400', side_effect=cache_error) as coverage, \
            patch('backend.llm.factory.list_available_providers', return_value=[
                dict(provider='opencode_zen', configured=configured)]), \
            TestClient(app) as client:
        payload = {**BODY, 'designer': {**BODY['designer'], 'model': model}}
        response = client.post('/api/generator/llm/preflight', json=payload)
        coverage.assert_called_once_with('2026-03-01', '2026-03-10', imbalance_warmup_days=0)
    assert not storage.mock_calls
    assert not engine.mock_calls
    return response


def test_preflight_ready_is_content_checked_and_cost_is_not_a_total_quote():
    response = call_preflight()
    assert response.status_code == 200
    body = response.json()
    assert body['ready'] is True
    assert body['cache']['coverage_method'] == 'content_check'
    assert body['provider']['configured'] is True
    assert body['cost']['total_estimate_available'] is False
    assert body['cost']['max_budget_usd'] == 5
    assert body['cost']['output_only_upper_usd'] > 0


def test_preflight_lists_missing_dates_without_starting_anything():
    response = call_preflight(cache_error=HTTPException(400, detail={
        'error': 'NAUTILUS_CACHE_COVERAGE_INCOMPLETE', 'missing_dates': ['2026-03-04']}))
    assert response.status_code == 200
    body = response.json()
    assert body['ready'] is False
    assert body['cache']['missing_dates'] == ['2026-03-04']


def test_missing_key_or_unknown_model_refuses_readiness():
    assert call_preflight(configured=False).json()['ready'] is False
    assert call_preflight(model='not-a-model').json()['ready'] is False


def test_gate_parameters_survive_request_and_stored_llm_roundtrip():
    body = routes.LLMRunBody(**{**BODY, 'run_config': {**BODY['run_config'], 'screening_gates': GATES}})
    config = routes._build_llm_run_config(body, 'test')
    assert config.screening_gates == GATES
    restored = LLMRunConfig.from_db_row({'config_json': json.dumps(config.to_db_dict())})
    assert restored.screening_gates == GATES
    assert routes.RunBody(screening_gates=GATES).screening_gates.model_dump() == GATES
    assert LLMRunConfig.from_db_row({'config_json': '{}'}).screening_gates == {}


@pytest.mark.parametrize('field,value', [('min_trades_floor', 1.5), ('min_trades_per_day', -1),
    ('max_trades_per_day', float('inf')), ('min_active_bucket_pct', 1.01)])
def test_invalid_gate_parameters_are_rejected(field, value):
    with pytest.raises(ValueError):
        routes.RunBody(screening_gates={field: value})
    with pytest.raises(ValueError):
        routes.LLMRunConfigBody(screening_gates={field: value})
