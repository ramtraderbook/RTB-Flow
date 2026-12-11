"""Request-specific runtime reservation price estimates."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from conftest import configure_prompt_builder_stub

from backend.generator.llm_designer.iterator import _request_attempt_cost
from backend.llm.base import LLMMessage, LLMRequest, LLMRole, LLMResponse, LLMUsage
from backend.llm.catalog import get_model_info
from backend.llm.exceptions import LLMConfigError, LLMTimeoutError, LLMResponseError, LLMAPIError
from backend.llm.retry import retry_llm
from backend.llm.cost_tracker import calculate_cost
from backend.generator.llm_designer import iterator as it
from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


def test_run_refuses_designer_attempt_before_crossing_budget(monkeypatch):
    model = 'gpt-6.1-sol'
    request = LLMRequest(messages=[LLMMessage(LLMRole.USER, 'abcd')], model=model, max_tokens=100)
    cost = calculate_cost(model, 1, 100)
    assert cost > 0

    class Provider:
        default_model = model
        provider_name = 'openai'
        calls = 0
        def count_tokens(self, text, model=None):
            return len(text) // 4
        @retry_llm()
        async def generate(self, req):
            self.calls += 1
            return LLMResponse(content='invalid', model=model, provider='openai',
                               usage=LLMUsage.from_counts(1, 100, cost))

    provider = Provider()
    builder = SimpleNamespace(strategy_brief_context='', current_archetype='momentum_continuation',
                              build_request=lambda **kwargs: request)
    monkeypatch.setattr(it, 'PromptBuilder', lambda *args, **kwargs: configure_prompt_builder_stub(builder))
    loop = it.StrategyIterator(
        LLMRunConfig(run_id='budget-run', max_iterations=5, date_from='2025-02-01', date_to='2025-02-03'),
        DesignerConfig(max_budget_usd=_request_attempt_cost(provider, request) + 1.5 * cost, provider='openai', model=model),
        AsyncMock(), provider,
    )
    loop._persist_nearmiss_to_memory = Mock()
    summary = asyncio.run(loop.run())
    assert provider.calls == 2
    assert summary.stop_reason.value == 'budget_reservation_exhausted'
    assert summary.total_cost_usd == pytest.approx(2 * cost)


def test_run_timeout_charged_once_before_retry_refusal(monkeypatch):
    model = 'gpt-6.1-sol'
    request = LLMRequest(messages=[LLMMessage(LLMRole.USER, 'abcd')], model=model, max_tokens=100)
    cost = calculate_cost(model, 1, 100)
    class Provider:
        default_model = model
        provider_name = 'openai'
        calls = 0
        def count_tokens(self, text, model=None):
            return len(text) // 4
        @retry_llm()
        async def generate(self, req):
            self.calls += 1
            raise LLMTimeoutError('timeout')
    provider = Provider()
    builder = SimpleNamespace(strategy_brief_context='', current_archetype='momentum_continuation',
                              build_request=lambda **kwargs: request)
    monkeypatch.setattr(it, 'PromptBuilder', lambda *args, **kwargs: configure_prompt_builder_stub(builder))
    loop = it.StrategyIterator(
        LLMRunConfig(run_id='budget-retry', max_iterations=5, date_from='2025-02-01', date_to='2025-02-03'),
        DesignerConfig(max_budget_usd=1.5 * _request_attempt_cost(provider, request), provider='openai', model=model),
        AsyncMock(), provider,
    )
    with patch('backend.llm.retry.asyncio.sleep', new_callable=AsyncMock):
        summary = asyncio.run(loop.run())
    assert provider.calls == 1
    assert summary.stop_reason.value == 'budget_reservation_exhausted'
    assert summary.total_cost_usd == pytest.approx(_request_attempt_cost(provider, request))


def test_billed_retry_failure_is_accounted_before_next_reservation(monkeypatch):
    model = 'gpt-6.1-sol'
    request = LLMRequest(messages=[LLMMessage(LLMRole.USER, 'abcd')], model=model, max_tokens=100)
    billed = calculate_cost(model, 1, 60)
    worst = calculate_cost(model, 1, 100)
    class Provider:
        default_model = model
        provider_name = 'openai'
        calls = 0
        def count_tokens(self, text, model=None):
            return len(text) // 4
        @retry_llm()
        async def generate(self, req):
            self.calls += 1
            exc = LLMTimeoutError('billed timeout')
            exc.usage = LLMUsage.from_counts(1, 60, billed)
            raise exc
    provider = Provider()
    builder = SimpleNamespace(strategy_brief_context='', current_archetype='momentum_continuation',
                              build_request=lambda **kwargs: request)
    monkeypatch.setattr(it, 'PromptBuilder', lambda *args, **kwargs: configure_prompt_builder_stub(builder))
    loop = it.StrategyIterator(
        LLMRunConfig(run_id='billed-retry', max_iterations=5, date_from='2025-02-01', date_to='2025-02-03'),
        DesignerConfig(max_budget_usd=_request_attempt_cost(provider, request) + billed / 2, provider='openai', model=model),
        AsyncMock(), provider,
    )
    with patch('backend.llm.retry.asyncio.sleep', new_callable=AsyncMock):
        summary = asyncio.run(loop.run())
    assert provider.calls == 1
    assert summary.stop_reason.value == 'budget_reservation_exhausted'
    assert summary.total_cost_usd == pytest.approx(billed)
    assert summary.total_prompt_tokens == 1
    assert summary.total_completion_tokens == 60


def test_billed_retry_then_success_is_counted_once_each(monkeypatch):
    model = 'gpt-6.1-sol'
    request = LLMRequest(messages=[LLMMessage(LLMRole.USER, 'abcd')], model=model, max_tokens=100)
    billed = calculate_cost(model, 1, 10)
    success = calculate_cost(model, 1, 20)
    worst = calculate_cost(model, 1, 100)
    class Provider:
        default_model = model
        provider_name = 'openai'
        calls = 0
        def count_tokens(self, text, model=None):
            return len(text) // 4
        @retry_llm()
        async def generate(self, req):
            self.calls += 1
            if self.calls == 1:
                exc = LLMTimeoutError('billed timeout')
                exc.usage = LLMUsage.from_counts(1, 10, billed)
                raise exc
            return LLMResponse(content='invalid', model=model, provider='openai',
                               usage=LLMUsage.from_counts(1, 20, success))
    provider = Provider()
    builder = SimpleNamespace(strategy_brief_context='', current_archetype='momentum_continuation', build_request=lambda **kwargs: request)
    monkeypatch.setattr(it, 'PromptBuilder', lambda *args, **kwargs: configure_prompt_builder_stub(builder))
    loop = it.StrategyIterator(
        LLMRunConfig(run_id='billed-success', max_iterations=1, date_from='2025-02-01', date_to='2025-02-03'),
        DesignerConfig(max_budget_usd=2 * _request_attempt_cost(provider, request), provider='openai', model=model), AsyncMock(), provider,
    )
    loop._persist_nearmiss_to_memory = Mock()
    with patch('backend.llm.retry.asyncio.sleep', new_callable=AsyncMock):
        summary = asyncio.run(loop.run())
    assert provider.calls == 2
    assert summary.total_cost_usd == pytest.approx(billed + success)
    assert summary.total_prompt_tokens == 2
    assert summary.total_completion_tokens == 30


def test_billed_credit_failure_is_accounted_before_fallback_reservation(monkeypatch):
    model = 'gpt-6.1-sol'
    request = LLMRequest(messages=[LLMMessage(LLMRole.USER, 'abcd')], model=model, max_tokens=100)
    billed = calculate_cost(model, 1, 60)
    worst = calculate_cost(model, 1, 100)
    class Provider:
        default_model = model
        provider_name = 'openai'
        def __init__(self, fails):
            self.calls = 0
            self.fails = fails
        def count_tokens(self, text, model=None):
            return len(text) // 4
        @retry_llm()
        async def generate(self, req):
            self.calls += 1
            if self.fails:
                raise LLMResponseError('credit', usage=LLMUsage.from_counts(1, 60, billed), reason='credit', provider='openai')
            return LLMResponse(content='invalid', model=model, provider='openai', usage=LLMUsage.from_counts(1, 100, worst))
    primary, fallback = Provider(True), Provider(False)
    builder = SimpleNamespace(strategy_brief_context='', current_archetype='momentum_continuation', build_request=lambda **kwargs: request)
    monkeypatch.setattr(it, 'PromptBuilder', lambda *args, **kwargs: configure_prompt_builder_stub(builder))
    loop = it.StrategyIterator(
        LLMRunConfig(run_id='billed-fallback', max_iterations=5, date_from='2025-02-01', date_to='2025-02-03'),
        DesignerConfig(max_budget_usd=_request_attempt_cost(primary, request) + billed / 2, provider='openai', model=model), AsyncMock(), primary,
    )
    async def switch(*args):
        loop._provider = fallback
        return True
    loop._switch_credit_provider = switch
    summary = asyncio.run(loop.run())
    assert primary.calls == 1
    assert fallback.calls == 0
    assert summary.stop_reason.value == 'budget_reservation_exhausted'
    assert summary.total_cost_usd == pytest.approx(billed)


def test_unbilled_credit_failure_allows_fallback(monkeypatch):
    model = 'gpt-6.1-sol'
    request = LLMRequest(messages=[LLMMessage(LLMRole.USER, 'abcd')], model=model, max_tokens=100)
    cost = calculate_cost(model, 1, 100)
    class Provider:
        default_model = model
        provider_name = 'opencode_zen'
        def __init__(self, fails):
            self.fails, self.calls = fails, 0
        def count_tokens(self, text, model=None):
            return len(text) // 4
        @retry_llm()
        async def generate(self, req):
            self.calls += 1
            if self.fails:
                raise LLMAPIError('insufficient credits', status_code=402, provider='opencode_zen')
            return LLMResponse(content='invalid', model=model, provider='opencode_zen',
                               usage=LLMUsage.from_counts(1, 100, cost))
    primary, fallback = Provider(True), Provider(False)
    builder = SimpleNamespace(strategy_brief_context='', current_archetype='momentum_continuation', build_request=lambda **kwargs: request)
    monkeypatch.setattr(it, 'PromptBuilder', lambda *args, **kwargs: configure_prompt_builder_stub(builder))
    loop = it.StrategyIterator(
        LLMRunConfig(run_id='unbilled-fallback', max_iterations=1, date_from='2025-02-01', date_to='2025-02-03'),
        DesignerConfig(max_budget_usd=1.5 * _request_attempt_cost(primary, request), provider='opencode_zen', model=model), AsyncMock(), primary,
    )
    async def switch(*args):
        loop._provider = fallback
        return True
    loop._switch_credit_provider = switch
    loop._persist_nearmiss_to_memory = Mock()
    summary = asyncio.run(loop.run())
    assert primary.calls == 1
    assert fallback.calls == 1
    assert summary.total_cost_usd == pytest.approx(cost)


def test_repair_timeout_is_charged_once_before_retry_refusal(monkeypatch, tmp_path):
    model = 'gpt-6.1-sol'
    request = LLMRequest(messages=[LLMMessage(LLMRole.USER, 'abcd')], model=model, max_tokens=100)
    reported = calculate_cost(model, 1, 10)
    worst = calculate_cost(model, 1, 100)
    class Provider:
        default_model = model
        provider_name = 'openai'
        calls = 0
        def count_tokens(self, text, model=None):
            return len(text) // 4
        @retry_llm()
        async def generate(self, req):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(content='name: probe', model=model, provider='openai',
                                   usage=LLMUsage.from_counts(1, 10, reported))
            raise LLMTimeoutError('repair timeout')
    provider = Provider()
    builder = SimpleNamespace(strategy_brief_context='', current_archetype='momentum_continuation',
                              build_request=lambda **kwargs: request,
                              build_semantic_retry_request=lambda **kwargs: request)
    monkeypatch.setattr(it, 'PromptBuilder', lambda *args, **kwargs: configure_prompt_builder_stub(builder))
    loop = it.StrategyIterator(
        LLMRunConfig(run_id='budget-repair', max_iterations=5, date_from='2025-02-01', date_to='2025-02-03'),
        DesignerConfig(max_budget_usd=reported + 2.5 * _request_attempt_cost(provider, request), provider='openai', model=model),
        AsyncMock(), provider,
    )
    loop._semantic_catalog = {'probe': {}}
    loop._parser.parse = Mock(return_value=SimpleNamespace(
        success=True, reasoning='', audit_blob='', yaml_raw='name: probe',
        yaml_content='name: probe', yaml_dict={'name': 'probe', 'exit_config': {}}))
    monkeypatch.setattr('backend.signals.strategy_validator.autocorrect_modules_from_catalog', lambda value: ([], []))
    monkeypatch.setattr(it, 'validate_strategy_dict_with_catalog', lambda *args, **kwargs: [])
    issue = SimpleNamespace(rule_id='R02', message='probe conflict', offending_indicators=[], details={})
    monkeypatch.setattr(it, 'validate_strategy_for_archetype', lambda **kwargs: SimpleNamespace(is_valid=False, errors=[issue]))
    async def run_and_read():
        db = Database(str(tmp_path / 'budget.db'))
        await db.connect()
        try:
            storage = GeneratorStorage(db)
            await storage.initialize()
            loop._run.strategy_brief = 'synthetic strategy'
            loop._run.indicator_filters = {'modules': ['orderflow']}
            await storage.save_llm_run(loop._run)
            loop._storage = storage
            with patch('backend.llm.retry.asyncio.sleep', new_callable=AsyncMock):
                summary = await loop.run()
            return summary, await storage.get_run_iterations('budget-repair')
        finally:
            await db.close()
    summary, rows = asyncio.run(run_and_read())
    assert provider.calls == 3
    assert summary.stop_reason.value == 'budget_reservation_exhausted'
    assert summary.total_cost_usd == pytest.approx(reported + 2 * _request_attempt_cost(provider, request))
    assert len(rows) == 1
    assert rows[0]['cost_usd'] == pytest.approx(summary.total_cost_usd)
    assert summary.total_iterations == 1
    assert len(summary.iterations) == 1
    assert summary.iterations[0].iteration == rows[0]['iteration']
    assert summary.iterations[0].cost_usd == pytest.approx(rows[0]['cost_usd'])
    assert json.loads(rows[0]['llm_audit_json'])['unpriced_repair_timeouts'] == 2


def test_attempt_cost_includes_system_history_and_max_output():
    provider = SimpleNamespace(provider_name='openai', default_model='gpt-6.1-sol',
                               count_tokens=lambda text, model=None: len(text))
    request = LLMRequest(system_prompt='system', messages=[LLMMessage(LLMRole.USER, 'history')], max_tokens=20)
    model = get_model_info('openai', 'gpt-6.1-sol')
    inp, out = model.pricing_max or (model.input_price_per_1m, model.output_price_per_1m)
    assert _request_attempt_cost(provider, request) == pytest.approx(((13 + 3 * 256) * inp + 20 * out) / 1_000_000)


def test_attempt_cost_reserves_system_message_and_separate_system_prompt():
    provider = SimpleNamespace(provider_name='openai', default_model='gpt-6.1-sol')
    prompt = '界' * 10000
    request = LLMRequest(system_prompt=prompt, messages=[
        LLMMessage(LLMRole.SYSTEM, 'existing system'),
        LLMMessage(LLMRole.USER, 'history'),
    ], max_tokens=20)
    bounded_input = len(prompt.encode('utf-8')) + len(b'existing system') + len(b'history') + 4 * 256
    assert _request_attempt_cost(provider, request) >= calculate_cost('gpt-6.1-sol', bounded_input, 20)


def test_attempt_cost_uses_top_tier_and_rejects_unknown_model():
    provider = SimpleNamespace(provider_name='opencode_zen', default_model='gpt-6.1-sol',
                               count_tokens=lambda text, model=None: len(text))
    model = get_model_info(provider.provider_name, provider.default_model)
    assert model.pricing_max is not None
    request = LLMRequest(messages=[LLMMessage(LLMRole.USER, 'hello')], max_tokens=10)
    inp, out = model.pricing_max
    assert _request_attempt_cost(provider, request) == pytest.approx(((5 + 2 * 256) * inp + 10 * out) / 1_000_000)
    request.model = 'unknown-model'
    with pytest.raises(LLMConfigError):
        _request_attempt_cost(provider, request)


def test_zen_opus_reservation_covers_settlement_tariff_and_utf8():
    provider = SimpleNamespace(provider_name='opencode_zen', default_model='claude-opus-5-5')
    content = '界' * 100
    request = LLMRequest(messages=[LLMMessage(LLMRole.USER, content)], max_tokens=100)
    bounded_input = len(content.encode('utf-8')) + 512
    assert _request_attempt_cost(provider, request) >= calculate_cost('claude-opus-5-5', bounded_input, 100)
