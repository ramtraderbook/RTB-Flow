"""Preflight must price the execution selected at admission."""
from unittest.mock import patch
from types import SimpleNamespace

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


def test_realistic_quote_drives_warning_and_preserves_worst_case():
    body = {'strategy_brief': 'scalping', 'designer': {'provider': 'openai', 'model': 'gpt-6.1-terra',
            'max_tokens': 1000, 'max_budget_usd': 1000}, 'run_config': {'max_iterations': 3}}
    engine = SimpleNamespace(data_dir='data', _indicator_registry=object())
    catalog = {'orderflow': [{'name': 'delta_1h', 'module': 'orderflow', 'type': 'float', 'description': 'delta'}]}
    with patch.object(routes, '_engine', engine), \
         patch.object(routes, 'build_allowed_catalog_from_registry', return_value=catalog), \
         patch.object(routes, '_feed_exclusions', return_value={}):
        high = check(body)['cost']
        assert 0 < high['realistic_estimate_usd'] < high['worst_case_usd']
        assert high['upper_bound_usd'] == high['worst_case_usd']
        body['designer']['max_budget_usd'] = (high['realistic_estimate_usd'] + high['worst_case_usd']) / 2
        middle = check(body)['cost']
        assert middle['cap_below_bound'] is False
        body['designer']['max_budget_usd'] = high['realistic_estimate_usd'] / 2
        low = check(body)['cost']
        assert low['cap_below_bound'] is True
        assert low['message']


def test_realistic_quote_prices_configured_calls_once_without_retries():
    body = {'strategy_brief': 'scalping', 'designer': {'provider': 'openai', 'model': 'gpt-6.1-terra',
            'max_tokens': 1000, 'max_budget_usd': 1000, 'max_context_turns': 2,
            'planner_mode': 'separate', 'critic_mode': 'llm'},
            'generator_features': {'hypothesis_planner_v1': True, 'hypothesis_critic_v1': True},
            'run_config': {'max_iterations': 3}}
    engine = SimpleNamespace(data_dir='data', _indicator_registry=object())
    catalog = {'orderflow': [{'name': 'delta_1h', 'module': 'orderflow', 'type': 'float', 'description': 'delta'}]}
    with patch.object(routes, '_engine', engine), \
         patch.object(routes, 'build_allowed_catalog_from_registry', return_value=catalog), \
         patch.object(routes, '_feed_exclusions', return_value={}), \
         patch('backend.generator.llm_designer.prompt_builder.random.choice', return_value='LONG'), \
         patch.object(routes, '_preflight_prompt_tokens', wraps=routes._preflight_prompt_tokens) as measure:
        from backend.generator.llm_designer.prompt_builder import PromptBuilder
        original_build = PromptBuilder.build_request
        rendered = []

        def capture_prompt(builder, *args, **kwargs):
            prompt = original_build(builder, *args, **kwargs)
            rendered.append(len(prompt.system_prompt) + sum(len(m.content) for m in prompt.messages))
            return prompt

        residues = set()
        boundary = None
        with patch.object(PromptBuilder, 'build_request', capture_prompt):
            for brief in ('flujo', 'flujos', 'impulso', 'rupturas'):
                body['strategy_brief'] = brief
                requested = routes.LLMRunBody.model_validate(body)
                long_tokens = routes._preflight_prompt_tokens(requested)
                long_length = rendered[-1]
                with patch('backend.generator.llm_designer.prompt_builder.random.choice', return_value='SHORT'):
                    short_tokens = routes._preflight_prompt_tokens(requested)
                short_length = rendered[-1]
                assert long_tokens == max(1, long_length // 4)
                assert short_tokens == max(1, short_length // 4)
                residues.add(long_length % 4)
                if short_tokens == long_tokens + 1:
                    boundary = (brief, long_tokens, short_tokens)
        assert residues == {0, 1, 2, 3}
        assert boundary is not None
        body['strategy_brief'], prompt_tokens, short_tokens = boundary
        cost = check(body)['cost']
        effective = measure.call_args.args[0]
        assert routes._preflight_prompt_tokens(effective) == prompt_tokens
    # BOTH resolves LONG/SHORT; the selected example crosses a token boundary.
    assert short_tokens == prompt_tokens + 1
    designer = sum((prompt_tokens + 5000 * i + 500 * 5) / 1e6 for i in range(3))
    planner = (8056 + 2054 * 5) / 1e6
    critic = (4000 + 500 * 5) / 1e6
    repair = sum((prompt_tokens + 5000 * i + 500 * 5) / 1e6 for i in range(3)) * 0.5
    assert cost['realistic_estimate_usd'] == pytest.approx(designer + repair + 3 * (planner + critic))


def test_realistic_quote_uses_primary_base_price_for_observed_run():
    body = {'strategy_brief': 'scalping', 'designer': {'provider': 'opencode_zen',
            'model': 'deepseek-v4.1-flash', 'max_tokens': 8192, 'max_budget_usd': 1},
            'run_config': {'max_iterations': 25}}
    engine = SimpleNamespace(data_dir='data', _indicator_registry=object())
    with patch.object(routes, '_engine', engine), \
         patch.object(routes, '_preflight_prompt_tokens', return_value=20000), \
         patch.object(routes, '_feed_exclusions', return_value={}):
        cost = check(body)['cost']
    assert 0.1 <= cost['realistic_estimate_usd'] <= 1.0
    assert cost['cap_below_bound'] is False
    assert cost['message'] == ''
    assert cost['worst_case_usd'] > cost['realistic_estimate_usd']


@pytest.mark.parametrize('provider,model,prompt,iterations,actual', [
    ('opencode_zen', 'deepseek-v4.1-flash', 13849, 8, 0.0456),
    ('opencode_zen', 'claude-sonnet-5-5', 19801, 8, 0.854),
    ('opencode_zen', 'claude-opus-5-5', 19804, 8, 1.877),
    ('openai', 'gpt-6.1-sol', 12524, 2, 0.065),
])
def test_realistic_quote_matches_observed_run_totals(provider, model, prompt, iterations, actual):
    body = {'strategy_brief': 'scalping', 'designer': {'provider': provider, 'model': model,
            'max_tokens': 8192, 'max_budget_usd': 100, 'max_context_turns': 6},
            'run_config': {'max_iterations': iterations}}
    with patch.object(routes, '_preflight_prompt_tokens', return_value=prompt):
        cost = check(body)['cost']
    assert cost['realistic_estimate_usd'] == pytest.approx(actual, rel=0.35)
    assert cost['worst_case_usd'] == cost['upper_bound_usd']


@pytest.mark.parametrize('provider,model,planner,critic,prompt,iterations,actual', [
    ('opencode_zen', 'deepseek-v4.1-flash', 'separate', 'deterministic', 16000, 6, 0.0606),
    ('anthropic', 'claude-sonnet-5-5', 'embedded', 'llm', 19800, 4, 0.4895),
])
def test_classic_quote_matches_observed_run_totals(provider, model, planner, critic, prompt, iterations, actual):
    body = {'strategy_brief': 'scalping', 'designer': {'provider': provider, 'model': model,
            'max_tokens': 8192, 'max_budget_usd': 100, 'max_context_turns': 6,
            'planner_mode': planner, 'critic_mode': critic},
            'generator_features': {'hypothesis_planner_v1': True, 'hypothesis_critic_v1': True,
                                   'structured_strategy_draft_v1': True},
            'run_config': {'max_iterations': iterations}}
    with patch.object(routes, '_preflight_prompt_tokens', return_value=prompt):
        cost = check(body)['cost']
    print(f'{planner}: {cost["realistic_estimate_usd"]:.6f}')
    assert cost['realistic_estimate_usd'] == pytest.approx(actual, rel=0.35)
    assert cost['worst_case_usd'] == cost['upper_bound_usd']


def test_structured_iterations_are_priced():
    body = {'run_config': {'max_iterations': 10}, 'designer': {'provider': 'openai', 'model': 'gpt-6.1-terra', 'max_tokens': 1000},
            'strategy_request': request_payload()}
    result = check(body)
    assert result['cost']['output_only_upper_usd'] == pytest.approx(3 * 1000 * 5 / 1e6)
    assert result['cost']['breakdown']['designer'] == pytest.approx(3 * 3 * (1049000 * 2 + 1000 * 7.5) / 1e6)


def test_direct_provider_uses_configured_compatible_default(monkeypatch):
    import backend.config as config
    settings = config.Settings(_env_file=None, binance_api_key='test', binance_api_secret='test', llm_default_model='gpt-6.1-terra')
    monkeypatch.setitem(config.__dict__, 'settings', settings)
    result = check({'strategy_brief': 'scalping', 'designer': {'provider': 'openai', 'max_tokens': 1000}, 'run_config': {'max_iterations': 1}})
    assert result['provider']['model'] == 'gpt-6.1-terra'
    assert result['cost']['output_only_upper_usd'] == pytest.approx(0.005)
