"""Proposed by independent verifier mwl7pzge-3m-tzzl (S17/S18): combined boundaries and stopped history accounting."""
import json

import pytest

from backend.tests.generator.test_stop_during_cribado import _run
from backend.generator.llm_designer.models import (
    IterationOutcome, IterationResult, StopReason,
)
from backend.generator.llm_designer.exploration_checkpoint import (
    checkpoint, restore_progress, restore_streaks, restore_totals,
)


@pytest.mark.asyncio
async def test_stop_wins_at_both_boundaries(tmp_path):
    summary, rows, evaluate = await _run(
        tmp_path, enabled=True, max_iterations=1, budget=0.01, critic=True,
    )
    assert summary.stop_reason == StopReason.STOPPED
    assert evaluate.await_count == 1
    assert summary.failed_count == 0
    assert rows[0]["strategy_id"] is None


def test_stopped_history_preserves_streaks_patience_and_cost():
    rows = []
    specs = [
        (IterationOutcome.FAIL_PARSE, False, 0.03),
        (IterationOutcome.FAIL_PROVIDER, True, 0.02),
        (IterationOutcome.SKIPPED, False, 0.037),
    ]
    for number, (outcome, transient, cost) in enumerate(specs, 1):
        result = IterationResult(
            iteration=number, outcome=outcome,
            transient_provider_error=transient,
        )
        rows.append({
            "run_id": "r", "iteration": number, "outcome": outcome.value,
            "yaml_content": "", "cost_usd": cost,
            "llm_audit_json": json.dumps({
                "exploration_checkpoint": checkpoint("r", result),
            }),
        })

    assert restore_streaks("r", rows) == (1, 1)
    assert restore_progress("r", rows) == restore_progress("r", rows[:-1])
    assert restore_progress("r", rows)[0] == 1
    totals = restore_totals("r", rows)
    assert totals["cost_usd"] == pytest.approx(0.087)
    assert totals["failed"] == 2
