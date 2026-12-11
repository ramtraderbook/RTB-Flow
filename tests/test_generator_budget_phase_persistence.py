"""Persist partial run costs when a planner or critic reservation is refused."""
import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from conftest import configure_prompt_builder_stub

from backend.generator.features import GeneratorFeatures
from backend.generator.llm_designer import iterator as it
from backend.generator.llm_designer.hypothesis_critic import HypothesisCritic
from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.llm.base import LLMMessage, LLMRequest, LLMResponse, LLMRole, LLMUsage
from backend.llm.cost_tracker import calculate_cost
from backend.llm.retry import retry_llm
from backend.storage.database import Database


class PricedProvider:
    provider_name = 'openai'
    default_model = 'gpt-6.1-sol'

    def __init__(self, content, output_tokens):
        self.content = content
        self.output_tokens = output_tokens
        self.requests = []

    def count_tokens(self, text, model=None):
        return 1

    @retry_llm()
    async def generate(self, request):
        self.requests.append(request)
        inputs = len(request.get_effective_messages())
        cost = calculate_cost(self.default_model, inputs, self.output_tokens)
        from backend.llm.retry import current_budget_guard
        guard, estimate = current_budget_guard.get()
        guard.cap_usd = estimate(self, request) + cost / 2
        return LLMResponse(content=self.content, model=self.default_model, provider=self.provider_name,
                           usage=LLMUsage.from_counts(inputs, self.output_tokens, cost))


async def run_with_storage(loop, db_path):
    db = Database(str(db_path))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        await storage.save_llm_run(loop._run)
        loop._storage = storage
        summary = await loop.run()
        return summary, await storage.get_run_detail(loop._run.run_id), await storage.get_run_iterations(loop._run.run_id)
    finally:
        await db.close()


def make_run(run_id):
    return LLMRunConfig(run_id=run_id, max_iterations=2, date_from='2025-02-01', date_to='2025-02-03',
                        strategy_brief='synthetic strategy', indicator_filters={'modules': ['orderflow']})


def test_planner_refusal_persists_reported_planner_cost(monkeypatch):
    provider = PricedProvider('{}', 1000)
    billed = calculate_cost(provider.default_model, 2, 1000)
    builder = SimpleNamespace(strategy_brief_context='', current_archetype='momentum_continuation',
                              _get_allowed_catalog=lambda: {}, _semantic_lookup=None,
                              prepare_iteration=lambda *args: 'momentum_continuation')
    monkeypatch.setattr(it, 'PromptBuilder', lambda *args, **kwargs: configure_prompt_builder_stub(builder))
    config = DesignerConfig(provider='openai', model=provider.default_model,
                            max_budget_usd=100.0,
                            planner_mode='separate', features=GeneratorFeatures(hypothesis_planner_v1=True))
    loop = it.StrategyIterator(make_run('planner-budget'), config, AsyncMock(), provider)
    loop._semantic_catalog = {}
    with tempfile.TemporaryDirectory() as tmp:
        summary, run, rows = asyncio.run(run_with_storage(loop, Path(tmp) / 'planner.db'))
    assert len(provider.requests) == 1
    assert summary.stop_reason.value == 'budget_reservation_exhausted'
    assert run['status'] == 'completed'
    assert summary.total_cost_usd == pytest.approx(billed)
    assert len(rows) == 1
    assert sum(row['cost_usd'] for row in rows) == pytest.approx(billed)
    assert rows[0]['tokens_in'] == 2
    assert rows[0]['tokens_out'] == 1000


def test_critic_refusal_persists_reported_designer_cost(monkeypatch):
    provider = PricedProvider('name: probe', 10)
    designer_request = LLMRequest(messages=[LLMMessage(LLMRole.USER, 'abcd')], model=provider.default_model, max_tokens=100)
    billed = calculate_cost(provider.default_model, 1, 10)
    builder = SimpleNamespace(strategy_brief_context='', current_archetype='momentum_continuation',
                              build_request=lambda **kwargs: designer_request, _get_allowed_catalog=lambda: {},
                              _semantic_lookup=None)
    monkeypatch.setattr(it, 'PromptBuilder', lambda *args, **kwargs: configure_prompt_builder_stub(builder))
    config = DesignerConfig(provider='openai', model=provider.default_model, max_tokens=100,
                            max_budget_usd=100.0, critic_mode='llm',
                            features=GeneratorFeatures(hypothesis_critic_v1=True))
    loop = it.StrategyIterator(make_run('critic-budget'), config, AsyncMock(), provider)
    loop._parser.parse = Mock(return_value=SimpleNamespace(
        success=True, reasoning='', audit_blob='', yaml_raw='name: probe', yaml_content='name: probe',
        yaml_dict={'name': 'probe', 'exit_config': {}}))
    loop._run_semantic_validation_with_retry = AsyncMock(side_effect=lambda **kw: (kw['yaml_dict'], kw['result'], False))
    monkeypatch.setattr('backend.signals.strategy_validator.autocorrect_modules_from_catalog', lambda value: ([], []))
    monkeypatch.setattr(it, 'validate_strategy_dict_with_catalog', lambda *args, **kwargs: [])
    monkeypatch.setattr(HypothesisCritic, 'inspect', lambda *args: [])
    monkeypatch.setattr('backend.generator.nautilus_indicator_gate.find_unsupported_nautilus_indicators', lambda value: [])
    with tempfile.TemporaryDirectory() as tmp:
        summary, run, rows = asyncio.run(run_with_storage(loop, Path(tmp) / 'critic.db'))
    assert len(provider.requests) == 1
    assert summary.stop_reason.value == 'budget_reservation_exhausted'
    assert run['status'] == 'completed'
    assert summary.total_cost_usd == pytest.approx(billed)
    assert len(rows) == 1
    assert sum(row['cost_usd'] for row in rows) == pytest.approx(billed)
    assert rows[0]['tokens_in'] == 1
    assert rows[0]['tokens_out'] == 10
