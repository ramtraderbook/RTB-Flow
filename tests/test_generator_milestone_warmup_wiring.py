from dataclasses import replace
from unittest.mock import AsyncMock, patch

import pytest
import yaml

from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database
from test_generator_rejection_loop import _prepare, _response
from test_llm_nautilus_dispatch import _make_iterator


def _run(milestone):
    catalog = {'technical': [dict(name=name, module='technical', type='float', description='test')
                             for name in ('ema_1D_20', 'macd_4h')]}
    run = LLMRunConfig(run_id='warmup', direction='LONG', date_from='2026-03-01', date_to='2026-03-24',
                       catalog_snapshot={'allowed_catalog': catalog, 'allowed_modules': ['technical']})
    if milestone:
        run.design_window = {'date_from': run.date_from, 'date_to': run.date_to}
        run.holdout_window = {'date_from': '2026-03-25', 'date_to': '2026-03-31'}
    return run


def test_restored_catalog_rendering_and_classic_exploration_unchanged():
    config = DesignerConfig()
    classic = PromptBuilder(_run(False), config, use_nautilus=False).build_request(1, [])
    config.features = replace(config.features, exploration_progress_v1=True)
    exploratory = PromptBuilder(_run(False), config, use_nautilus=False).build_request(1, [])
    milestone = PromptBuilder(_run(True), config, use_nautilus=False).build_request(1, [])
    assert classic == exploratory
    assert 'ema_1D_20' in classic.messages[-1].content
    assert 'ema_1D_20' not in milestone.messages[-1].content
    assert 'macd_4h' in milestone.messages[-1].content


def test_fresh_catalog_filters_known_long_warmup():
    from backend.registry_bootstrap import build_backtest_registry
    registry, _, _ = build_backtest_registry()
    run = _run(True)
    run.catalog_snapshot = {}
    builder = PromptBuilder(run, DesignerConfig(), indicator_registry=registry, use_nautilus=True)
    names = {entry['name'] for entries in run.catalog_snapshot['allowed_catalog'].values() for entry in entries}
    assert 'ema_1D_20' not in names
    assert 'macd_4h' in names


@pytest.mark.asyncio
@pytest.mark.parametrize('block', ['required_conditions', 'optional_conditions', 'exit_conditions'])
@pytest.mark.parametrize('milestone', [True, False], ids=['milestone', 'classic'])
async def test_milestone_rejects_long_warmup_before_backtest(tmp_path, monkeypatch, block, milestone):
    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')
    db = Database(str(tmp_path / 'gate.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 1, False)
        if milestone:
            iterator._run.design_window = {'date_from': '2026-03-01', 'date_to': '2026-03-24'}
            iterator._run.holdout_window = {'date_from': '2026-03-25', 'date_to': '2026-03-31'}
        response = _response()
        draft = yaml.safe_load(response.content)
        condition = {'module': 'technical', 'indicator': 'ema_1D_20', 'operator': '>', 'value': 0}
        if block == 'optional_conditions':
            draft[block] = {'min_required': 0, 'conditions': [condition]}
        else:
            draft.setdefault(block, []).append(condition)
        response.content = yaml.safe_dump(draft)
        iterator._provider.generate = AsyncMock(return_value=response)
        iterator._eval_via_nautilus_subprocess = AsyncMock(return_value=({}, [], 'test dispatch', None))
        await storage.save_llm_run(iterator._run)
        with patch('backend.signals.strategy_validator.autocorrect_modules_from_catalog', return_value=([], [])):
            result = await iterator.run()
        if milestone:
            iterator._eval_via_nautilus_subprocess.assert_not_awaited()
            assert 'ema_1D_20 requiere 60 días; hay 21 días disponibles.' in result.iterations[0].error_msg
        else:
            iterator._eval_via_nautilus_subprocess.assert_awaited_once()
            assert result.iterations[0].error_msg == 'test dispatch'
    finally:
        await db.close()
