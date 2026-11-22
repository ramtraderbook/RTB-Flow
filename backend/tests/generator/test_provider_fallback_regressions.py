"""Regression coverage for iteration accounting at a budget boundary."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.generator.llm_designer.hypothesis_planner import PlannerResult
from backend.generator.llm_designer.iterator import _DuplicateOutcome
from backend.generator.llm_designer.models import IterationOutcome, IterationResult, StopReason
from backend.tests.generator.test_hypothesis_planner_iterator import setup_iterator


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome,passed', [
    (_DuplicateOutcome.DUPLICATE, False),
    (IterationOutcome.SKIPPED, False),
    (IterationOutcome.PASS, True),
])
async def test_budget_boundary_keeps_iteration_accounting(outcome, passed, tmp_path):
    it, _, _, storage = setup_iterator(False, 'off', PlannerResult())
    it._run.max_iterations = 1
    it._cfg.max_budget_usd = 1
    result = IterationResult(iteration=1, outcome=outcome, passed=passed, cost_usd=1,
                             fitness_score=.7 if passed else 0, strategy_name='winner')
    it._run_iteration = AsyncMock(return_value=result)
    it._persist_winner_to_memory = MagicMock()
    storage.get_run_config_dict = AsyncMock(return_value={})
    storage.merge_run_config_json = AsyncMock()
    storage.update_run_stats = AsyncMock()
    storage.mark_run_completed = AsyncMock()
    summary = await it.run(str(tmp_path), str(tmp_path))
    assert summary.stop_reason == StopReason.MAX_ITERATIONS  # baseline: no new post-accounting budget stop
    assert summary.failed_count == 0
    assert summary.passed_count == int(passed)
    assert summary.best_fitness == (.7 if passed else 0)
    assert it._persist_winner_to_memory.call_count == int(passed)


def test_resume_restores_quota_streak_without_counting_other_provider_errors():
    import json
    from backend.generator.llm_designer.exploration_checkpoint import checkpoint, restore_streaks

    rows = []
    for number, quota in enumerate((True, True, False, True), 1):
        result = IterationResult(iteration=number, outcome=IterationOutcome.FAIL_PROVIDER)
        result._quota_exhaustion = quota
        rows.append({'run_id': 'r', 'iteration': number, 'outcome': result.outcome.value,
                     'yaml_content': '', 'llm_audit_json': json.dumps({'exploration_checkpoint': checkpoint('r', result)})})
    # A quota row is a terminal provider stop: it forces the cutoff and is not an ordinary failure.
    assert restore_streaks('r', rows[:1]) == (0, 3)
    # A later non-quota, non-transient provider failure resets the provider streak (baseline rule).
    assert restore_streaks('r', rows[:3]) == (1, 0)
    assert restore_streaks('r', rows) == (1, 3)


@pytest.mark.asyncio
async def test_nontransient_provider_failures_preserve_baseline_cutoff(tmp_path):
    it, _, _, storage = setup_iterator(False, 'off', PlannerResult())
    it._run.max_iterations = 4
    it._cfg.max_failures = 10
    it._run_iteration = AsyncMock(side_effect=[IterationResult(iteration=i, outcome=IterationOutcome.FAIL_PROVIDER) for i in range(1, 5)])
    it._persist_nearmiss_to_memory = MagicMock()
    storage.get_run_config_dict = AsyncMock(return_value={})
    storage.merge_run_config_json = AsyncMock()
    storage.update_run_stats = AsyncMock()
    storage.mark_run_completed = AsyncMock()
    summary = await it.run(str(tmp_path), str(tmp_path))
    assert summary.stop_reason == StopReason.MAX_ITERATIONS
    assert it._run_iteration.await_count == 4


@pytest.mark.asyncio
@pytest.mark.parametrize('iterations,reason', [
    (1, StopReason.MAX_ITERATIONS),
    (2, StopReason.TARGET_REACHED),
])
async def test_budget_boundary_preserves_baseline_stop_reason(tmp_path, iterations, reason):
    it, _, _, storage = setup_iterator(False, 'off', PlannerResult())
    it._run.max_iterations = iterations
    it._cfg.max_budget_usd = 1
    it._cfg.target_passed = 1
    storage.get_run_config_dict = AsyncMock(return_value={})
    storage.merge_run_config_json = AsyncMock()
    storage.get_milestone = AsyncMock(return_value=None)
    storage.update_run_stats = AsyncMock()
    storage.mark_run_completed = AsyncMock()
    it._persist_winner_to_memory = MagicMock()
    it._run_iteration = AsyncMock(return_value=IterationResult(
        iteration=1, outcome=IterationOutcome.PASS, passed=True, cost_usd=1, fitness_score=.7,
    ))
    summary = await it.run(str(tmp_path), str(tmp_path))
    assert summary.stop_reason == reason
    assert summary.passed_count == 1 and summary.best_fitness == .7
    it._persist_winner_to_memory.assert_called_once()
    it._run_iteration.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('provider_name,status,message', [
    ('openai', 429, 'You exceeded your current quota'),
    ('anthropic', 400, 'Your credit balance is too low'),
])
async def test_quota_is_reported_as_provider_unavailable(tmp_path, provider_name, status, message):
    from backend.llm.exceptions import LLMAPIError
    it, provider, _, storage = setup_iterator(False, 'off', PlannerResult())
    it._cfg.provider = provider_name
    it._cfg.provider_fallback = 'none'
    it._cfg.max_failures = 1
    it._run.max_iterations = 4
    provider.generate.side_effect = LLMAPIError(message, provider=provider_name, status_code=status)
    storage.get_run_config_dict = AsyncMock(return_value={})
    storage.merge_run_config_json = AsyncMock()
    storage.update_run_stats = AsyncMock()
    storage.mark_run_completed = AsyncMock()
    summary = await it.run(str(tmp_path), str(tmp_path))
    assert summary.iterations[0].outcome == IterationOutcome.FAIL_PROVIDER
    assert summary.stop_reason == StopReason.PROVIDER_UNAVAILABLE
    assert len(summary.iterations) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("max_iterations", [1, 4])
async def test_resume_preserves_terminal_quota_stop(max_iterations, tmp_path):
    from backend.generator.features import GeneratorFeatures
    from backend.generator.llm_designer.exploration_checkpoint import checkpoint
    import json

    it, _, _, storage = setup_iterator(False, "off", PlannerResult())
    it._cfg.features = GeneratorFeatures(exploration_progress_v1=True)
    it._run.max_iterations = max_iterations
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PROVIDER)
    result._quota_exhaustion = True
    run_id = it._run.run_id
    storage.get_run_iterations = AsyncMock(return_value=[{
        "run_id": run_id, "iteration": 1, "outcome": "fail_provider",
        "yaml_content": "", "llm_audit_json": json.dumps({
            "exploration_checkpoint": checkpoint(run_id, result),
        }),
    }])
    storage.get_run_config_dict = AsyncMock(return_value={})
    storage.merge_run_config_json = AsyncMock()
    storage.update_run_stats = AsyncMock()
    storage.mark_run_completed = AsyncMock()
    it._run_iteration = AsyncMock(side_effect=AssertionError("extra provider call"))

    summary = await it.run(str(tmp_path), str(tmp_path))
    assert summary.stop_reason == StopReason.PROVIDER_UNAVAILABLE
    assert summary.failed_count == 1
    it._run_iteration.assert_not_awaited()
