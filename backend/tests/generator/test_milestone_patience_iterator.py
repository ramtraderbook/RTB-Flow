"""Patience progress when screening suppresses fitness (milestone lane)."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.generator.features import GeneratorFeatures
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import (
    DesignerConfig,
    IterationOutcome,
    IterationResult,
    StopReason,
)
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


def _strategy_yaml(name: str) -> str:
    return (
        f"name: {name}\ndirection: LONG\nrequired_conditions:\n"
        f"- module: general\n  indicator: {name}\n  operator: '>'\n  value: 1\n"
        "exit_config:\n  stop_loss:\n    type: pct_from_entry\n    value: 0.4\n"
    )


async def _run_iterations(
    tmp_path,
    *,
    max_iterations: int,
    patience: int,
    plans: dict[int, dict],
    exploration: bool = False,
):
    db = Database(str(tmp_path / "generator.db"))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        run = LLMRunConfig(
            run_id="run",
            strategy_brief="scalp",
            date_from="2026-01-01",
            date_to="2026-01-10",
            max_iterations=max_iterations,
            indicator_filters={"modules": ["general"]},
            catalog_snapshot={"allowed_catalog": {"general": []}},
        )
        await storage.save_llm_run(run)
        cfg = DesignerConfig(
            provider="stub",
            semantic_repair_attempts=0,
            target_passed=99,
            patience=patience,
            max_failures=99,
            max_budget_usd=10,
            features=GeneratorFeatures(exploration_progress_v1=exploration),
        )
        iterator = StrategyIterator(run, cfg, storage, MagicMock())
        iterator._persist_winner_to_memory = MagicMock()
        iterator._persist_nearmiss_to_memory = MagicMock()

        async def fake_iteration(*, iteration, **_kwargs):
            plan = plans.get(iteration, {})
            passed = bool(plan.get("passed", False))
            fitness = float(plan.get("fitness_score", 0.0))
            name = plan.get("name", f"strategy_{iteration}")
            yaml_content = plan.get("yaml_content", _strategy_yaml(name))
            return IterationResult(
                iteration=iteration,
                outcome=IterationOutcome.PASS if passed else IterationOutcome.FAIL_FITNESS,
                passed=passed,
                fitness_score=fitness,
                strategy_name=name,
                yaml_content=yaml_content,
                backtest_metrics={
                    "screening_evidence": {
                        "eval_clean": True,
                        "coverage_ppm": 1_000_000,
                        "entry_signal_count": 2,
                        "eligible": passed,
                    }
                },
            )

        iterator._run_iteration = AsyncMock(side_effect=fake_iteration)
        summary = await iterator.run(data_dir=str(tmp_path), output_dir=str(tmp_path))
        return summary
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_milestone_zero_fitness_new_passing_candidates_extend_run(tmp_path):
    plans = {
        3: {"passed": True, "name": "candidate_a"},
        8: {"passed": True, "name": "candidate_b"},
        13: {"passed": True, "name": "candidate_c"},
    }
    summary = await _run_iterations(
        tmp_path, max_iterations=20, patience=10, plans=plans
    )
    assert summary.stop_reason == StopReason.MAX_ITERATIONS
    assert summary.total_iterations == 20
    assert summary.passed_count == 3
    assert all(result.fitness_score == 0.0 for result in summary.iterations)


@pytest.mark.asyncio
async def test_milestone_zero_fitness_without_candidates_stops_after_patience(tmp_path):
    summary = await _run_iterations(
        tmp_path, max_iterations=20, patience=10, plans={}
    )
    assert summary.stop_reason == StopReason.PATIENCE_REACHED
    assert summary.total_iterations == 10
    assert summary.passed_count == 0


@pytest.mark.asyncio
async def test_milestone_zero_fitness_duplicate_passing_candidate_does_not_reset(tmp_path):
    repeated_yaml = _strategy_yaml("same_candidate")
    plans = {
        1: {"passed": True, "name": "same_candidate", "yaml_content": repeated_yaml},
        2: {"passed": True, "name": "same_candidate", "yaml_content": repeated_yaml},
    }
    summary = await _run_iterations(
        tmp_path, max_iterations=10, patience=3, plans=plans
    )
    assert summary.stop_reason == StopReason.PATIENCE_REACHED
    assert summary.total_iterations == 4
    assert summary.passed_count == 2


@pytest.mark.asyncio
async def test_classic_fitness_based_reset_is_unchanged(tmp_path):
    plans = {
        1: {"fitness_score": 0.5},
        2: {"passed": True, "fitness_score": 0.5, "name": "equal_a"},
        3: {"passed": True, "fitness_score": 0.5, "name": "equal_b"},
        4: {"fitness_score": 0.5},
        5: {"fitness_score": 0.6},
        6: {"passed": True, "fitness_score": 0.6, "name": "equal_c"},
        7: {"fitness_score": 0.6},
        8: {"fitness_score": 0.6},
        9: {"fitness_score": 0.6},
    }
    summary = await _run_iterations(
        tmp_path, max_iterations=20, patience=4, plans=plans
    )
    assert summary.stop_reason == StopReason.PATIENCE_REACHED
    assert summary.total_iterations == 9
    assert summary.passed_count == 3
    assert summary.best_fitness == 0.6
