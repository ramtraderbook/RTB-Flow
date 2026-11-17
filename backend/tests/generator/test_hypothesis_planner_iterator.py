import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.generator.features import GeneratorFeatures
from backend.generator.llm_designer.hypothesis import HypothesisCard
from backend.generator.llm_designer.hypothesis_planner import PlannerResult
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome
from backend.generator.models import LLMRunConfig


def card():
    return HypothesisCard(thesis_id='x', title='unique planner title', mechanism='buying', market_condition='active', expected_behavior='up', falsification_condition='down', direction='LONG', horizon='scalping', archetype='momentum_continuation', indicator_requirements=['delta'], novelty_rationale='new', risks=[], provenance={})


def setup_iterator(enabled, mode, planned):
    run = LLMRunConfig(run_id='test', strategy_brief='scalp', date_from='2026-01-01', date_to='2026-01-02', indicator_filters={'modules': ['general']}, catalog_snapshot={'allowed_catalog': {'general': []}})
    cfg = DesignerConfig(provider='stub', planner_mode=mode, features=GeneratorFeatures(hypothesis_planner_v1=enabled))
    provider = MagicMock()
    provider.generate = AsyncMock(return_value=SimpleNamespace(content='bad: [', reasoning='', latency_ms=1, finish_reason='', usage=SimpleNamespace(prompt_tokens=5, completion_tokens=7, estimated_cost_usd=.2)))
    planner = MagicMock()
    planner.plan_brief = AsyncMock(return_value=planned)
    planner.serialize_card_for_strategy_prompt.return_value = 'unique planner title'
    storage = MagicMock()
    storage.save_llm_iteration = AsyncMock()
    storage.save_rejected_strategy = AsyncMock()
    iterator = StrategyIterator(run, cfg, storage, provider, hypothesis_planner=planner)
    iterator._eval_via_nautilus_subprocess = AsyncMock()
    return iterator, provider, planner, storage


@pytest.mark.asyncio
@pytest.mark.parametrize('enabled,mode', [(False, 'off'), (False, 'separate'), (True, 'off')])
async def test_off_preserves_request(enabled, mode, tmp_path):
    iterator, provider, planner, storage = setup_iterator(enabled, mode, PlannerResult())
    original = iterator._prompt_builder.build_request
    iterator._prompt_builder.build_request = MagicMock(wraps=original)
    await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert 'hypothesis_context' not in iterator._prompt_builder.build_request.call_args.kwargs
    planner.plan_brief.assert_not_awaited()
    assert provider.generate.await_count == 1


@pytest.mark.asyncio
async def test_card_context_and_usage(tmp_path):
    iterator, provider, planner, storage = setup_iterator(True, 'separate', PlannerResult(card=card(), prompt_tokens=2, completion_tokens=3, cost_usd=.1))
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    request = provider.generate.await_args.args[0]
    assert 'unique planner title' in request.messages[-1].content
    assert 'unique planner title' not in request.system_prompt
    assert (result.prompt_tokens, result.completion_tokens) == (7, 10)
    assert result.cost_usd == pytest.approx(.3)
    from backend.generator.llm_designer.hypothesis import read_hypothesis_card
    blob = storage.save_rejected_strategy.await_args.kwargs['audit_blob']
    assert read_hypothesis_card(blob)['card']['title'] == 'unique planner title'
    assert read_hypothesis_card('') is None
    assert read_hypothesis_card('{"old": true}') is None


@pytest.mark.asyncio
async def test_planner_failure_does_not_generate_or_screen(tmp_path):
    from backend.generator.llm_designer.hypothesis import Issue
    planned = PlannerResult(issues=[Issue(code='invalid_card', severity='error', field='card', message='bad card')], prompt_tokens=2, completion_tokens=3, cost_usd=.1)
    iterator, provider, planner, storage = setup_iterator(True, 'separate', planned)
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome == IterationOutcome.FAIL_VALIDATE
    assert result.error_msg == 'hypothesis_planner: bad card'
    assert (result.prompt_tokens, result.completion_tokens, result.cost_usd) == (2, 3, .1)
    provider.generate.assert_not_awaited()
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()
    storage.save_llm_iteration.assert_awaited_once()
