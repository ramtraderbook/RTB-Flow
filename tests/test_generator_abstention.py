"""Abstention is distinct from a malformed strategy response."""
from unittest.mock import AsyncMock, patch

import pytest

from backend.generator.rejection_funnel import build_rejection_funnel
from backend.generator.storage import GeneratorStorage
from backend.llm.base import LLMResponse, LLMUsage
from backend.storage.database import Database
from test_generator_rejection_loop import _make_iterator, _prepare, _run, _response
from backend.signals.semantic_validator import SemanticValidationResult, SemanticIssue, Severity


@pytest.mark.asyncio
@pytest.mark.parametrize('exploration', [False, True])
@pytest.mark.parametrize('content', ['---', ' \n '])
async def test_repair_abstention_then_generation_abstention(tmp_path, monkeypatch, exploration, content):
    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path / 'logs'))
    db = Database(str(tmp_path / 'repair.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 4, exploration)
        del iterator._run_semantic_validation_with_retry
        del iterator._persist_iteration
        del iterator._persist_rejected
        iterator._cfg.semantic_repair_attempts = 1
        def response(text):
            return LLMResponse(content=text, model='mock', provider='mock',
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_usd=0.01),
                finish_reason='stop', raw_response={})
        initial = _response()
        initial.usage.estimated_cost_usd = 0.01
        iterator._provider.generate = AsyncMock(side_effect=[initial, response(content), response('---')])
        await storage.save_llm_run(iterator._run)
        invalid = SemanticValidationResult(is_valid=False, issues=[SemanticIssue(
            rule_id='R03', message='invalid thesis', offending_indicators=[], severity=Severity.ERROR)])
        with patch('backend.generator.llm_designer.iterator.validate_strategy_for_archetype', return_value=invalid):
            summary = await _run(iterator)
        rows = await storage.get_run_iterations(iterator._run.run_id)
        assert [row['rejection_layer'] for row in rows] == ['abstention', 'abstention']
        assert iterator._provider.generate.await_count == 3
        assert summary.stop_reason.value == 'repeated_abstention'
        assert summary.total_cost_usd == pytest.approx(0.03)
        assert 'falsifiable' in iterator._provider.generate.await_args.args[0].messages[-1].content
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('exploration', [False, True])
async def test_resume_after_repair_abstention_resets_previous_streak(tmp_path, monkeypatch, exploration):
    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path / 'logs'))
    db = Database(str(tmp_path / 'resume_repair.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 2, exploration)
        del iterator._run_semantic_validation_with_retry
        del iterator._persist_iteration
        del iterator._persist_rejected
        iterator._cfg.semantic_repair_attempts = 1
        def response(text):
            return LLMResponse(content=text, model='mock', provider='mock',
                usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15, estimated_cost_usd=0.01),
                finish_reason='stop', raw_response={})
        initial = _response()
        initial.usage.estimated_cost_usd = 0.01
        iterator._provider.generate = AsyncMock(side_effect=[response('---'), initial, response('---')])
        await storage.save_llm_run(iterator._run)
        invalid = SemanticValidationResult(is_valid=False, issues=[SemanticIssue(
            rule_id='R03', message='invalid thesis', offending_indicators=[], severity=Severity.ERROR)])
        with patch('backend.generator.llm_designer.iterator.validate_strategy_for_archetype', return_value=invalid):
            first = await _run(iterator)
        assert first.stop_reason.value == 'max_iterations'
        assert iterator._provider.generate.await_count == 3
        assert [row['rejection_layer'] for row in await storage.get_run_iterations(iterator._run.run_id)] == ['abstention', 'abstention']
        resumed = _make_iterator(use_nautilus=True)
        _prepare(resumed, storage, 3, exploration)
        del resumed._persist_iteration
        del resumed._persist_rejected
        resumed._provider.generate = AsyncMock(return_value=response('---'))
        result = await _run(resumed)
        assert resumed._provider.generate.await_count == 1
        assert result.stop_reason.value == 'repeated_abstention'
        assert result.total_cost_usd == pytest.approx(0.04)
        assert [row['rejection_layer'] for row in await storage.get_run_iterations(resumed._run.run_id)] == ['abstention', 'abstention', 'abstention']
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('exploration', [False, True])
@pytest.mark.parametrize('reason,tokens', [('length', 5), ('max_tokens', 5), ('stop', 8192)])
async def test_truncation_resets_abstention_streak(tmp_path, monkeypatch, exploration, reason, tokens):
    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path / 'logs'))
    db = Database(str(tmp_path / 'truncated.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        iterator = _make_iterator(use_nautilus=True)
        _prepare(iterator, storage, 4, exploration)
        iterator._cfg.max_tokens = 8192
        del iterator._persist_iteration
        del iterator._persist_rejected
        def response(text, finish='stop', count=5):
            return LLMResponse(content=text, model='mock', provider='mock',
                usage=LLMUsage(prompt_tokens=10, completion_tokens=count, total_tokens=count + 10, estimated_cost_usd=0.01),
                finish_reason=finish, raw_response={})
        iterator._provider.generate = AsyncMock(side_effect=[response('---'), response('', reason, tokens),
                                                               response('---'), response('---')])
        await storage.save_llm_run(iterator._run)
        summary = await _run(iterator)
        rows = await storage.get_run_iterations(iterator._run.run_id)
        assert [row['rejection_layer'] for row in rows] == ['abstention', 'parse', 'abstention', 'abstention']
        assert iterator._provider.generate.await_count == 4
        assert summary.stop_reason.value == 'repeated_abstention'
        assert summary.total_cost_usd == pytest.approx(0.04)
        assert 'YAML más corto' in rows[1]['rejection_details']['summary']
    finally:
        await db.close()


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
