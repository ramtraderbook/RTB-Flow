"""Public launch preflight cost bound, independent of provider calls."""
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.api import generator_routes as routes


def preflight(designer, features=None, iterations=10, fallback=False):
    body = {'strategy_brief': 'scalping', 'run_config': {'date_from': '2026-03-01',
            'date_to': '2026-03-10', 'max_iterations': iterations}, 'designer': designer,
            'generator_features': features}
    app = FastAPI()
    app.include_router(routes.router)
    with patch.object(routes, '_preflight_prompt_tokens', return_value=1000), \
         patch.object(routes, '_ensure_nautilus_cache_coverage_or_400'), \
         patch.object(routes, '_preflight_launch_checks', return_value={'milestone_configured': True,
             'engine_available': True, 'run_in_progress': None, 'config_errors': []}), \
         patch('backend.llm.factory.list_available_providers', return_value=[
             {'provider': 'openai', 'configured': fallback}, {'provider': 'opencode_zen', 'configured': True}]), \
         TestClient(app) as client:
        response = client.post('/api/generator/llm/preflight', json=body)
    assert response.status_code == 200
    return response.json()['cost']


def test_bound_accounts_for_planner_repair_critic_and_retries():
    d = {'provider': 'openai', 'model': 'gpt-6.1-terra', 'max_tokens': 1000,
         'max_budget_usd': 1, 'planner_mode': 'separate', 'critic_mode': 'llm'}
    cost = preflight(d, {'hypothesis_planner_v1': True, 'hypothesis_critic_v1': True})
    call = lambda tokens: 3 * ((1050000 - tokens) * 2 + tokens * 7.5) / 1e6 * 10
    assert cost['breakdown']['designer'] == pytest.approx(call(1000))
    assert cost['breakdown']['repair'] == pytest.approx(call(1000))
    assert cost['breakdown']['planner'] == pytest.approx(2 * call(4096))
    assert cost['breakdown']['critic'] == pytest.approx(call(1000))
    assert cost['upper_bound_usd'] == pytest.approx(sum(cost['breakdown'].values()))
    assert cost['cap_below_bound'] is False
    assert cost['output_only_upper_usd'] == pytest.approx(0.1)


def test_zen_tier_and_fallback_are_accounted_without_changing_old_field():
    d = {'provider': 'opencode_zen', 'model': 'gpt-6.1-sol', 'max_tokens': 1000,
         'max_budget_usd': 1000, 'provider_fallback': 'openai'}
    without = preflight(d, fallback=False)
    with_fallback = preflight(d, fallback=True)
    call = 3 * (1049000 * 4 + 1000 * 15) / 1e6 * 10
    assert without['breakdown']['designer'] == pytest.approx(call)
    assert without['breakdown']['planner'] == 0
    assert without['breakdown']['critic'] == 0
    assert with_fallback['upper_bound_usd'] >= without['upper_bound_usd']
    assert with_fallback['cap_below_bound'] is False
    assert with_fallback['output_only_upper_usd'] == without['output_only_upper_usd']


def test_fallback_uses_its_larger_window_and_price_plus_switch_attempt():
    d = {'provider': 'opencode_zen', 'model': 'deepseek-v4.1-flash', 'max_tokens': 1000,
         'max_budget_usd': 1000, 'provider_fallback': 'openai'}
    cost = preflight(d, fallback=True)
    fallback_call = 3 * (1049000 * 4 + 1000 * 15) / 1e6
    assert cost['breakdown']['designer'] == pytest.approx(10 * fallback_call)
    assert cost['breakdown']['repair'] == pytest.approx(10 * fallback_call)
    assert cost['breakdown']['fallback_switch'] == pytest.approx(fallback_call)
    assert cost['upper_bound_usd'] == pytest.approx(21 * fallback_call)


def test_unknown_model_has_no_bound():
    cost = preflight({'provider': 'openai', 'model': 'unknown', 'max_budget_usd': 1})
    assert cost['upper_bound_usd'] is None
    assert cost['cap_below_bound'] is None
