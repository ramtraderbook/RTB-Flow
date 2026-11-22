import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend.api import generator_routes as routes
from backend.generator.llm_designer.archetypes import filter_catalog_for_archetype
from backend.generator.llm_designer.hypothesis import HypothesisCard, Issue
from backend.generator.llm_designer.hypothesis_planner import HypothesisPlanner, PlannerResult
from backend.generator.llm_designer.models import IterationOutcome
from backend.generator.nautilus_indicator_gate import is_cribado_supported
from backend.signals.semantic_validator import load_semantic_catalog, load_semantic_catalog_module_map
from backend.llm.exceptions import LLMAPIError, LLMConfigError, LLMTimeoutError
from backend.tests.generator.test_hypothesis_planner_iterator import card, setup_iterator


@pytest.mark.asyncio
async def test_real_catalog_prompt_is_compact_and_exactly_supported():
    catalog = load_semantic_catalog()
    modules = load_semantic_catalog_module_map()
    provider = MagicMock()
    provider.generate = AsyncMock(side_effect=LLMTimeoutError('offline'))
    planner = HypothesisPlanner(provider)
    await planner.plan_brief({'direction': 'BOTH', 'archetypes': ['momentum_continuation'], 'strategy_brief': 'scalp'}, None, catalog, [])
    request = provider.generate.await_args.args[0]
    text = request.messages[-1].content
    entries = json.loads(text.split('\nAllowed catalog: ', 1)[1].split('\nEnabled archetypes:', 1)[0])
    expected = {name for name in filter_catalog_for_archetype(catalog, 'momentum_continuation') if is_cribado_supported(modules.get(name, ''), name)}
    assert set(entries) == expected
    assert entries and len(text) < 100000
    assert all(set(entry) <= {'family', 'description'} and '\n' not in entry.get('description', '') and len(entry.get('description', '')) <= 160 for entry in entries.values())


def test_real_ltht_depth_key_is_rejected_without_module_field():
    catalog = load_semantic_catalog()
    assert 'module' not in catalog['ltht_bid_levels']
    proposal = card().model_copy(update={'indicator_requirements': ['ltht_bid_levels']})
    issues = HypothesisPlanner(MagicMock()).validate_card(proposal, {'direction': 'BOTH', 'archetypes': ['momentum_continuation'], 'filtered_catalog': catalog})
    assert any(i.code == 'indicator_unsupported' for i in issues)


@pytest.mark.asyncio
@pytest.mark.parametrize('exception,transient', [(LLMTimeoutError('timeout', provider='fake'), True), (LLMAPIError('bad', status_code=400, provider='fake'), False)])
async def test_provider_failures_use_provider_rejection(tmp_path, exception, transient):
    planned = PlannerResult(issues=[Issue(code='provider_error', severity='error', field='provider', message='Provider call failed')], provider_exception=exception)
    iterator, provider, planner, storage = setup_iterator(True, 'separate', planned)
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome == IterationOutcome.FAIL_PROVIDER and result.transient_provider_error is transient
    saved = storage.save_rejected_strategy.await_args.kwargs
    assert saved['rejection_layer'] == 'provider'
    payload = json.loads(saved['rejection_details'])['payload']
    assert {key: payload[key] for key in ('error_type', 'status_code', 'provider')} == {'error_type': type(exception).__name__, 'status_code': getattr(exception, 'status_code', None), 'provider': 'fake'}
    assert payload['issues'][0]['code'] == 'provider_error'
    assert payload['retry_count'] == 0 and payload['rejected_card'] is None
    provider.generate.assert_not_awaited()
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()


@pytest.mark.asyncio
async def test_planner_config_error_persisted_and_aborts(tmp_path, caplog):
    exception = LLMConfigError('bad credentials')
    planned = PlannerResult(issues=[Issue(code='provider_error', severity='error', field='provider', message='Provider call failed')], provider_exception=exception)
    iterator, provider, planner, storage = setup_iterator(True, 'separate', planned)
    with pytest.raises(LLMConfigError, match='bad credentials'):
        await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert storage.save_rejected_strategy.await_args.kwargs['rejection_layer'] == 'provider'
    assert 'configuración del provider' in caplog.text
    provider.generate.assert_not_awaited()
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()


@pytest.mark.asyncio
async def test_exploration_only_after_yaml_reaches_evaluation(tmp_path):
    planned = PlannerResult(card=card())
    iterator, provider, planner, storage = setup_iterator(True, 'separate', planned)
    observed = []
    async def plan(*args):
        observed.append(list(args[3]))
        return planned
    planner.plan_brief.side_effect = plan
    strategy = {'name': 's', 'direction': 'LONG', 'required_conditions': [{'module': 'general', 'indicator': 'delta', 'operator': '>', 'value': 1}], 'exit_config': {'tp1_close_pct': 100, 'max_hold_seconds': 14400, 'context_invalidation': False, 'stop_loss': {'type': 'pct_from_entry', 'value': 0.4}}}
    response = SimpleNamespace(content=yaml.safe_dump(strategy), reasoning='', latency_ms=1, finish_reason='', usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, estimated_cost_usd=0))
    provider.generate.side_effect = [LLMTimeoutError('timeout'), response]
    storage.find_cross_run_match = AsyncMock(return_value=None)
    storage.upsert_llm_iteration_early = AsyncMock()
    iterator._run_semantic_validation_with_retry = AsyncMock(side_effect=lambda **kw: (kw['yaml_dict'], kw['result'], False))
    iterator._detect_fire_rate_antipatterns = MagicMock(return_value=[])
    iterator._eval_via_nautilus_subprocess = AsyncMock(return_value=({}, [], 'synthetic backtest failure', None))
    with patch('backend.generator.llm_designer.iterator.validate_strategy_dict_with_catalog', return_value=[]), patch('backend.generator.llm_designer.iterator.validate_strategy_dict', return_value=[]), patch('backend.signals.strategy_validator.autocorrect_modules_from_catalog', return_value=([], [])), patch('backend.generator.llm_designer.iterator.find_unsupported_nautilus_indicators', return_value=[]):
        first = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
        second = await iterator._run_iteration(2, first, str(tmp_path), str(tmp_path))
    assert first.outcome == IterationOutcome.FAIL_PROVIDER
    assert second.outcome == IterationOutcome.FAIL_BACKTEST
    iterator._eval_via_nautilus_subprocess.assert_awaited_once()
    assert observed == [[], []]
    assert len(iterator._prior_hypotheses) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('flags', [None, {}, {'hypothesis_planner_v1': False}])
async def test_separate_without_flag_http_422(flags):
    app = FastAPI()
    app.include_router(routes.router)
    body = {'strategy_brief': 'scalp', 'designer': {'planner_mode': 'separate'}}
    if flags is not None:
        body['generator_features'] = flags
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
        response = await client.post('/api/generator/llm/runs', json=body)
    assert response.status_code == 422
    assert 'hypothesis_planner_v1' in response.text
