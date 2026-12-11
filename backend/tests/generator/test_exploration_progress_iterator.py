"""Public loop characterization using synthetic provider and screening rows."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

from backend.generator.features import GeneratorFeatures
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import DesignerConfig, StopReason
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


async def run_loop(tmp_path, *, enabled=False, repeated=False, actions=(), budget=10, max_failures=20, captured_rows=None):
    db = Database(str(tmp_path / 'generator.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        run = LLMRunConfig(run_id='run', strategy_brief='scalp', date_from='2026-01-01',
                           date_to='2026-01-10', max_iterations=10,
                           indicator_filters={'modules': ['general']},
                           catalog_snapshot={'allowed_catalog': {'general': []}})
        await storage.save_llm_run(run)
        cfg = DesignerConfig(provider='stub', semantic_repair_attempts=0, target_passed=99,
                             patience=3, max_failures=max_failures, max_budget_usd=budget,
                             features=GeneratorFeatures(exploration_progress_v1=enabled))
        temperatures = []
        count = 0
        provider = MagicMock()
        async def generate(request):
            nonlocal count
            count += 1
            temperatures.append(request.temperature)
            action = actions[count - 1] if count <= len(actions) else 'ok'
            if action == 'provider':
                from backend.llm.exceptions import LLMTimeoutError
                raise LLMTimeoutError('synthetic timeout')
            if action == 'parse':
                return SimpleNamespace(content='bad: [', reasoning='', latency_ms=1, finish_reason='',
                                       usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1, estimated_cost_usd=0))
            # Unknown-coverage attempts must reach screening: exact repeats are now
            # rejected by the novelty gate before screening evidence exists.
            thesis = 1 if repeated and action != 'unknown' else count
            strategy = {'name': f'strategy_{count}', 'direction': 'LONG',
                        'required_conditions': [{'module': 'general', 'indicator': f'indicator_{thesis}',
                                                 'operator': '>', 'value': 1}],
                        'exit_config': {'tp1_close_pct': 100, 'max_hold_seconds': 14400, 'context_invalidation': False, 'stop_loss': {'type': 'pct_from_entry', 'value': 0.4}}}
            if action in ('complex', 'similar'):
                count_required = 5 if action == 'complex' else 4
                strategy['required_conditions'] = [
                    {'module': 'general', 'indicator': f'indicator_{i}', 'operator': '>', 'value': 1}
                    for i in range(count_required)]
                if action == 'complex':
                    strategy['optional_conditions'] = {'conditions': [
                        {'module': 'general', 'indicator': 'indicator_0', 'operator': '>', 'value': 1}
                        for _ in range(7)]}
            return SimpleNamespace(content=yaml.safe_dump(strategy), reasoning='', latency_ms=1, finish_reason='',
                                   usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1,
                                                         estimated_cost_usd=1 if action == 'cost' else 0))
        provider.generate = generate
        iterator = StrategyIterator(run, cfg, storage, provider)
        iterator._persist_winner_to_memory = MagicMock()
        iterator._persist_nearmiss_to_memory = MagicMock()
        async def semantic(**kwargs):
            return kwargs['yaml_dict'], kwargs['result'], False
        iterator._run_semantic_validation_with_retry = semantic
        iterator._detect_fire_rate_antipatterns = MagicMock(return_value=[])
        evidence = {'eval_clean': True, 'coverage_ppm': 1000000, 'entry_signal_count': 2, 'eligible': True}
        async def evaluate(**kwargs):
            iteration = kwargs['iteration']
            action = actions[iteration - 1] if iteration <= len(actions) else 'ok'
            current_evidence = {**evidence, 'coverage_ppm': None} if action == 'unknown' else evidence
            return {}, [], None, {'passes_filters': 0, 'fitness_score': 0.0, 'filter_failures': '[]',
                                  'fitness_json': json.dumps({'screening_evidence': current_evidence})}
        iterator._eval_via_nautilus_subprocess = AsyncMock(side_effect=evaluate)
        with patch('backend.generator.llm_designer.iterator.validate_strategy_dict_with_catalog', return_value=[]), \
             patch('backend.generator.llm_designer.iterator.validate_strategy_dict', return_value=[]), \
             patch('backend.signals.strategy_validator.autocorrect_modules_from_catalog', return_value=([], [])), \
             patch('backend.generator.llm_designer.iterator.find_unsupported_nautilus_indicators', return_value=[]):
            summary = await iterator.run(data_dir=str(tmp_path), output_dir=str(tmp_path))
        if captured_rows is not None:
            captured_rows.extend(await storage.get_run_iterations(run.run_id))
        return summary, temperatures
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_off_golden_zero_fitness_stops_before_iteration_four(tmp_path):
    summary, temperatures = await run_loop(tmp_path)
    assert summary.stop_reason == StopReason.PATIENCE_REACHED
    assert summary.total_iterations == 3
    assert temperatures == [0.7, 0.7, 0.3]
    assert all(r.fitness_score == 0.0 for r in summary.iterations)


@pytest.mark.asyncio
async def test_on_new_theses_continue_to_max_iterations(tmp_path):
    summary, temperatures = await run_loop(tmp_path, enabled=True)
    assert summary.stop_reason == StopReason.MAX_ITERATIONS
    assert summary.total_iterations == 10
    assert temperatures == [0.7, 0.7] + [0.3] * 8
    assert summary.best_fitness == 0.0


@pytest.mark.asyncio
async def test_on_repeated_thesis_consumes_patience(tmp_path):
    summary, _ = await run_loop(tmp_path, enabled=True, repeated=True)
    assert summary.stop_reason == StopReason.PATIENCE_REACHED
    assert summary.total_iterations == 4
    assert all(result.outcome.value == 'fail_validate' for result in summary.iterations[1:])
    assert all(result.rejection_layer == 'novelty' for result in summary.iterations[1:])
    assert all(result.error_msg == 'idea repetida de la iteración 1: proponé una tesis distinta'
               for result in summary.iterations[1:])


@pytest.mark.asyncio
async def test_on_transient_error_does_not_consume_or_reset_patience(tmp_path):
    summary, _ = await run_loop(tmp_path, enabled=True, repeated=True,
                                actions=['ok', 'ok', 'provider'])
    assert summary.stop_reason == StopReason.PATIENCE_REACHED
    assert summary.total_iterations == 5


@pytest.mark.asyncio
async def test_on_unknown_neither_resets_nor_consumes_patience(tmp_path):
    summary, _ = await run_loop(tmp_path, enabled=True, repeated=True,
                                actions=['ok', 'ok', 'unknown'])
    assert summary.stop_reason == StopReason.PATIENCE_REACHED
    assert summary.total_iterations == 5


@pytest.mark.asyncio
async def test_complexity_rejects_and_similar_idea_warns_next_prompt(tmp_path):
    summary, _ = await run_loop(tmp_path, enabled=True, actions=['complex', 'similar', 'parse'])
    first, second, third = summary.iterations[:3]
    assert first.outcome.value == 'fail_validate'
    assert first.rejection_layer == 'complexity'
    assert all(term in first.error_msg for term in ('required_conditions', 'familias', 'optional_conditions'))
    assert second.outcome.value != 'fail_validate'
    assert 'idea similar a la iteración 1 (similitud 0.80)' in third.feedback_sent


@pytest.mark.asyncio
async def test_loop_persists_coverage_and_novelty_audit(tmp_path):
    rows = []
    await run_loop(tmp_path, enabled=True, actions=['complex', 'similar', 'parse'], captured_rows=rows)
    audit = json.loads(rows[1]['llm_audit_json'])
    assert audit['catalog_coverage_v1'] == {'before': 0, 'after': 0}
    assert audit['niche_coverage_v1'] == {'before': None, 'after': None}
    assert audit['novelty_v1'] == {'score': 0.8, 'reason': 'similar', 'previous_iteration': 1}


@pytest.mark.asyncio
async def test_on_provider_unavailable_limit_unchanged(tmp_path):
    summary, _ = await run_loop(tmp_path, enabled=True, actions=['provider'] * 3)
    assert summary.stop_reason == StopReason.PROVIDER_UNAVAILABLE
    assert summary.total_iterations == 3


@pytest.mark.asyncio
async def test_on_budget_still_stops(tmp_path):
    summary, _ = await run_loop(tmp_path, enabled=True, actions=['cost'], budget=0.5)
    assert summary.stop_reason == StopReason.BUDGET_EXCEEDED
    assert summary.total_iterations == 1


@pytest.mark.asyncio
async def test_on_max_failures_still_stops(tmp_path):
    summary, _ = await run_loop(tmp_path, enabled=True, actions=['parse', 'parse'], max_failures=2)
    assert summary.stop_reason == StopReason.MAX_FAILURES
    assert summary.total_iterations == 2
