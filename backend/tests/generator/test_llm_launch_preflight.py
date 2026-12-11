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


def call_preflight(*, configured=True, cache_error=None, model='gpt-6.1-sol', coordinator=True,
                   venv_error=None, config_errors=None):
    app = FastAPI()
    app.include_router(routes.router)
    storage = MagicMock()
    engine = MagicMock()
    routes.set_generator_components(engine, storage, ws_manager=None)
    with patch.object(routes, '_ensure_nautilus_cache_coverage_or_400', side_effect=cache_error) as coverage, \
            patch.object(routes, '_milestone_coordinator', MagicMock() if coordinator else None), \
            patch.object(routes, '_get_nautilus_venv_python', side_effect=venv_error, return_value='python'), \
            patch.object(routes, '_fidelity_gate_ready', return_value=True), \
            patch.object(LLMRunConfig, 'validate', return_value=list(config_errors or [])), \
            patch('backend.llm.factory.list_available_providers', return_value=[
                dict(provider='opencode_zen', configured=configured)]), \
            TestClient(app) as client:
        payload = {**BODY, 'designer': {**BODY['designer'], 'model': model}}
        response = client.post('/api/generator/llm/preflight?lane=classic', json=payload)
        coverage.assert_called_once_with('2026-03-01', '2026-03-10', imbalance_warmup_days=0)
    assert not storage.mock_calls
    assert not engine.mock_calls
    return response


def test_milestone_preflight_checks_only_design_and_reports_windows(monkeypatch):
    app = FastAPI()
    app.include_router(routes.router)
    engine = MagicMock()
    engine.data_dir = 'data'
    routes.set_generator_components(engine, MagicMock(), ws_manager=None)
    estimate_windows = []
    def estimate(body, *args):
        estimate_windows.append((body.run_config.date_from, body.run_config.date_to))
        return {}
    with patch.object(routes, '_ensure_nautilus_cache_coverage_or_400') as coverage, \
            patch.object(routes, '_preflight_cost_bound', side_effect=estimate), \
            patch.object(routes, '_milestone_coordinator', MagicMock()), \
            patch.object(routes, '_get_nautilus_venv_python', return_value='python'), \
            patch.object(routes, '_fidelity_gate_ready', return_value=True), \
            patch.object(routes, '_feed_exclusions', return_value={}) as exclusions, \
            patch('backend.llm.factory.list_available_providers', return_value=[dict(provider='opencode_zen', configured=True)]), \
            TestClient(app) as client:
        payload = {**BODY, 'run_config': {**BODY['run_config'], 'date_from': '2026-09-02', 'date_to': '2026-10-12'}}
        response = client.post('/api/generator/llm/preflight', json=payload)
    assert response.status_code == 200
    result = response.json()
    assert result['design_window'] == {'date_from': '2026-09-02', 'date_to': '2026-10-05'}
    assert result['holdout_window'] == {'date_from': '2026-10-06', 'date_to': '2026-10-12'}
    coverage.assert_called_once_with('2026-09-02', '2026-10-05', imbalance_warmup_days=0)
    exclusions.assert_called_once_with('data', '2026-09-02', '2026-10-05')
    assert estimate_windows == [('2026-09-02', '2026-10-05')]


def test_milestone_preflight_activity_check_uses_design_days():
    app = FastAPI()
    app.include_router(routes.router)
    payload = {**BODY, 'run_config': {**BODY['run_config'], 'date_from': '2026-01-01', 'date_to': '2026-01-21',
        'fitness_targets': {'min_trades': 20}, 'screening_gates': {'max_trades_per_day': 1}}}
    with patch.object(routes, '_ensure_nautilus_cache_coverage_or_400') as coverage, \
            patch.object(routes, '_fidelity_gate_ready', return_value=True), \
            patch.object(routes, '_get_nautilus_venv_python', return_value='python'), \
            patch('backend.llm.factory.list_available_providers', return_value=[]), TestClient(app) as client:
        result = client.post('/api/generator/llm/preflight', json=payload).json()
    assert not result['ready']
    assert any('activity minimum 20 exceeds maximum 14' in error for error in result['launch']['config_errors'])
    coverage.assert_not_called()


def test_milestone_preflight_short_design_reports_config_error():
    app = FastAPI()
    app.include_router(routes.router)
    with patch.object(routes, '_ensure_nautilus_cache_coverage_or_400') as coverage, \
            patch.object(routes, '_fidelity_gate_ready', return_value=True), \
            patch.object(routes, '_get_nautilus_venv_python', return_value='python'), \
            patch('backend.llm.factory.list_available_providers', return_value=[]), TestClient(app) as client:
        response = client.post('/api/generator/llm/preflight', json=BODY)
    assert response.status_code == 200
    assert response.json()['ready'] is False
    assert any('14' in e for e in response.json()['launch']['config_errors'])
    coverage.assert_not_called()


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


def test_preflight_is_ready_only_when_every_launch_requirement_holds():
    body = call_preflight().json()
    assert body['ready'] is True
    assert body['launch'] == {'milestone_configured': True, 'engine_available': True, 'engine_message': None,
                              'run_in_progress': None, 'config_errors': []}


@pytest.mark.parametrize('kwargs,field,value', [
    ({'coordinator': False}, 'milestone_configured', False),
    ({'venv_error': HTTPException(400, detail='Nautilus engine unavailable: NAUTILUS_VENV_PATH is not configured.')},
     'engine_message', 'Nautilus engine unavailable: NAUTILUS_VENV_PATH is not configured.'),
    ({'config_errors': ['date_from debe ser anterior a date_to']}, 'config_errors', ['date_from debe ser anterior a date_to']),
])
def test_preflight_reports_each_launch_blocker(kwargs, field, value):
    body = call_preflight(**kwargs).json()
    assert body['ready'] is False
    assert body['launch'][field] == value


def test_preflight_reports_a_running_run_without_touching_launch_state(monkeypatch):
    process = MagicMock()
    process.poll.return_value = None
    monkeypatch.setattr(routes, '_current_run_id', 'llm_busy')
    monkeypatch.setattr(routes, '_current_process', process)
    body = call_preflight().json()
    assert body['ready'] is False
    assert body['launch']['run_in_progress'] == 'llm_busy'
    assert routes._current_run_id == 'llm_busy' and routes._current_process is process


def test_preflight_ignores_a_finished_process_without_clearing_it(monkeypatch):
    process = MagicMock()
    process.poll.return_value = 0
    monkeypatch.setattr(routes, '_current_run_id', 'llm_done')
    monkeypatch.setattr(routes, '_current_process', process)
    body = call_preflight().json()
    assert body['launch']['run_in_progress'] is None
    assert routes._current_run_id == 'llm_done'


def _preflight_payload(payload):
    app = FastAPI()
    app.include_router(routes.router)
    routes.set_generator_components(MagicMock(), MagicMock(), ws_manager=None)
    with patch.object(routes, '_ensure_nautilus_cache_coverage_or_400'), \
            patch.object(routes, '_milestone_coordinator', MagicMock()), \
            patch.object(routes, '_get_nautilus_venv_python', return_value='python'), \
            patch.object(routes, '_fidelity_gate_ready', return_value=True), \
            patch.object(LLMRunConfig, 'validate', return_value=[]), \
            patch('backend.llm.factory.list_available_providers', return_value=[dict(provider='openai', configured=True)]), \
            TestClient(app) as client:
        return client.post('/api/generator/llm/preflight?lane=classic', json=payload).json()['cost']


def test_preflight_upper_output_cost_includes_the_llm_critic_call():
    designer = dict(provider='openai', model='gpt-6.1-terra', max_tokens=1000, max_budget_usd=5)
    base = {**BODY, 'designer': designer}
    off = _preflight_payload(base)
    on = _preflight_payload({**base, 'generator_features': {'hypothesis_critic_v1': True},
                             'designer': {**designer, 'critic_mode': 'llm'}})
    assert off['output_only_upper_usd'] == pytest.approx(10 * 1000 * 5 / 1e6)
    assert on['output_only_upper_usd'] == pytest.approx(10 * 2000 * 5 / 1e6)
    assert off['note'] == 'Output tokens only, excluding variable input, retries and price tiers; not a total quote or guaranteed cap.'
    assert 'advisory LLM critic' in on['note']
    planner = _preflight_payload({**base, 'generator_features': {'hypothesis_planner_v1': True},
                                  'designer': {**designer, 'planner_mode': 'separate'}})
    assert 'separate planner' in planner['note'] and planner['output_only_upper_usd'] == off['output_only_upper_usd']
