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


@pytest.mark.asyncio
async def test_rotated_archetype_is_planner_authority(tmp_path):
    from backend.generator.llm_designer.models import IterationResult
    iterator, provider, planner, storage = setup_iterator(True, 'separate', PlannerResult(card=card()))
    iterator._prompt_builder._viable_archetypes = ['momentum_continuation', 'breakout_confirmation']
    iterator._prompt_builder._current_archetype = 'momentum_continuation'
    iterator._prompt_builder._archetype_rr_index = 1
    previous = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE)
    await iterator._run_iteration(2, previous, str(tmp_path), str(tmp_path))
    assert planner.plan_brief.await_args.args[0]['archetypes'] == ['breakout_confirmation']
    assert iterator._prompt_builder.current_archetype == 'breakout_confirmation'


def test_real_planner_rejects_other_archetype():
    from backend.generator.llm_designer.hypothesis_planner import HypothesisPlanner
    planner = HypothesisPlanner(MagicMock())
    issues = planner.validate_card(card(), {'direction': 'BOTH', 'archetypes': ['breakout_confirmation'], 'filtered_catalog': {}})
    assert any(issue.code == 'archetype' for issue in issues)


@pytest.mark.asyncio
async def test_budget_exhausted_by_planner_skips_generation(tmp_path):
    planned = PlannerResult(card=card(), prompt_tokens=2, completion_tokens=3, cost_usd=1.0)
    iterator, provider, planner, storage = setup_iterator(True, 'separate', planned)
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome == IterationOutcome.FAIL_VALIDATE
    assert result.error_msg == 'hypothesis_planner: Remaining run budget exhausted'
    assert result.cost_usd == 1.0
    provider.generate.assert_not_awaited()
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()
    storage.save_llm_iteration.assert_awaited_once()


@pytest.mark.asyncio
async def test_transient_planner_error_preserves_failure_streak(tmp_path):
    from backend.generator.llm_designer.hypothesis import Issue
    from backend.generator.llm_designer.iterator import next_consecutive_failures
    from backend.llm.exceptions import LLMTimeoutError
    planned = PlannerResult(issues=[Issue(code='provider_error', severity='error', field='provider', message='Provider call failed')], provider_exception=LLMTimeoutError('offline'))
    iterator, provider, planner, storage = setup_iterator(True, 'separate', planned)
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome == IterationOutcome.FAIL_PROVIDER
    assert result.transient_provider_error is True
    assert next_consecutive_failures(2, result) == 2
    provider.generate.assert_not_awaited()
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()


@pytest.mark.asyncio
async def test_summary_includes_planner_usage_over_iterations(tmp_path):
    planned = PlannerResult(card=card(), prompt_tokens=2, completion_tokens=3, cost_usd=.1)
    iterator, provider, planner, storage = setup_iterator(True, 'separate', planned)
    iterator._run.max_iterations = 2
    iterator._cfg.target_passed = 99
    storage.update_run_stats = AsyncMock()
    storage.mark_run_completed = AsyncMock()
    summary = await iterator.run(str(tmp_path), str(tmp_path))
    assert summary.total_iterations == 2
    assert summary.total_prompt_tokens == 14
    assert summary.total_completion_tokens == 20
    assert summary.total_cost_usd == pytest.approx(.6)
    assert planner.plan_brief.await_count == 2


@pytest.mark.asyncio
async def test_real_storage_audit_for_accepted_rejected_and_old(tmp_path):
    from backend.generator.llm_designer.hypothesis import read_hypothesis_card
    from backend.generator.llm_designer.models import IterationResult
    from backend.generator.storage import GeneratorStorage
    from backend.storage.database import Database
    db = Database(str(tmp_path / 'audit.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator, _, _, _ = setup_iterator(True, 'separate', PlannerResult(card=card()))
        iterator._storage = storage
        await storage.save_llm_run(iterator._run)
        result = IterationResult(iteration=1, outcome=IterationOutcome.PASS, audit_blob='{"existing": 1}')
        result._hypothesis_card = {'schema_version': 1, 'card': card().model_dump(mode='json'), 'card_sha256': 'hash', 'fingerprint': 'fp'}
        await iterator._persist_iteration(result, 1)
        result.iteration = 2
        result.outcome = IterationOutcome.FAIL_PARSE
        result.audit_blob = 'invalid audit'
        await iterator._persist_rejected(result, 2, 'parse', 'bad')
        await storage.save_rejected_strategy(run_id='test', iteration_number=3, strategy_name='old', raw_yaml='', rejection_layer='parse', rejection_details='bad', outcome='fail_parse', audit_blob='{}')
        async with db._conn.execute('SELECT llm_audit_json FROM llm_iterations ORDER BY iteration') as cursor:
            rows = await cursor.fetchall()
        assert len(rows) == 3
        assert json.loads(rows[0][0])['existing'] == 1
        assert json.loads(rows[1][0])['audit_raw'] == 'invalid audit'
        assert read_hypothesis_card(rows[0][0]) == result._hypothesis_card
        assert read_hypothesis_card(rows[1][0]) == result._hypothesis_card
        assert read_hypothesis_card(rows[2][0]) is None
    finally:
        await db.close()
