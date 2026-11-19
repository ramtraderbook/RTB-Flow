"""No-key Data snapshot and legacy AI route contracts."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.ai_analysis import routes
from backend.ai_analysis.module import AIAnalysisModule
from backend.config import settings


@pytest.fixture
def no_key(monkeypatch):
    monkeypatch.setattr(settings, 'ai_analysis_zen_api_key', '')
    monkeypatch.setattr(routes, '_ai_module', None)


def test_head_missing_key_generate_contract(no_key):
    # HEAD catches the constructor ValueError and leaves the route module unset.
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        response = client.post('/api/analysis/generate')
    assert response.status_code == 503
    assert response.json() == {'detail': 'Módulo AI no inicializado'}


def test_snapshot_and_generate_without_key(no_key):
    module = AIAnalysisModule(None, None)
    module.collector = SimpleNamespace(collect=lambda: {
        'price_last': 60000, 'data_gaps': [], 'used_indicators': [], 'omitted_indicators': [],
    })
    routes.set_ai_module(module)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        snapshot = client.get('/api/analysis/snapshot')
        assert snapshot.status_code == 200
        assert snapshot.json()['snapshot']['price_last'] == 60000
        for _ in range(3):
            response = client.post('/api/analysis/generate')
            assert response.status_code == 503
            assert response.json() == {'detail': 'Módulo AI no inicializado'}
        assert module._generation_token == 0
        assert module.get_last_generated_at() is None
        for method, path in [('get', '/api/analysis/last'), ('get', '/api/analysis/history'),
                             ('get', '/api/analysis/history/0'), ('post', '/api/analysis/reset')]:
            response = getattr(client, method)(path)
            assert response.status_code == 503
            assert response.json() == {'detail': 'Módulo AI no inicializado'}
        assert client.get('/api/analysis/status').json() == {
            'in_progress': False, 'has_previous': False, 'generated_at': None,
        }
