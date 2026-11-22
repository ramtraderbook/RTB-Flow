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
    assert summary.stop_reason == StopReason.BUDGET_EXCEEDED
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
    assert restore_streaks('r', rows[:2]) == (2, 2)
    assert restore_streaks('r', rows) == (4, 1)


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
