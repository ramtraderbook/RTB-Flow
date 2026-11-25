"""M6.3 adopted (benchmark L67): designer critic_mode='llm' adds advisory LLM findings."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml


@pytest.fixture(autouse=True)
def _supported_indicators(monkeypatch):
    monkeypatch.setattr('backend.generator.nautilus_indicator_gate.find_unsupported_nautilus_indicators', lambda _y: [])
from pydantic import ValidationError

from backend.generator.features import GeneratorFeatures
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome, IterationResult
from backend.generator.models import LLMRunConfig

STRATEGY = {'name': 's', 'direction': 'LONG', 'description': 'enter on strength',
            'required_conditions': [{'module': 'orderflow', 'indicator': 'delta', 'operator': '>', 'value': 0}]}


@pytest.mark.parametrize('provider', ['openai', 'anthropic'])
def test_config_and_api_admission(provider):
    from backend.api.generator_routes import LLMRunBody, MilestoneRunBody, _build_designer_config
    from backend.generator.designer_config_loader import designer_config_from_payload
    assert DesignerConfig().critic_mode == 'deterministic'
    assert DesignerConfig(critic_mode='llm').critic_mode == 'llm'
    with pytest.raises(ValueError, match='critic_mode'):
        DesignerConfig(critic_mode='oracle')
    body = LLMRunBody(strategy_brief='scalp', designer={'provider': provider, 'critic_mode': 'llm'}, generator_features={'hypothesis_critic_v1': True})
    assert _build_designer_config(body).critic_mode == 'llm'
    with pytest.raises(ValidationError, match='critic_mode'):
        LLMRunBody(strategy_brief='scalp', designer={'critic_mode': 'llm'})
    with pytest.raises(ValidationError, match='critic_mode'):
        MilestoneRunBody(strategy_brief='scalp', designer={'critic_mode': 'llm'})
    assert designer_config_from_payload({'critic_mode': 'llm'}, 'r').critic_mode == 'llm'
    assert designer_config_from_payload({}, 'r').critic_mode == 'deterministic'


def make(mode='llm', content=None, budget=10.0, error=None, provider='openai', max_tokens=4096):
    run = LLMRunConfig(run_id='r', strategy_brief='b', date_from='2026-01-01', date_to='2026-01-02',
                       indicator_filters={'modules': ['general']}, catalog_snapshot={'allowed_catalog': {'general': []}})
    cfg = DesignerConfig(provider=provider, model='m', critic_mode=mode, max_budget_usd=budget, max_tokens=max_tokens,
                         features=GeneratorFeatures(hypothesis_critic_v1=True))
    provider = MagicMock()
    if error is not None:
        provider.generate = AsyncMock(side_effect=error)
    else:
        provider.generate = AsyncMock(return_value=SimpleNamespace(
            content=content if content is not None else json.dumps({'issues': []}),
            usage=SimpleNamespace(prompt_tokens=11, completion_tokens=7, estimated_cost_usd=0.002)))
    storage = MagicMock()
    storage.save_llm_iteration = AsyncMock()
    storage.save_rejected_strategy = AsyncMock()
    return StrategyIterator(run, cfg, storage, provider), provider


def result_for(strategy=STRATEGY):
    text = yaml.safe_dump(strategy)
    return IterationResult(iteration=1, outcome=IterationOutcome.PASS, yaml_content=text, yaml_raw=text), strategy


@pytest.mark.asyncio
async def test_llm_findings_are_advisory_shared_codes_with_accounted_cost():
    content = json.dumps({'issues': [{'code': 'lookahead_wording', 'evidence': 'uses an unfinished bar'},
                                     {'code': 'thesis_strategy_mismatch', 'evidence': 'noisy in the benchmark'},
                                     {'code': 'incompatible_conditions', 'evidence': 'model says so', 'severity': 'error'}]})
    iterator, provider = make(content=content)
    result, strategy = result_for()
    blocked = await iterator._apply_hypothesis_critic(result, strategy, 1)
    assert blocked is False and provider.generate.await_count == 1  # an LLM finding never blocks
    llm = [i for i in result._critic_issues if i.get('source') == 'llm']
    assert [i['code'] for i in llm] == ['lookahead_wording', 'incompatible_conditions']
    assert {i['severity'] for i in llm} == {'warning'}
    assert (result.prompt_tokens, result.completion_tokens, result.cost_usd) == (11, 7, 0.002)
    assert result._critic_yaml_binding['inspected_sha256']


@pytest.mark.asyncio
async def test_deterministic_mode_and_deterministic_blocks_make_no_llm_call():
    iterator, provider = make(mode='deterministic')
    result, strategy = result_for()
    await iterator._apply_hypothesis_critic(result, strategy, 1)
    provider.generate.assert_not_awaited()
    blocked_strategy = {**STRATEGY, 'required_conditions': [
        {'module': 'orderflow', 'indicator': 'delta', 'operator': '>', 'value': 3},
        {'module': 'orderflow', 'indicator': 'delta', 'operator': '<=', 'value': 3}]}
    iterator, provider = make()
    result, strategy = result_for(blocked_strategy)
    assert await iterator._apply_hypothesis_critic(result, strategy, 1) is True
    provider.generate.assert_not_awaited()  # already rejected: no extra spend


@pytest.mark.asyncio
@pytest.mark.parametrize('kwargs, evidence', [
    ({'error': RuntimeError('down')}, 'llm critic: RuntimeError'),
    ({'content': 'not json'}, 'llm critic: LLMCriticError'),
    ({'budget': 0.0}, 'llm critic: budget exhausted'),
])
async def test_llm_critic_failures_degrade_to_a_warning(kwargs, evidence):
    iterator, provider = make(**kwargs)
    result, strategy = result_for()
    assert await iterator._apply_hypothesis_critic(result, strategy, 1) is False
    unavailable = [i for i in result._critic_issues if i['code'] == 'critic_unavailable']
    assert unavailable and unavailable[0]['evidence'] == evidence and unavailable[0]['severity'] == 'warning'
    if 'budget' in kwargs:
        provider.generate.assert_not_awaited()


def test_api_rejects_llm_critic_on_unverified_providers():
    from backend.api.generator_routes import LLMRunBody
    with pytest.raises(ValidationError, match='requires a direct OpenAI or Anthropic provider'):
        LLMRunBody(strategy_brief='scalp', designer={'critic_mode': 'llm', 'provider': 'opencode_zen'},
                   generator_features={'hypothesis_critic_v1': True})


@pytest.mark.asyncio
async def test_record_latency_max_tokens_and_audit_provenance():
    iterator, provider = make(content=json.dumps({'issues': [{'code': 'lookahead_wording', 'evidence': 'e'}]}), max_tokens=900)
    result, strategy = result_for()
    await iterator._apply_hypothesis_critic(result, strategy, 1)
    assert provider.generate.await_args.args[0].max_tokens == 900
    record = result._llm_critic
    assert record['status'] == 'ok' and record['issues_added'] == 1 and record['template_version']
    assert record['latency_ms'] >= 0 and result.latency_ms >= record['latency_ms']
    audit = json.loads(StrategyIterator._iteration_audit_blob(result))
    assert audit['llm_critic']['model'] == 'm' and audit['critic_issues'][-1]['source'] == 'llm'


@pytest.mark.asyncio
async def test_direct_anthropic_critic_reaches_sdk_and_parses_advisory():
    from backend.llm.anthropic_provider import AnthropicProvider

    model = 'claude-sonnet-5-5'
    iterator, _ = make(provider='anthropic')
    iterator._cfg.model = model
    provider = AnthropicProvider(api_key='offline-test')
    create = AsyncMock(return_value=SimpleNamespace(
        model=model, stop_reason='end_turn',
        usage=SimpleNamespace(input_tokens=11, output_tokens=7),
        content=[SimpleNamespace(type='text', text=json.dumps({
            'issues': [{'code': 'lookahead_wording', 'evidence': 'unfinished bar'}],
        }))],
    ))
    provider._client = SimpleNamespace(messages=SimpleNamespace(create=create))
    iterator._provider = provider
    result, strategy = result_for()

    assert await iterator._apply_hypothesis_critic(result, strategy, 1) is False
    create.assert_awaited_once()
    kwargs = create.await_args.kwargs
    assert 'betas' not in kwargs and 'temperature' not in kwargs
    assert 'single valid JSON object' in kwargs['system']
    assert result._llm_critic['status'] == 'ok'
    assert any(i['code'] == 'lookahead_wording' and i['severity'] == 'warning'
               and i['source'] == 'llm' for i in result._critic_issues)


@pytest.mark.asyncio
async def test_unsupported_provider_and_doomed_strategies_make_no_call(monkeypatch):
    iterator, provider = make(provider='opencode_zen')
    result, strategy = result_for()
    await iterator._apply_hypothesis_critic(result, strategy, 1)
    provider.generate.assert_not_awaited()
    assert result._critic_issues[-1]['evidence'] == 'llm critic: provider opencode_zen not supported'
    monkeypatch.setattr('backend.generator.nautilus_indicator_gate.find_unsupported_nautilus_indicators', lambda _y: ['x.y'])
    iterator, provider = make()
    result, strategy = result_for()
    await iterator._apply_hypothesis_critic(result, strategy, 1)
    provider.generate.assert_not_awaited()  # Cribado gate will reject it anyway
    assert result._llm_critic['status'] == 'skipped'


@pytest.mark.asyncio
async def test_config_errors_abort_and_corrupt_usage_never_does():
    from backend.llm.exceptions import LLMConfigError
    iterator, provider = make(error=LLMConfigError('no key'))
    result, strategy = result_for()
    with pytest.raises(LLMConfigError):
        await iterator._apply_hypothesis_critic(result, strategy, 1)
    iterator, provider = make()
    provider.generate = AsyncMock(return_value=SimpleNamespace(content=json.dumps({'issues': []}), usage=SimpleNamespace(
        prompt_tokens='lots', completion_tokens=None, estimated_cost_usd=float('nan'))))
    result, strategy = result_for()
    assert await iterator._apply_hypothesis_critic(result, strategy, 1) is False
    assert (result.prompt_tokens, result.completion_tokens, result.cost_usd) == (0, 0, 0.0)


def test_quality_report_ignores_llm_unavailability_and_compare_lists_critic_mode():
    from backend.generator.quality_report import build_quality_report, compare_quality_runs
    audit = {'critic_issues': [{'code': 'critic_unavailable', 'severity': 'warning', 'source': 'llm'}]}
    funnel = build_quality_report({}, [{'outcome': 'pass', 'llm_audit_json': json.dumps(audit)}], [])['funnel']
    assert (funnel['critic_ok'], funnel['critic_unavailable']) == (1, 0)
    base = {'run_id': 'a', 'strategy_brief': 'b', 'direction': 'LONG', 'backtest_mode': 'precise', 'date_from': '1',
            'date_to': '2', 'catalog_snapshot': {'x': 1}}
    result = compare_quality_runs(base, {'designer': {}}, {}, {**base, 'run_id': 'b'}, {'designer': {'critic_mode': 'llm'}}, {})
    assert result['generation']['differences'] == ['critic_mode']
