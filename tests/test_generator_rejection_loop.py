"""Rejection feedback reaches real design calls, including a resumed run."""
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import pytest
import yaml

from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database
from backend.llm.base import LLMResponse, LLMUsage
from test_llm_enabled_validation import _draft, ABSENT
from test_llm_nautilus_dispatch import _make_iterator


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')


def _response():
    draft = _draft(ABSENT)
    draft['optional_conditions'] = {'min_required': draft.pop('optional_min_required'), 'conditions': []}
    return LLMResponse(content=yaml.safe_dump(draft, sort_keys=False), model='mock', provider='mock',
                       usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
                       finish_reason='stop', raw_response={})


def _distinct_responses(count, *, tp1_rr=None):
    responses = []
    for index in range(count):
        response = _response()
        draft = yaml.safe_load(response.content)
        draft['required_conditions'][0]['indicator'] = f'synthetic_thesis_{index}'
        if tp1_rr is not None:
            draft['exit_config']['tp1_rr'] = tp1_rr
        response.content = yaml.safe_dump(draft)
        responses.append(response)
    return responses


def _prepare(iterator, storage, max_iterations, exploration):
    iterator._storage = storage
    iterator._run.source = 'cli'
    iterator._run.strategy_brief = 'synthetic strategy'
    iterator._run.indicator_filters = {'modules': ['orderflow']}
    iterator._run.max_iterations = max_iterations
    iterator._cfg.max_failures = 99
    iterator._cfg.patience = 99
    iterator._cfg.target_passed = 99
    iterator._cfg.features = replace(iterator._cfg.features, system_prompt_v2_v1=True,
                                     exploration_progress_v1=exploration)
    iterator._provider.generate = AsyncMock(return_value=_response())
    iterator._provider.count_tokens.return_value = 1
    iterator._persist_iteration = AsyncMock()
    iterator._persist_rejected = AsyncMock()
    iterator._validate_strategy = lambda *_args, **_kwargs: []
    iterator._run_semantic_validation_with_retry = AsyncMock(side_effect=lambda **kw: (kw['yaml_dict'], kw['result'], False))
    iterator._detect_fire_rate_antipatterns = lambda *_args, **_kwargs: []


async def _run(iterator):
    with patch('backend.signals.strategy_validator.autocorrect_modules_from_catalog', return_value=([], [])), \
         patch('backend.generator.llm_designer.iterator.find_unsupported_nautilus_indicators', return_value=[]):
        return await iterator.run()


@pytest.mark.asyncio
@pytest.mark.parametrize('exploration', [False, True], ids=['classic', 'milestone'])
async def test_resume_first_design_includes_all_persisted_rejections(tmp_path, exploration):
    db = Database(str(tmp_path / 'resume.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 3 if exploration else 1, exploration)
        await storage.save_llm_run(iterator._run)
        for number in (1, 2):
            await storage.save_rejected_strategy(iterator._run.run_id, number, 'bad', 'bad',
                                                'parse', 'bad syntax', 'fail_parse')
        storage._classic_resume_loop_started = lambda: None
        iterator._eval_via_nautilus_subprocess = AsyncMock(return_value=({}, [], 'test dispatch', None))
        await _run(iterator)
        assert iterator._provider.generate.await_count == 1
        request = iterator._provider.generate.await_args_list[0].args[0]
        assert 'parse/validate: 2' in request.messages[-1].content
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_resumed_run_uses_stored_exit_constraints(tmp_path):
    db = Database(str(tmp_path / 'exit-resume.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 1, False)
        stored = {'sl_range': [0.3, 0.8], 'tp1_close_range': [100.0, 100.0]}
        iterator._run.exit_constraints = stored
        await storage.save_llm_run(iterator._run)
        iterator._run = await storage.get_llm_run_config(iterator._run.run_id)
        assert iterator._run.exit_constraints == stored
        await _run(iterator)
        request = iterator._provider.generate.await_args_list[0].args[0]
        assert '0.3' in request.messages[-1].content
        assert iterator._run.exit_constraints == stored
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_classic_retry_counts_persisted_cost_before_provider_call(tmp_path):
    db = Database(str(tmp_path / 'retry-budget.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 1, False)
        iterator._cfg.max_budget_usd = 1.0
        await storage.save_llm_run(iterator._run)
        await storage.save_llm_iteration(run_id=iterator._run.run_id, iteration_number=1,
                                         strategy_yaml='', yaml_content='',
                                         backtest_result={'outcome': 'fail_parse'},
                                         fitness_result={}, cost_usd=1.0)
        summary = await _run(iterator)
        assert iterator._provider.generate.await_count == 0
        assert summary.total_cost_usd == pytest.approx(1.0)
        assert summary.stop_reason.value == 'budget_exceeded'
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_repeated_exit_warns_on_next_call_without_rejecting(tmp_path):
    db = Database(str(tmp_path / 'exit-loop.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 4, False)
        iterator._provider.generate = AsyncMock(side_effect=_distinct_responses(4, tp1_rr=2.0))
        await storage.save_llm_run(iterator._run)
        row = {'total_trades': 0, 'profit_factor': 0, 'passes_filters': 0,
               'filter_failures': '["Trades 0 < 10"]'}
        iterator._eval_via_nautilus_subprocess = AsyncMock(return_value=({}, [], None, row))
        summary = await _run(iterator)
        assert iterator._provider.generate.await_count == 4
        assert iterator._eval_via_nautilus_subprocess.await_count == 4
        prompt = iterator._provider.generate.await_args_list[3].args[0].messages[-1].content
        assert 'Warning: repeated exit style' in prompt
        assert len(summary.iterations) == 4
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_third_design_call_receives_both_previous_rejections(tmp_path):
    db = Database(str(tmp_path / 'loop.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 3, False)
        iterator._provider.generate = AsyncMock(side_effect=_distinct_responses(3))
        await storage.save_llm_run(iterator._run)
        rows = [
            {'total_trades': 0, 'profit_factor': 0, 'passes_filters': 0, 'filter_failures': '["Trades 0 < 10"]'},
            {'total_trades': 10, 'profit_factor': 0.8, 'passes_filters': 0, 'filter_failures': '["Profit Factor 0.8 < 1"]'},
            {'total_trades': 10, 'profit_factor': 0.8, 'passes_filters': 0, 'filter_failures': '["Profit Factor 0.8 < 1"]'},
        ]
        iterator._eval_via_nautilus_subprocess = AsyncMock(side_effect=[({}, [], None, row) for row in rows])
        await _run(iterator)
        assert iterator._provider.generate.await_count == 3
        request = iterator._provider.generate.await_args_list[2].args[0]
        prompt = request.messages[-1].content
        assert 'zero trades: 1' in prompt
        assert 'PF<1: 1' in prompt
        assert 'loosen required conditions or use faster-triggering anchors' in prompt
        assert 'change the thesis/exits, not thresholds of the same idea' in prompt
    finally:
        await db.close()
