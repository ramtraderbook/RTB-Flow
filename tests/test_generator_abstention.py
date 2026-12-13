"""Abstention is distinct from a malformed strategy response."""
from unittest.mock import AsyncMock

import pytest

from backend.generator.rejection_funnel import build_rejection_funnel
from backend.generator.storage import GeneratorStorage
from backend.llm.base import LLMResponse, LLMUsage
from backend.storage.database import Database
from test_generator_rejection_loop import _make_iterator, _prepare, _run


@pytest.mark.asyncio
@pytest.mark.parametrize('content', ['', ' \n ', '  ---\n'])
@pytest.mark.parametrize('exploration', [False, True])
async def test_abstention_stops_with_feedback_and_retains_cost(tmp_path, monkeypatch, content, exploration):
    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')
    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path / 'logs'))
    db = Database(str(tmp_path / 'generator.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 4, exploration)
        response = LLMResponse(content=content, model='mock', provider='mock',
                               usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15,
                                              estimated_cost_usd=0.01),
                               finish_reason='stop', raw_response={})
        iterator._provider.generate = AsyncMock(return_value=response)
        del iterator._persist_iteration
        del iterator._persist_rejected
        await storage.save_llm_run(iterator._run)
        summary = await _run(iterator)
        assert iterator._provider.generate.await_count == 2
        assert summary.stop_reason.value == 'repeated_abstention'
        assert summary.total_cost_usd == pytest.approx(0.02)
        rows = await storage.get_run_iterations(iterator._run.run_id)
        assert [row['rejection_layer'] for row in rows] == ['abstention', 'abstention']
        funnel = build_rejection_funnel(rows)
        assert funnel['by_rejection_layer'] == {'abstention': 2}
        assert next(stage for stage in funnel['stages'] if stage['stage'] == 'abstention')['rejected'] == 2
        assert next(stage for stage in funnel['stages'] if stage['stage'] == 'parse')['rejected'] == 0
        assert (await storage.get_run_detail(iterator._run.run_id))['stop_reason'] == 'repeated_abstention'
        prompt = iterator._provider.generate.await_args_list[1].args[0].messages[-1].content
        assert 'ALLOWED INDICATORS' in prompt
        assert 'abstain' in prompt.lower()
        assert 'falsifiable' in prompt.lower()
        assert 'thesis' in prompt.lower()
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('exploration', [False, True])
async def test_resume_preserves_abstention_streak(tmp_path, monkeypatch, exploration):
    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')
    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path / 'logs'))
    db = Database(str(tmp_path / 'resume.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 4, exploration)
        del iterator._persist_iteration
        del iterator._persist_rejected
        await storage.save_llm_run(iterator._run)
        await storage.save_rejected_strategy(iterator._run.run_id, 1, 'iter_1', '---',
                                             'abstention', 'abstained', 'fail_parse', cost_usd=0.01)
        iterator._provider.generate = AsyncMock(return_value=LLMResponse(
            content='---', model='mock', provider='mock',
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15,
                           estimated_cost_usd=0.01), finish_reason='stop', raw_response={}))
        summary = await _run(iterator)
        assert iterator._provider.generate.await_count == 1
        assert 'falsifiable' in iterator._provider.generate.await_args.args[0].messages[-1].content
        assert summary.stop_reason.value == 'repeated_abstention'
        assert summary.total_cost_usd == pytest.approx(0.02)
        assert [row['rejection_layer'] for row in await storage.get_run_iterations(iterator._run.run_id)] == ['abstention', 'abstention']
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('exploration', [False, True])
async def test_non_abstention_parse_failure_resets_streak(tmp_path, monkeypatch, exploration):
    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')
    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path / 'logs'))
    db = Database(str(tmp_path / 'reset.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 4, exploration)
        del iterator._persist_iteration
        del iterator._persist_rejected
        def response(content):
            return LLMResponse(content=content, model='mock', provider='mock',
                               usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15,
                                              estimated_cost_usd=0.01), finish_reason='stop', raw_response={})
        iterator._provider.generate = AsyncMock(side_effect=[response('---'), response('not yaml'),
                                                            response('---'), response('---')])
        await storage.save_llm_run(iterator._run)
        summary = await _run(iterator)
        rows = await storage.get_run_iterations(iterator._run.run_id)
        assert iterator._provider.generate.await_count == 4
        assert [row['rejection_layer'] for row in rows] == ['abstention', 'parse', 'abstention', 'abstention']
        assert all(row['outcome'] == 'fail_parse' for row in rows)
        assert summary.stop_reason.value == 'repeated_abstention'
        assert summary.total_cost_usd == pytest.approx(0.04)
        assert build_rejection_funnel(rows)['by_rejection_layer'] == {'abstention': 3, 'parse': 1}
    finally:
        await db.close()
