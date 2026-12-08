"""Offline HTTP contracts for node freshness and legacy signal retirement."""
import io
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import routes
from backend.utils.indicator_scheduler import IndicatorScheduler
from scripts import supervisor_healthcheck


RETIRED = [
    ('GET', '/api/signals/status'), ('GET', '/api/signals/strategies'),
    ('GET', '/api/signals/strategies/test'), ('GET', '/api/signals/evaluate'),
    ('GET', '/api/signals/history'), ('GET', '/api/signals/context'),
    ('GET', '/api/signals/market-mode'),
    ('POST', '/api/signals/strategies/test/enable'),
    ('POST', '/api/signals/strategies/test/disable'),
]
PAYLOAD = {'error': 'legacy_signal_engine_retired', 'detail': 'Data serves indicators from the Rust node; bots and the backtest evaluate strategies'}


def client_for(monkeypatch, source, node_state=None):
    node = SimpleNamespace(state=lambda newest: node_state)
    scheduler = IndicatorScheduler(indicator_source=source, node_client=node)
    state = SimpleNamespace(indicator_scheduler=scheduler, signal_engine=None, db=Mock(),
                            ws_manager=None, last_aggtrade_ts_ms=1000)
    monkeypatch.setattr(routes, '_app_state', state)
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app), state


@pytest.mark.parametrize('node_state', [
    {'fresh': True, 'age_ms': 1234, 'last_trade_ts_ms': 777, 'seq': 3},
    {'fresh': False, 'age_ms': 16000, 'last_trade_ts_ms': 555, 'seq': 4},
    {'fresh': False, 'age_ms': None, 'last_trade_ts_ms': None, 'seq': None},
])
def test_freshness_endpoints_and_monitor_parser(monkeypatch, node_state):
    client, _ = client_for(monkeypatch, 'node', node_state)
    stale = [] if node_state['fresh'] else ['indicator_node']
    report = {'indicator_node': {'last_updated_ms': node_state['last_trade_ts_ms'],
              'age_seconds': None if node_state['age_ms'] is None else node_state['age_ms'] / 1000,
              'max_age_seconds': None, 'is_fresh': node_state['fresh'], 'is_critical': True,
              'seq': node_state['seq']}}
    fresh = client.get('/api/freshness/health')
    assert fresh.status_code == 200
    assert fresh.json() == {'ok': node_state['fresh'], 'critical_stale': stale,
                            'stale_sources': stale, 'report': report, 'source': 'indicator_node'}
    signals = client.get('/api/signals/health')
    assert signals.status_code == 200
    data = signals.json()
    assert isinstance(data.pop('timestamp_ms'), int)
    assert data == {'all_healthy': node_state['fresh'], 'critical_stale': stale,
                    'sources': report, 'source': 'indicator_node'}
    health = client.get('/api/health/hot-path')
    assert health.status_code == 200
    assert health.json()['freshness'] == {'has_critical_stale': not node_state['fresh'],
        'critical_stale': stale, 'stale_sources': stale, 'report': report, 'source': 'indicator_node'}
    assert health.json()['aggtrade_age_ms'] is not None
    assert health.json()['last_aggtrade_ts_ms'] == 1000
    class Response(io.BytesIO):
        def getcode(self): return 200
    for path, response in [('/freshness/health', fresh), ('/signals/health', signals)]:
        monkeypatch.setattr(supervisor_healthcheck.urllib.request, 'urlopen',
                            lambda *args, **kwargs: Response(response.content))
        parsed, error = supervisor_healthcheck.http_get_json(path)
        assert error is None
        assert parsed == {'http': 200, 'data': response.json()}


@pytest.mark.parametrize('method,path', RETIRED)
def test_signal_only_endpoints_node_410_before_side_effects(monkeypatch, method, path):
    client, state = client_for(monkeypatch, 'node', {'fresh': True, 'age_ms': 0, 'last_trade_ts_ms': 1, 'seq': 1})
    response = client.request(method, path)
    assert response.status_code == 410
    assert response.json() == PAYLOAD
    state.db.assert_not_called()
    assert not state.db.mock_calls


def test_legacy_freshness_and_signal_status_unchanged(monkeypatch):
    client, state = client_for(monkeypatch, 'legacy')
    freshness = SimpleNamespace(has_critical_stale=lambda now: (False, []),
        get_stale_sources=lambda now: [], get_health_report=lambda now: {'aggTrade': {'is_fresh': True}},
        get_age_seconds=lambda source, now: 1.5)
    state.signal_engine = SimpleNamespace(freshness=freshness, get_status=lambda: {'enabled': True})
    assert client.get('/api/signals/status').json() == {'enabled': True}
    assert client.get('/api/freshness/health').json() == {'ok': True, 'critical_stale': [], 'stale_sources': [], 'report': {'aggTrade': {'is_fresh': True}}}
    assert client.get('/api/signals/health').json()['sources'] == {'aggTrade': {'is_fresh': True}}
    assert client.get('/api/health/hot-path').json()['aggtrade_age_ms'] == 1500
