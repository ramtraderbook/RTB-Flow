"""M2.6 embedded planner: one typed response carries the hypothesis card and the strategy draft."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from backend.generator.features import GeneratorFeatures
from backend.generator.llm_designer.hypothesis import Issue, read_hypothesis_card
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome
from backend.generator.llm_designer.structured_adapter import GeneratorStructuredAdapter
from backend.generator.models import LLMRunConfig

DRAFT = {'name': 'demo', 'direction': 'LONG', 'primary_timeframe': '5m',
         'required_conditions': [{'module': 'general', 'indicator': 'x', 'operator': '==', 'value': True, 'description': 'x'}],
         'optional_min_required': 0, 'optional_conditions': [],
         'exit_config': {'max_hold_seconds': 60, 'stop_loss': {'type': 'fixed_pct', 'value': 0.5}}}
CARD = {'thesis_id': 't', 'title': 'embedded card title', 'mechanism': 'buying', 'market_condition': 'active',
        'expected_behavior': 'up', 'falsification_condition': 'down', 'direction': 'LONG', 'horizon': 'scalping',
        'archetype': 'momentum_continuation', 'indicator_requirements': ['x'], 'novelty_rationale': 'new',
        'risks': [], 'provenance': {'model_claims': 'operator'}}


def embedded(card=CARD, draft=DRAFT):
    return json.dumps({'schema_version': 1, 'hypothesis_card': card, 'strategy': draft})


def test_config_accepts_embedded_only_with_both_flags():
    from backend.api.generator_routes import LLMRunBody, MilestoneRunBody, _build_designer_config
    assert DesignerConfig(planner_mode='embedded').planner_mode == 'embedded'
    both = {'hypothesis_planner_v1': True, 'structured_strategy_draft_v1': True}
    body = LLMRunBody(strategy_brief='scalp', designer={'planner_mode': 'embedded'}, generator_features=both)
    assert _build_designer_config(body).planner_mode == 'embedded'
    for features in ({}, {'hypothesis_planner_v1': True}, {'structured_strategy_draft_v1': True}):
        with pytest.raises(ValidationError, match='embedded'):
            LLMRunBody(strategy_brief='scalp', designer={'planner_mode': 'embedded'}, generator_features=features)
    with pytest.raises(ValidationError, match='planner_mode'):
        MilestoneRunBody(strategy_brief='scalp', designer={'planner_mode': 'embedded'})


def test_embedded_adapter_returns_card_and_same_strategy_yaml():
    plain = GeneratorStructuredAdapter({'general': [{'name': 'x'}]})
    adapter = GeneratorStructuredAdapter({'general': [{'name': 'x'}]}, embedded=True)
    result = adapter.to_parse_result(embedded())
    assert result.success
    assert result.yaml_content == plain.to_parse_result(json.dumps(DRAFT)).yaml_content
    assert result.embedded_card.title == 'embedded card title'
    assert 'hypothesis_card' in adapter.instructions()
    # A bare draft or an invalid card is a schema failure, never a silent card-less success.
    for content in (json.dumps(DRAFT), embedded(card={**CARD, 'direction': 'UP'})):
        failed = adapter.to_parse_result(content)
        assert not failed.success and failed.structured_failure_class == 'card_error'
    # A valid card with an invalid strategy stays a draft schema failure.
    broken = adapter.to_parse_result(embedded(draft={**DRAFT, 'direction': 'UP'}))
    assert broken.structured_failure_class == 'schema_error'
    assert getattr(plain.to_parse_result(json.dumps(DRAFT)), 'embedded_card', None) is None


def setup(mode='embedded', content=None, issues=()):
    run = LLMRunConfig(run_id='test', strategy_brief='scalp', date_from='2026-01-01', date_to='2026-01-02',
                       indicator_filters={'modules': ['general']},
                       catalog_snapshot={'allowed_catalog': {'general': [{'name': 'x'}]}})
    cfg = DesignerConfig(provider='stub', planner_mode=mode, semantic_repair_attempts=0,
                         features=GeneratorFeatures(hypothesis_planner_v1=True, structured_strategy_draft_v1=True))
    provider = MagicMock()
    provider.generate = AsyncMock(return_value=SimpleNamespace(
        content=content or embedded(), reasoning='', latency_ms=1, finish_reason='',
        usage=SimpleNamespace(prompt_tokens=5, completion_tokens=7, estimated_cost_usd=.2)))
    planner = MagicMock()
    planner.plan_brief = AsyncMock()
    planner.validate_card.return_value = list(issues)
    from backend.generator.llm_designer.hypothesis_planner import HypothesisPlanner
    planner.embedded_card_rules.side_effect = HypothesisPlanner(MagicMock()).embedded_card_rules
    storage = MagicMock()
    storage.save_llm_iteration = AsyncMock()
    storage.save_rejected_strategy = AsyncMock()
    iterator = StrategyIterator(run, cfg, storage, provider, hypothesis_planner=planner)
    iterator._eval_via_nautilus_subprocess = AsyncMock()
    return iterator, provider, planner, storage


@pytest.mark.asyncio
async def test_embedded_makes_one_call_and_binds_the_card(tmp_path):
    iterator, provider, planner, storage = setup()
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    planner.plan_brief.assert_not_awaited()
    assert provider.generate.await_count == 1
    assert (result.prompt_tokens, result.completion_tokens, result.cost_usd) == (5, 7, .2)
    card = result._hypothesis_card['card']
    assert card['title'] == 'embedded card title'
    # The model never sets provenance: the run binds it.
    assert card['provenance']['run_id'] == 'test' and card['provenance']['planner_mode'] == 'embedded'
    snapshot = planner.validate_card.call_args.args[1]
    assert snapshot['direction'] == iterator._run.direction and snapshot['archetypes']


@pytest.mark.asyncio
async def test_invalid_embedded_card_is_rejected_before_cribado(tmp_path):
    bad = Issue(code='archetype', severity='error', field='archetype', message='Archetype is not enabled')
    iterator, provider, planner, storage = setup(issues=[bad])
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome == IterationOutcome.FAIL_VALIDATE
    assert result.error_msg == 'hypothesis_planner: Archetype is not enabled'
    assert result.cost_usd == .2
    assert provider.generate.await_count == 1
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()
    kwargs = storage.save_rejected_strategy.await_args.kwargs
    assert kwargs['rejection_layer'] == 'hypothesis_planner'
    assert json.loads(kwargs['rejection_details'])['payload']['issues'][0]['code'] == 'archetype'
    assert read_hypothesis_card(kwargs['audit_blob']) is None


@pytest.mark.asyncio
async def test_separate_mode_still_ignores_embedded_contract(tmp_path):
    iterator, provider, planner, storage = setup(mode='separate', content=json.dumps(DRAFT))
    planner.plan_brief.return_value = SimpleNamespace(card=None, issues=[], prompt_tokens=0, completion_tokens=0,
                                                      cost_usd=0, provider_exception=None, issue_history=[],
                                                      retry_count=0, rejected_card=None)
    await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    planner.plan_brief.assert_awaited_once()
    planner.validate_card.assert_not_called()


@pytest.mark.asyncio
async def test_embedded_snapshot_matches_separate_planner_inputs(tmp_path):
    separate, _, sep_planner, _ = setup(mode='separate', content=json.dumps(DRAFT))
    sep_planner.plan_brief.return_value = SimpleNamespace(card=None, issues=[], prompt_tokens=0, completion_tokens=0,
                                                          cost_usd=0, provider_exception=None, issue_history=[],
                                                          retry_count=0, rejected_card=None)
    separate._prior_hypotheses = ['fp-1']
    await separate._run_iteration(1, None, str(tmp_path), str(tmp_path))
    run_config, intent, catalog, prior = sep_planner.plan_brief.await_args.args
    iterator, provider, planner, _ = setup()
    iterator._prior_hypotheses = ['fp-1']
    prepare = MagicMock(wraps=iterator._prompt_builder.prepare_iteration)
    iterator._prompt_builder.prepare_iteration = prepare
    await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    snapshot = planner.validate_card.call_args.args[1]
    assert snapshot == {'direction': run_config['direction'], 'archetypes': run_config['archetypes'],
                        'filtered_catalog': catalog, 'prior_fingerprints': prior, 'strategy_intent': intent}
    assert prepare.call_count == 1  # one archetype rotation per iteration
    # The model is told the card rules for this iteration.
    request = provider.generate.await_args.args[0]
    assert 'Hypothesis card rules (embedded planner)' in request.messages[-1].content
    assert run_config['archetypes'][0] in request.messages[-1].content


@pytest.mark.asyncio
async def test_card_schema_failure_is_a_planner_rejection(tmp_path):
    iterator, provider, planner, storage = setup(content=embedded(card={**CARD, 'horizon': 'swing'}))
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome == IterationOutcome.FAIL_VALIDATE
    assert result.error_msg.startswith('hypothesis_planner: hypothesis_card.horizon')
    assert storage.save_rejected_strategy.await_args.kwargs['rejection_layer'] == 'hypothesis_planner'
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()


@pytest.mark.asyncio
async def test_rejected_card_gets_run_provenance_and_no_new_card_prompt(tmp_path):
    bad = Issue(code='archetype', severity='error', field='archetype', message='Archetype is not enabled')
    iterator, provider, planner, storage = setup(issues=[bad])
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    rejected = json.loads(storage.save_rejected_strategy.await_args.kwargs['rejection_details'])['payload']['rejected_card']
    assert rejected['provenance']['run_id'] == 'test' and 'model_claims' not in rejected['provenance']
    # Embedded has no separate card to follow: no "new card" prompt flag.
    assert not getattr(result, '_planner_failure', False)


@pytest.mark.asyncio
async def test_card_direction_must_match_the_strategy(tmp_path):
    iterator, provider, planner, storage = setup(content=embedded(card={**CARD, 'direction': 'SHORT'}))
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.error_msg == 'hypothesis_direction_mismatch'
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()


def test_semantic_retry_must_repeat_the_validated_card():
    from backend.generator.llm_designer.hypothesis import HypothesisCard
    from backend.generator.llm_designer.models import IterationResult
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_VALIDATE)
    result._hypothesis_card = {'card': {**HypothesisCard.model_validate(CARD).model_dump(mode='json'),
                                        'provenance': {'run_id': 'test'}}}
    keep = SimpleNamespace(embedded_card=HypothesisCard.model_validate(CARD))
    drift = SimpleNamespace(embedded_card=HypothesisCard.model_validate({**CARD, 'mechanism': 'selling'}))
    assert StrategyIterator._embedded_retry_keeps_card(result, keep)
    assert not StrategyIterator._embedded_retry_keeps_card(result, drift)
    assert not StrategyIterator._embedded_retry_keeps_card(result, SimpleNamespace(embedded_card=None))
    # Non-embedded parses (no embedded_card attribute) are unaffected.
    assert StrategyIterator._embedded_retry_keeps_card(result, SimpleNamespace())
