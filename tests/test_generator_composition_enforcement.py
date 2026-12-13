"""Composition is enforced in the shared iterator before screening."""
from unittest.mock import AsyncMock

import pytest
import yaml

from backend.generator.rejection_funnel import build_rejection_funnel
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database
from test_generator_rejection_loop import _make_iterator, _prepare, _response, _run


@pytest.mark.asyncio
@pytest.mark.parametrize('exploration', [False, True], ids=['classic', 'milestone'])
async def test_composition_rejects_before_backtest_and_feeds_next_prompt(tmp_path, monkeypatch, exploration):
    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')
    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path / 'logs'))
    db = Database(str(tmp_path / 'generator.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 2, exploration)
        iterator._run.composition = {'required_indicator_patterns': ['missing_*']}
        iterator._eval_via_nautilus_subprocess = AsyncMock(return_value=({}, [], 'not used', None))
        del iterator._persist_iteration
        del iterator._persist_rejected
        await storage.save_llm_run(iterator._run)
        summary = await _run(iterator)
        rows = await storage.get_run_iterations(iterator._run.run_id)
        assert iterator._eval_via_nautilus_subprocess.await_count == 0
        assert [row['rejection_layer'] for row in rows] == ['composition', 'composition']
        assert 'missing_*' in rows[0]['rejection_details']['summary']
        assert 'sin claves compatibles' in rows[0]['rejection_details']['summary']
        assert build_rejection_funnel(rows)['by_rejection_layer']['composition'] == 2
        assert 'missing_*' in iterator._provider.generate.await_args_list[1].args[0].messages[-1].content
        assert summary.failed_count == 2
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_feedback_lists_matching_rendered_catalog_keys(tmp_path, monkeypatch):
    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')
    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path / 'logs'))
    db = Database(str(tmp_path / 'catalog.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 1, False)
        # Use the same real filtered registry seam as rendered catalog coverage.
        from backend.registry_bootstrap import build_backtest_registry
        from backend.generator.llm_designer.prompt_builder import PromptBuilder
        registry, _, _ = build_backtest_registry()
        iterator._prompt_builder = PromptBuilder(iterator._run, iterator._cfg, indicator_registry=registry,
                                                  data_dir='nonexistent-catalog-fixture')
        iterator._run.composition = {'required_indicator_patterns': ['rsi_*']}
        select_catalog = iterator._prompt_builder.select_catalog
        def select_with_exposure(previous_results):
            header = select_catalog(previous_results)
            iterator._prompt_builder.current_catalog_exposure = ['rsi_5m', 'macd_4h', 'delta_5m', 'cvd_direction_15m']
            return header
        iterator._prompt_builder.select_catalog = select_with_exposure
        iterator._eval_via_nautilus_subprocess = AsyncMock()
        del iterator._persist_iteration
        del iterator._persist_rejected
        await storage.save_llm_run(iterator._run)
        await _run(iterator)
        details = (await storage.get_run_iterations(iterator._run.run_id))[0]['rejection_details']['summary']
        assert 'rsi_*' in details
        assert 'rsi_5m' in details
        assert iterator._eval_via_nautilus_subprocess.await_count == 0
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('composition', [None, {'required_modules': ['orderflow']}], ids=['absent', 'forced-optional'])
async def test_satisfied_or_absent_composition_reaches_backtest(tmp_path, monkeypatch, composition):
    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')
    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path / 'logs'))
    db = Database(str(tmp_path / 'generator.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 1, False)
        iterator._run.composition = composition
        response = _response()
        draft = yaml.safe_load(response.content)
        if composition:
            condition = draft['required_conditions'][0].copy()
            condition['module'] = 'orderflow'
            draft['required_conditions'][0]['module'] = 'general'
            draft['optional_conditions'] = {'min_required': 1, 'conditions': [condition]}
            response.content = yaml.safe_dump(draft)
        iterator._provider.generate = AsyncMock(return_value=response)
        iterator._eval_via_nautilus_subprocess = AsyncMock(return_value=({}, [], 'test dispatch', None))
        await storage.save_llm_run(iterator._run)
        await _run(iterator)
        assert iterator._eval_via_nautilus_subprocess.await_count == 1
    finally:
        await db.close()
