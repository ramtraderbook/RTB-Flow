"""Iterator integration: a new 5-cell BOTH niche keeps one direction."""
import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import yaml

from backend.generator.llm_designer.hypothesis_planner import PlannerResult
from backend.generator.features import GeneratorFeatures
from backend.generator.llm_designer.models import IterationOutcome
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.signals.semantic_validator import SemanticIssue, SemanticValidationResult, Severity
from backend.tests.generator.test_embedded_planner import CARD, DRAFT, embedded, setup
from backend.tests.generator.test_hypothesis_planner_iterator import card, setup_iterator


def _arm(iterator, direction='BOTH'):
    iterator._run.direction = direction
    iterator._run.archetype = 'momentum_continuation'
    iterator._run.catalog_snapshot = {
        'allowed_catalog': {'general': [
            {'name': 'delta_5m', 'module': 'general'},
            {'name': 'volume_5m', 'module': 'general'},
        ]},
        'allowed_modules': ['general'],
    }
    iterator._use_nautilus = False
    builder = iterator._prompt_builder
    builder._use_nautilus = False
    builder._semantic_lookup = {
        'delta_5m': {'family': 'orderflow_momentum', 'horizon': 'scalping', 'role_hint': 'filter'},
        'volume_5m': {'family': 'volume_regime', 'horizon': 'scalping', 'role_hint': 'filter'},
    }
    builder._viable_archetypes = ['momentum_continuation']
    builder._current_archetype = 'momentum_continuation'
    return iterator


def _oracle(iterator):
    twin = PromptBuilder(iterator._run, iterator._cfg, use_nautilus=False)
    twin._semantic_lookup = dict(iterator._prompt_builder._semantic_lookup)
    twin._viable_archetypes = list(iterator._prompt_builder._viable_archetypes)
    twin._current_archetype = iterator._prompt_builder.current_archetype
    twin._archetype_rr_index = iterator._prompt_builder._archetype_rr_index
    history = getattr(iterator, '_rejection_history', None)
    twin.prepare_iteration(1, None, history)
    twin.select_catalog(history)
    twin.select_niche(history)
    assert twin.current_niche and len(twin.current_niche) == 5
    return list(twin.current_niche)


def _usage(cost):
    return SimpleNamespace(prompt_tokens=5, completion_tokens=7, estimated_cost_usd=cost)


def _yaml(direction):
    return yaml.safe_dump({
        'name': 'probe',
        'direction': direction,
        'primary_timeframe': '5m',
        'required_conditions': [{
            'module': 'general', 'indicator': 'delta_5m', 'operator': '==',
            'value': True, 'description': 'flow',
        }],
        'optional_conditions': {'min_required': 0, 'conditions': []},
        'exit_config': {
            'max_hold_seconds': 60,
            'stop_loss': {'type': 'fixed_pct', 'value': 0.5},
            'take_profit': {'type': 'rr_ratio', 'value': 2.0},
        },
    }, sort_keys=False)


def _response(content, cost=.2):
    return SimpleNamespace(content=content, reasoning='', latency_ms=1, finish_reason='', usage=_usage(cost))


def _persisted_niche(storage):
    calls = []
    for mock in (storage.save_rejected_strategy, storage.save_llm_iteration):
        calls.extend(mock.await_args_list)
    for call in calls:
        blob = call.kwargs.get('audit_blob')
        if not blob:
            continue
        audit = json.loads(blob)
        if isinstance(audit.get('niche_v1'), list):
            return audit['niche_v1']
    return None


@contextmanager
def _reach_dry_run(semantic=None):
    valid = SemanticValidationResult(is_valid=True, issues=[])
    with patch('backend.generator.llm_designer.iterator.validate_strategy_for_archetype',
               side_effect=semantic or (lambda **kwargs: valid)), \
         patch('backend.generator.llm_designer.iterator.validate_generated_exit_bounds', return_value=[]), \
         patch('backend.generator.llm_designer.iterator.validate_excluded_keys', return_value=[]), \
         patch('backend.generator.llm_designer.iterator.find_unsupported_nautilus_indicators', return_value=[]):
        yield


def _silence_local_gates(iterator):
    iterator._validate_strategy = lambda yaml_dict, retry=False: []
    iterator._detect_fire_rate_antipatterns = lambda yaml_dict: []


def _sided_card(direction):
    base = card()
    return base.model_copy(update={'direction': direction})


@pytest.mark.asyncio
async def test_separate_planner_blocks_opposite_card_and_keeps_niche(tmp_path):
    iterator, provider, planner, storage = setup_iterator(True, 'separate', PlannerResult())
    _arm(iterator)
    niche = _oracle(iterator)
    opposite = 'SHORT' if niche[3] == 'LONG' else 'LONG'
    planner.plan_brief = AsyncMock(return_value=PlannerResult(
        card=_sided_card(opposite), prompt_tokens=2, completion_tokens=3, cost_usd=.1))
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome == IterationOutcome.FAIL_VALIDATE
    assert result.error_msg == 'hypothesis_planner: Direction is not allowed by the run'
    assert result.cost_usd == pytest.approx(.1)
    assert result._niche == niche
    assert _persisted_niche(storage) == niche
    assert planner.plan_brief.await_args.args[0]['direction'] == niche[3]
    provider.generate.assert_not_awaited()
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()
    assert result.outcome != IterationOutcome.SKIPPED


@pytest.mark.asyncio
async def test_separate_planner_retains_matching_direction_through_prompt(tmp_path):
    iterator, provider, planner, storage = setup_iterator(True, 'separate', PlannerResult())
    _arm(iterator)
    iterator._cfg.dry_run = True
    _silence_local_gates(iterator)
    niche = _oracle(iterator)
    planner.plan_brief = AsyncMock(return_value=PlannerResult(
        card=_sided_card(niche[3]), prompt_tokens=2, completion_tokens=3, cost_usd=.1))
    provider.generate = AsyncMock(return_value=_response(_yaml(niche[3]), cost=.2))
    with _reach_dry_run():
        result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert planner.plan_brief.await_args.args[0]['direction'] == niche[3]
    prompt = provider.generate.await_args.args[0].messages[-1].content
    assert f'direction del YAML: `{niche[3]}`.' in prompt
    assert ' / '.join(niche) in prompt
    other = 'SHORT' if niche[3] == 'LONG' else 'LONG'
    assert f'direction: {other}' not in prompt
    assert result.outcome == IterationOutcome.SKIPPED
    assert result._niche == niche
    assert _persisted_niche(storage) == niche
    assert yaml.safe_load(result.yaml_content)['direction'] == niche[3]
    assert result.cost_usd == pytest.approx(.3)
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('dry_run', [True, False])
async def test_embedded_both_blocks_opposite_card_before_dry_run_or_screening(tmp_path, dry_run):
    iterator, provider, planner, storage = setup()
    _arm(iterator)
    iterator._cfg.dry_run = dry_run
    _silence_local_gates(iterator)
    niche = _oracle(iterator)
    opposite = 'SHORT' if niche[3] == 'LONG' else 'LONG'
    card_body = {**CARD, 'direction': opposite, 'archetype': 'momentum_continuation',
                 'indicator_requirements': ['delta_5m']}
    draft = {**DRAFT, 'direction': opposite,
             'required_conditions': [{**DRAFT['required_conditions'][0], 'indicator': 'delta_5m'}]}
    provider.generate = AsyncMock(return_value=_response(embedded(card=card_body, draft=draft), cost=.2))
    with _reach_dry_run():
        result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome == IterationOutcome.FAIL_VALIDATE
    assert result.outcome != IterationOutcome.SKIPPED
    assert result.cost_usd == pytest.approx(.2)
    assert result._niche == niche
    assert _persisted_niche(storage) == niche
    assert result.error_msg == 'hypothesis_planner: Direction is not allowed by the run'
    snapshot = planner.validate_card.call_args.args[1]
    assert snapshot['direction'] == niche[3]
    prompt = provider.generate.await_args.args[0].messages[-1].content
    assert f'direction del YAML: `{niche[3]}`.' in prompt
    assert f'direction allowed by the run: {niche[3]}' in prompt
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()
    if not dry_run:
        assert not any(call.kwargs.get('outcome') == 'backtesting'
                       for call in storage.save_rejected_strategy.await_args_list)


@pytest.mark.asyncio
async def test_embedded_matching_direction_is_retained(tmp_path):
    iterator, provider, planner, storage = setup()
    _arm(iterator)
    iterator._cfg.dry_run = True
    _silence_local_gates(iterator)
    niche = _oracle(iterator)
    card_body = {**CARD, 'direction': niche[3], 'archetype': 'momentum_continuation',
                 'indicator_requirements': ['delta_5m']}
    draft = {**DRAFT, 'direction': niche[3],
             'required_conditions': [{**DRAFT['required_conditions'][0], 'indicator': 'delta_5m'}]}
    provider.generate = AsyncMock(return_value=_response(embedded(card=card_body, draft=draft), cost=.2))
    with _reach_dry_run():
        result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome == IterationOutcome.SKIPPED
    assert result.cost_usd == pytest.approx(.2)
    assert result._niche == niche
    assert _persisted_niche(storage) == niche
    assert planner.validate_card.call_args.args[1]['direction'] == niche[3]
    assert yaml.safe_load(result.yaml_content)['direction'] == niche[3]
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('dry_run', [True, False])
async def test_ordinary_both_blocks_opposite_yaml_before_screening(tmp_path, dry_run):
    iterator, provider, planner, storage = setup_iterator(False, 'off', PlannerResult())
    _arm(iterator)
    iterator._cfg.dry_run = dry_run
    _silence_local_gates(iterator)
    niche = _oracle(iterator)
    opposite = 'SHORT' if niche[3] == 'LONG' else 'LONG'
    provider.generate = AsyncMock(return_value=_response(_yaml(opposite), cost=.2))
    with _reach_dry_run():
        result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome == IterationOutcome.FAIL_VALIDATE
    assert result.error_msg == 'hypothesis_direction_mismatch'
    assert result.cost_usd == pytest.approx(.2)
    assert result._niche == niche
    assert _persisted_niche(storage) == niche
    assert yaml.safe_load(result.yaml_content)['direction'] == opposite
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()
    planner.plan_brief.assert_not_awaited()


@pytest.mark.asyncio
async def test_ordinary_both_retains_matching_yaml(tmp_path):
    iterator, provider, planner, storage = setup_iterator(False, 'off', PlannerResult())
    _arm(iterator)
    iterator._cfg.dry_run = True
    _silence_local_gates(iterator)
    niche = _oracle(iterator)
    provider.generate = AsyncMock(return_value=_response(_yaml(niche[3]), cost=.2))
    with _reach_dry_run():
        result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome == IterationOutcome.SKIPPED
    assert result.error_msg != 'hypothesis_direction_mismatch'
    assert result._niche == niche
    assert yaml.safe_load(result.yaml_content)['direction'] == niche[3]
    assert result.cost_usd == pytest.approx(.2)
    planner.plan_brief.assert_not_awaited()


@pytest.mark.asyncio
async def test_semantic_repair_names_niche_and_blocks_opposite_side(tmp_path):
    iterator, provider, planner, storage = setup_iterator(False, 'off', PlannerResult())
    _arm(iterator)
    iterator._cfg.dry_run = True
    iterator._cfg.semantic_repair_attempts = 1
    _silence_local_gates(iterator)
    niche = _oracle(iterator)
    opposite = 'SHORT' if niche[3] == 'LONG' else 'LONG'
    provider.generate = AsyncMock(side_effect=[
        _response(_yaml(niche[3]), cost=.2),
        _response(_yaml(opposite), cost=.3),
    ])
    calls = {'n': 0}

    def semantic(**kwargs):
        calls['n'] += 1
        if calls['n'] == 1:
            return SemanticValidationResult(is_valid=False, issues=[
                SemanticIssue(rule_id='R03', message='need a fast horizon', offending_indicators=['delta_5m'],
                              severity=Severity.ERROR),
            ])
        return SemanticValidationResult(is_valid=True, issues=[])

    with _reach_dry_run(semantic):
        result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert provider.generate.await_count == 2
    repair = provider.generate.await_args_list[1].args[0].messages[-1].content
    assert ' / '.join(niche) in repair
    assert f'direction del YAML: `{niche[3]}`.' in repair
    assert result.outcome == IterationOutcome.FAIL_VALIDATE
    assert result.error_msg == 'hypothesis_direction_mismatch'
    assert result.outcome != IterationOutcome.SKIPPED
    assert result.cost_usd == pytest.approx(.5)
    assert result._niche == niche
    assert _persisted_niche(storage) == niche
    assert yaml.safe_load(result.yaml_content)['direction'] == opposite
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('planned', [True, False])
async def test_repaired_direction_gate_precedes_paid_critic(tmp_path, planned):
    iterator, provider, planner, storage = setup_iterator(False, 'off', PlannerResult())
    _arm(iterator, direction='BOTH' if planned else 'LONG')
    iterator._cfg.dry_run = True
    iterator._cfg.semantic_repair_attempts = 1
    iterator._cfg.features = GeneratorFeatures(hypothesis_critic_v1=True)
    iterator._cfg.critic_mode = 'llm'
    _silence_local_gates(iterator)
    niche = _oracle(iterator) if planned else None
    initial = niche[3] if planned else 'LONG'
    opposite = 'SHORT' if initial == 'LONG' else 'LONG'
    provider.generate = AsyncMock(side_effect=[_response(_yaml(initial), .2), _response(_yaml(opposite), .3)])
    iterator._apply_hypothesis_critic = AsyncMock(return_value=False)
    with _reach_dry_run(_repair_then_pass()):
        result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert provider.generate.await_count == 2
    assert result.cost_usd == pytest.approx(.5)
    assert yaml.safe_load(result.yaml_content)['direction'] == opposite
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()
    if planned:
        assert result.outcome == IterationOutcome.FAIL_VALIDATE
        assert result.error_msg == 'hypothesis_direction_mismatch'
        iterator._apply_hypothesis_critic.assert_not_awaited()
        assert _persisted_niche(storage) == niche
        rejected = storage.save_rejected_strategy.await_args_list
        assert len(rejected) == 1
        assert rejected[0].kwargs['rejection_layer'] == 'hypothesis_direction_mismatch'
        assert rejected[0].kwargs['outcome'] == 'fail_validate'
    else:
        assert result.outcome == IterationOutcome.SKIPPED
        iterator._apply_hypothesis_critic.assert_awaited_once()
        assert not storage.save_rejected_strategy.await_count
        assert storage.save_llm_iteration.await_count == 1


def _repair_then_pass():
    calls = {'n': 0}

    def semantic(**kwargs):
        calls['n'] += 1
        if calls['n'] == 1:
            return SemanticValidationResult(is_valid=False, issues=[
                SemanticIssue(rule_id='R03', message='need a fast horizon', offending_indicators=['delta_5m'],
                              severity=Severity.ERROR),
            ])
        return SemanticValidationResult(is_valid=True, issues=[])

    return semantic


@pytest.mark.asyncio
@pytest.mark.parametrize('lane', ['fixed', 'no_niche'])
@pytest.mark.parametrize('dry_run', [True, False])
async def test_non_planned_repair_keeps_former_card_contract(tmp_path, lane, dry_run):
    """Semantic repair may flip a non-planned side. Dry-run still skips; Cribado still rejects."""
    iterator, provider, planner, storage = setup_iterator(True, 'separate', PlannerResult())
    if lane == 'fixed':
        iterator._run.direction = 'LONG'
    else:
        iterator._run.direction = 'BOTH'
        iterator._prompt_builder._semantic_lookup = {}
    iterator._use_nautilus = False
    iterator._prompt_builder._use_nautilus = False
    iterator._cfg.dry_run = dry_run
    iterator._cfg.semantic_repair_attempts = 1
    _silence_local_gates(iterator)
    planner.plan_brief = AsyncMock(return_value=PlannerResult(
        card=_sided_card('LONG'), prompt_tokens=2, completion_tokens=3, cost_usd=.1))
    provider.generate = AsyncMock(side_effect=[
        _response(_yaml('LONG'), cost=.2),
        _response(_yaml('SHORT'), cost=.3),
    ])
    with _reach_dry_run(_repair_then_pass()):
        result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert provider.generate.await_count == 2
    assert result.cost_usd == pytest.approx(.6)
    assert yaml.safe_load(result.yaml_content)['direction'] == 'SHORT'
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()
    if dry_run:
        assert result.outcome == IterationOutcome.SKIPPED
        assert result.error_msg != 'hypothesis_direction_mismatch'
        assert not any(call.kwargs.get('rejection_layer') == 'hypothesis_direction_mismatch'
                       for call in storage.save_rejected_strategy.await_args_list)
    else:
        assert result.outcome == IterationOutcome.FAIL_VALIDATE
        assert result.error_msg == 'hypothesis_direction_mismatch'
        outcomes = [call.kwargs.get('outcome') for call in storage.save_rejected_strategy.await_args_list]
        assert 'backtesting' in outcomes
        assert any(call.kwargs.get('rejection_layer') == 'hypothesis_direction_mismatch'
                   for call in storage.save_rejected_strategy.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize('direction', ['LONG', 'SHORT'])
async def test_fixed_direction_yaml_is_not_rejected_by_niche_check(tmp_path, direction):
    iterator, provider, planner, storage = setup_iterator(False, 'off', PlannerResult())
    _arm(iterator, direction=direction)
    iterator._cfg.dry_run = True
    _silence_local_gates(iterator)
    other = 'SHORT' if direction == 'LONG' else 'LONG'
    provider.generate = AsyncMock(return_value=_response(_yaml(other), cost=.2))
    with _reach_dry_run():
        result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome == IterationOutcome.SKIPPED
    assert result.error_msg != 'hypothesis_direction_mismatch'
    assert result.cost_usd == pytest.approx(.2)
    planner.plan_brief.assert_not_awaited()


@pytest.mark.asyncio
async def test_legacy_both_without_niche_still_reaches_dry_run(tmp_path):
    iterator, provider, planner, storage = setup_iterator(False, 'off', PlannerResult())
    iterator._run.direction = 'BOTH'
    iterator._prompt_builder._semantic_lookup = {}
    iterator._prompt_builder._use_nautilus = False
    iterator._use_nautilus = False
    iterator._cfg.dry_run = True
    _silence_local_gates(iterator)
    provider.generate = AsyncMock(return_value=_response(_yaml('SHORT'), cost=.2))
    with _reach_dry_run():
        result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome == IterationOutcome.SKIPPED
    assert result._niche is None
    assert result.error_msg != 'hypothesis_direction_mismatch'
    assert result.cost_usd == pytest.approx(.2)
    planner.plan_brief.assert_not_awaited()
