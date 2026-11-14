import asyncio
import json
from unittest.mock import MagicMock

import pytest

from backend.generator.experiment_registry import build_experiment, compare_experiments
from backend.generator.llm_designer.iterator import StrategyIterator, _DuplicateOutcome
from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome, IterationResult
from backend.generator.models import LLMRunConfig
from backend.generator.rejection_funnel import build_rejection_funnel
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


def config(run_id, date_to='2026-01-10'):
    return LLMRunConfig(run_id=run_id, strategy_brief='test', date_from='2026-01-01', date_to=date_to,
                        max_iterations=5, indicator_filters={'modules': ['general']},
                        catalog_snapshot={'allowed_catalog': {'general': []}})


@pytest.mark.asyncio
async def test_s6_public_loop_cancellation_reconciles(tmp_path):
    db = Database(str(tmp_path / 'loop.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        cfg = config('current')
        await storage.save_llm_run(cfg)
        iterator = StrategyIterator(cfg, DesignerConfig(provider='stub'), storage, MagicMock())
        entered = asyncio.Event()
        async def iteration(iteration, **kwargs):
            if iteration == 3:
                entered.set()
                await asyncio.Event().wait()
            outcome = _DuplicateOutcome.DUPLICATE if iteration == 1 else IterationOutcome.FAIL_FITNESS
            await storage.save_rejected_strategy('current', iteration, '', '', 'duplicate' if iteration == 1 else 'fitness', 'test', outcome.value)
            return IterationResult(iteration=iteration, outcome=outcome)
        iterator._run_iteration = iteration
        task = asyncio.create_task(iterator.run(data_dir=str(tmp_path), output_dir=str(tmp_path)))
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        detail = await storage.get_run_detail('current')
        stats = detail['config']['iteration_stats']
        assert detail['total_tested'] == 2
        assert detail['passed_count'] + detail['failed_count'] + stats['duplicate_count'] + stats['other_count'] == 2
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_s7_unrelated_context_not_canonicalized(tmp_path, monkeypatch):
    import backend.generator.screening_priority as priority
    db = Database(str(tmp_path / 'lookup.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        await storage.save_llm_run(config('current'))
        await storage.save_llm_run(config('prior', '2026-01-11'))
        prior = 'name: prior\ndirection: LONG\nrequired_conditions: []\n'
        await storage.save_llm_iteration(run_id='prior', iteration_number=1, strategy_yaml='', yaml_content=prior,
            backtest_result={'outcome': 'fail_fitness'}, fitness_result={'strategy_name': 'prior', 'passes_filters': False})
        calls = []
        real = priority.canonical_yaml_sha256
        monkeypatch.setattr(priority, 'canonical_yaml_sha256', lambda text: (calls.append(text), real(text))[1])
        await storage.find_cross_run_match('current', 'name: probe\ndirection: SHORT\n')
        assert prior not in calls
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_s8_legacy_note_is_annotation_not_rejection(tmp_path):
    path = tmp_path / 'legacy.db'
    db = Database(str(path))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        await storage.save_llm_iteration(run_id='current', iteration_number=1, strategy_yaml='', yaml_content='name: test',
            backtest_result={'outcome': 'fail_fitness'}, fitness_result={'strategy_name': 'test', 'passes_filters': False, 'filter_failures': ['PF']})
        note = 'same thesis as run prior strategy 1'
        await db._conn.execute('UPDATE llm_iterations SET rejection_layer=?, rejection_details=? WHERE run_id=?', ('same_thesis', json.dumps({'summary': note}), 'current'))
        await db._conn.commit()
        before = path.read_bytes()
        rows = await storage.get_run_iterations('current')
        assert rows[0]['cross_run_note'] == note
        assert rows[0]['rejection_layer'] is None and rows[0]['rejection_details'] is None
        assert rows[0]['filter_failures'] == ['PF']
        assert 'same_thesis' not in build_rejection_funnel(rows)['by_rejection_layer']
        assert 'same_thesis' not in build_rejection_funnel([{'outcome': 'pass', 'rejection_layer': 'same_thesis'}])['by_rejection_layer']
        assert path.read_bytes() == before
    finally:
        await db.close()


def test_s10_auto_filter_enable_switch_is_compared():
    def record(run_id, enabled):
        return build_experiment({'run_id': run_id, 'config_json': {'min_avg_trade_pnl_enabled': enabled}}, [], [], {}, [])
    left, right = record('left', True), record('right', False)
    assert left['filters']['min_avg_trade_pnl_enabled'] is True
    assert right['filters']['min_avg_trade_pnl_enabled'] is False
    assert compare_experiments([left, right])['differences']['filters.min_avg_trade_pnl_enabled'] == {'left': True, 'right': False}
