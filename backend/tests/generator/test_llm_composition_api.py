import json
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import generator_routes as routes
from backend.generator.models import LLMRunConfig


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(routes.router)
    with patch.object(routes, '_ensure_nautilus_cache_coverage_or_400'), \
         patch.object(routes, '_get_nautilus_venv_python', return_value='python'), \
         patch.object(routes, '_fidelity_gate_ready', return_value=True), \
         patch('backend.llm.factory.list_available_providers', return_value=[]), \
         TestClient(app) as c:
        yield c


def payload(composition):
    return {'strategy_brief': 'scalp', 'run_config': {
        'indicator_filters': {'modules': ['technical', 'orderflow']},
        'composition': composition,
    }}


@pytest.mark.parametrize('path', ['/api/generator/llm/runs', '/api/generator/llm/milestones', '/api/generator/llm/preflight?lane=classic', '/api/generator/llm/preflight?lane=milestone'])
@pytest.mark.parametrize('composition,rule', [
    ({'required_modules': ['bogus']}, 'required_modules'),
    ({'required_modules': ['general']}, 'required_modules'),
    ({'required_modules': ['technical', 'technical']}, 'required_modules'),
    ({'required_indicator_patterns': [' ']}, 'required_indicator_patterns'),
    ({'forbidden_indicator_patterns': ['x', 'x']}, 'forbidden_indicator_patterns'),
    ({'forbidden_indicator_patterns': ['x', ' x ']}, 'forbidden_indicator_patterns'),
    ({'required_indicator_patterns': ['x'], 'forbidden_indicator_patterns': ['x']}, 'forbidden_indicator_patterns'),
])
def test_invalid_composition_rejected(client, path, composition, rule):
    response = client.post(path, json=payload(composition))
    assert response.status_code == 422
    assert rule in str(response.json())
    assert 'Extra inputs are not permitted' not in str(response.json())


@pytest.mark.parametrize('body_type', [routes.LLMRunBody, routes.MilestoneRunBody])
def test_roundtrip_and_absence(body_type):
    composition = {'required_modules': ['technical'], 'required_indicator_patterns': ['macd_*']}
    body = body_type.model_validate(payload({'required_modules': [' technical '], 'required_indicator_patterns': [' macd_* ']}))
    config = routes._build_llm_run_config(body, 'test')
    saved = config.to_db_dict()
    assert saved['composition'] == {**composition, 'forbidden_indicator_patterns': []}
    assert LLMRunConfig.from_db_row({'config_json': json.dumps(saved)}).to_db_dict() == saved
    without = payload(None)
    without['run_config'].pop('composition')
    absent = routes._build_llm_run_config(body_type.model_validate(without), 'test').to_db_dict()
    null = routes._build_llm_run_config(body_type.model_validate(payload(None)), 'test').to_db_dict()
    assert json.dumps(absent) == json.dumps(null)
    assert 'composition' not in absent
