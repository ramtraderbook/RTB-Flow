"""Resume exploration using only completed, persisted non-financial evidence."""
import json
from unittest.mock import MagicMock

import pytest

from backend.generator.features import GeneratorFeatures
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome, IterationResult, StopReason
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


@pytest.mark.parametrize('rows, expected', [
    ([], (0, set())),
    ([{'run_id': 'other', 'iteration': 1, 'outcome': 'fail_parse', 'yaml_content': '',
       'llm_audit_json': '{}'}], (0, set())),
])
def test_missing_history_never_invents_progress(rows, expected):
    from backend.generator.llm_designer.exploration_checkpoint import restore_progress
    assert restore_progress('resume', rows) == expected


def test_checkpoint_replays_duplicates_unknown_and_tamper():
    from backend.generator.llm_designer.exploration_checkpoint import checkpoint, restore_progress
    evidence = {'eval_clean': True, 'coverage_ppm': 1000000, 'entry_signal_count': 2, 'eligible': True}
    text = 'name: example\ndirection: LONG\nrequired_conditions:\n- indicator: delta\n  operator: ">"\n  value: 0\n'
    rows = []
    for number, metrics in enumerate([evidence, evidence, {}, evidence], 1):
        result = IterationResult(iteration=number, outcome=IterationOutcome.FAIL_FITNESS,
                                 yaml_content=text, backtest_metrics={'screening_evidence': metrics})
        rows.append({'run_id': 'resume', 'iteration': number, 'outcome': result.outcome.value,
                     'yaml_content': text, 'llm_audit_json': json.dumps({'exploration_checkpoint': checkpoint('resume', result)})})
    count, seen = restore_progress('resume', rows)
    assert count == 2 and len(seen) == 1
    assert restore_progress('resume', rows + [rows[-1]]) == (count, seen)
    # Altered bytes, wrong run, future schema and unfinished rows cannot reset state.
    for mutation in ('bytes', 'run', 'version', 'unfinished'):
        corrupt = dict(rows[-1], iteration=5)
        saved = json.loads(corrupt['llm_audit_json'])
        saved['exploration_checkpoint']['iteration'] = 5
        if mutation == 'bytes':
            corrupt['yaml_content'] += '\n'
        elif mutation == 'run':
            saved['exploration_checkpoint']['run_id'] = 'other'
        elif mutation == 'version':
            saved['exploration_checkpoint']['schema_version'] = 2
        else:
            corrupt['outcome'] = 'backtesting'
        corrupt['llm_audit_json'] = json.dumps(saved)
        assert restore_progress('resume', rows + [corrupt]) == (count, seen)


@pytest.mark.asyncio
async def test_resume_preserves_patience_and_stops_before_call(tmp_path):
    db = Database(str(tmp_path / 'resume.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        run = LLMRunConfig(run_id='resume', strategy_brief='test', date_from='2026-01-01', date_to='2026-01-10', max_iterations=8, indicator_filters={'modules': ['general']}, catalog_snapshot={'allowed_catalog': {'general': []}})
        await storage.save_llm_run(run)
        cfg = DesignerConfig(provider='stub', target_passed=99, patience=2, max_failures=99, max_budget_usd=10,
                             features=GeneratorFeatures(exploration_progress_v1=True))
        first = StrategyIterator(run, cfg, storage, MagicMock())
        first._persist_nearmiss_to_memory = MagicMock()
        calls = []
        async def attempt(iteration, **kwargs):
            calls.append(iteration)
            result = IterationResult(iteration=iteration, outcome=IterationOutcome.FAIL_PARSE, yaml_raw='bad: [')
            await first._persist_rejected(result, iteration, 'parse', 'bad')
            if iteration == 1:
                first.stop()
            return result
        first._run_iteration = attempt
        await first.run(data_dir=str(tmp_path), output_dir=str(tmp_path))
        rows = await storage.get_run_iterations(run.run_id)
        assert json.loads(rows[0]['llm_audit_json'])['exploration_checkpoint']['iteration'] == 1
        second = StrategyIterator(run, cfg, storage, MagicMock())
        second._persist_nearmiss_to_memory = MagicMock()
        async def attempt2(iteration, **kwargs):
            calls.append(iteration)
            result = IterationResult(iteration=iteration, outcome=IterationOutcome.FAIL_PARSE, yaml_raw='bad: [')
            await second._persist_rejected(result, iteration, 'parse', 'bad')
            return result
        second._run_iteration = attempt2
        summary = await second.run(data_dir=str(tmp_path), output_dir=str(tmp_path))
        assert calls == [1, 2]
        assert summary.stop_reason == StopReason.PATIENCE_REACHED
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['backtesting', None, 'unknown'])
async def test_unfinished_resume_does_not_mutate_run(tmp_path, outcome):
    db = Database(str(tmp_path / 'refuse.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        run = LLMRunConfig(run_id='refuse', strategy_brief='test', date_from='2026-01-01', date_to='2026-01-10', max_iterations=8, indicator_filters={'modules': ['general']}, catalog_snapshot={'allowed_catalog': {'general': []}})
        await storage.save_llm_run(run)
        await storage.update_run_stats(run.run_id, best_fitness=0.7, passed_count=3, failed_count=2)
        await storage.upsert_llm_iteration_early(run.run_id, 1, outcome, yaml_content='name: test')
        before = await storage.get_run_detail(run.run_id)
        rows = await storage.get_run_iterations(run.run_id)
        cfg = DesignerConfig(provider='stub', features=GeneratorFeatures(exploration_progress_v1=True))
        iterator = StrategyIterator(run, cfg, storage, MagicMock())
        iterator._run_iteration = MagicMock(side_effect=AssertionError('provider called'))
        with pytest.raises(ValueError, match='unfinished iteration'):
            await iterator.run()
        assert await storage.get_run_detail(run.run_id) == before
        assert await storage.get_run_iterations(run.run_id) == rows
        iterator._run_iteration.assert_not_called()
    finally:
        await db.close()


def _run(run_id):
    return LLMRunConfig(run_id=run_id, strategy_brief='test', date_from='2026-01-01', date_to='2026-01-10',
                        max_iterations=8, indicator_filters={'modules': ['general']},
                        catalog_snapshot={'allowed_catalog': {'general': []}})


def _failing_iterator(run, cfg, storage, calls, stop_at=None, outcome=IterationOutcome.FAIL_PARSE):
    iterator = StrategyIterator(run, cfg, storage, MagicMock())
    iterator._persist_nearmiss_to_memory = MagicMock()

    async def attempt(iteration, **kwargs):
        calls.append(iteration)
        result = IterationResult(iteration=iteration, outcome=outcome, yaml_raw='bad: [')
        await iterator._persist_rejected(result, iteration, 'parse', 'bad')
        if iteration == stop_at:
            iterator.stop()
        return result
    iterator._run_iteration = attempt
    return iterator


@pytest.mark.asyncio
async def test_resume_restores_failure_streak_and_best_strategy(tmp_path):
    db = Database(str(tmp_path / 'streak.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        run = _run('streak')
        await storage.save_llm_run(run)
        cfg = DesignerConfig(provider='stub', target_passed=99, patience=99, max_failures=3, max_budget_usd=10,
                             features=GeneratorFeatures(exploration_progress_v1=True))
        calls = []
        await _failing_iterator(run, cfg, storage, calls, stop_at=2).run(data_dir=str(tmp_path), output_dir=str(tmp_path))
        await db._conn.execute("UPDATE llm_iterations SET fitness_score=0.4 WHERE run_id='streak' AND iteration=1")
        await db._conn.commit()
        summary = await _failing_iterator(run, cfg, storage, calls).run(data_dir=str(tmp_path), output_dir=str(tmp_path))
        # Uninterrupted execution stops after the third consecutive failure.
        assert calls == [1, 2, 3]
        assert summary.stop_reason == StopReason.MAX_FAILURES
        assert summary.best_fitness == 0.4 and summary.best_strategy_name == 'iter_1'
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('max_iterations', [3, 8])
async def test_resume_stops_after_provider_error_limit(tmp_path, max_iterations):
    db = Database(str(tmp_path / 'provider.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        run = _run('provider')
        run.max_iterations = max_iterations
        await storage.save_llm_run(run)
        cfg = DesignerConfig(provider='stub', target_passed=99, patience=99, max_failures=99, max_budget_usd=10,
                             features=GeneratorFeatures(exploration_progress_v1=True))
        calls = []
        iterator = StrategyIterator(run, cfg, storage, MagicMock())

        async def attempt(iteration, **kwargs):
            calls.append(iteration)
            result = IterationResult(iteration=iteration, outcome=IterationOutcome.FAIL_PROVIDER,
                                     transient_provider_error=True, yaml_raw='bad')
            await iterator._persist_rejected(result, iteration, 'provider', 'unavailable')
            return result
        iterator._run_iteration = attempt
        first = await iterator.run(data_dir=str(tmp_path), output_dir=str(tmp_path))
        assert first.stop_reason == StopReason.PROVIDER_UNAVAILABLE
        resumed = StrategyIterator(run, cfg, storage, MagicMock())
        resumed._run_iteration = attempt
        second = await resumed.run(data_dir=str(tmp_path), output_dir=str(tmp_path))
        assert calls == [1, 2, 3]
        assert second.stop_reason == StopReason.PROVIDER_UNAVAILABLE
    finally:
        await db.close()


def test_restore_streaks_follows_live_counting_rules():
    from backend.generator.llm_designer.exploration_checkpoint import checkpoint, restore_streaks

    def rows(*specs):
        out = []
        for number, (outcome, transient) in enumerate(specs, 1):
            result = IterationResult(iteration=number, outcome=outcome, transient_provider_error=transient)
            out.append({'run_id': 'r', 'iteration': number, 'outcome': outcome.value, 'yaml_content': '',
                        'llm_audit_json': json.dumps({'exploration_checkpoint': checkpoint('r', result)})})
        return out
    parse, provider, fitness, passed = (IterationOutcome.FAIL_PARSE, IterationOutcome.FAIL_PROVIDER,
                                        IterationOutcome.FAIL_FITNESS, IterationOutcome.PASS)
    assert restore_streaks('r', rows((parse, False), (provider, True), (provider, True))) == (1, 2)
    assert restore_streaks('r', rows((provider, True), (parse, False))) == (1, 0)
    assert restore_streaks('r', rows((parse, False), (fitness, False))) == (0, 0)
    assert restore_streaks('r', rows((parse, False), (passed, False))) == (0, 0)
    # Without a valid checkpoint the persisted outcome still counts; transience is not assumed.
    unchecked = rows((provider, True))
    unchecked[0]['llm_audit_json'] = '{}'
    assert restore_streaks('r', unchecked) == (1, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize('cost', ['NaN', 'inf', -1.0])
async def test_resume_refuses_invalid_persisted_cost_without_mutation(tmp_path, cost):
    db = Database(str(tmp_path / 'cost.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        run = _run('cost')
        await storage.save_llm_run(run)
        cfg = DesignerConfig(provider='stub', target_passed=99, patience=99, max_failures=99, max_budget_usd=10,
                             features=GeneratorFeatures(exploration_progress_v1=True))
        calls = []
        await _failing_iterator(run, cfg, storage, calls, stop_at=1).run(data_dir=str(tmp_path), output_dir=str(tmp_path))
        await db._conn.execute("UPDATE llm_iterations SET cost_usd=? WHERE run_id='cost'", (cost,))
        await db._conn.commit()
        before = (await storage.get_run_detail('cost'), await storage.get_run_iterations('cost'))
        with pytest.raises(ValueError, match='invalid persisted'):
            await _failing_iterator(run, cfg, storage, calls).run(data_dir=str(tmp_path), output_dir=str(tmp_path))
        assert calls == [1]
        assert (await storage.get_run_detail('cost'), await storage.get_run_iterations('cost')) == before
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_checkpoint_persistence_failure_is_fail_soft_and_reported(tmp_path, caplog):
    db = Database(str(tmp_path / 'soft.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        run = _run('soft')
        run.max_iterations = 2
        await storage.save_llm_run(run)
        assert await storage.save_exploration_checkpoint(
            'soft', 9, {'run_id': 'soft', 'iteration': 9, 'outcome': 'fail_parse'}) is False
        cfg = DesignerConfig(provider='stub', target_passed=99, patience=99, max_failures=99, max_budget_usd=10,
                             features=GeneratorFeatures(exploration_progress_v1=True))

        async def broken(*args, **kwargs):
            raise RuntimeError('database is locked')
        storage.save_exploration_checkpoint = broken
        calls = []
        summary = await _failing_iterator(run, cfg, storage, calls).run(data_dir=str(tmp_path), output_dir=str(tmp_path))
        assert calls == [1, 2] and summary.stop_reason == StopReason.MAX_ITERATIONS
        assert 'checkpoint' in caplog.text.lower()
    finally:
        await db.close()
