import asyncio
import gzip
import json
import logging
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from conftest import configure_prompt_builder_stub

from backend.generator.llm_designer.transcript import (
    append_transcript,
    read_transcript,
    variable_messages,
)
from backend.llm.base import LLMMessage, LLMRole


def test_append_and_read_gzip_jsonl_and_filter(tmp_path):
    first = {"iteration": 1, "phase": "designer", "response": "hola"}
    second = {"iteration": 2, "phase": "planner", "response": "mundo"}
    append_transcript(tmp_path, "llm_123", first)
    append_transcript(tmp_path, "llm_123", second)
    path = tmp_path / "llm_transcripts" / "llm_123.jsonl.gz"
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        assert [json.loads(line) for line in stream] == [first, second]
    assert read_transcript(tmp_path, "llm_123") == [first, second]
    assert read_transcript(tmp_path, "llm_123", iteration=2) == [second]


def test_variable_messages_remove_system_and_catalog_blocks():
    messages = [
        LLMMessage(LLMRole.SYSTEM, "system secret"),
        LLMMessage(LLMRole.USER, 'brief\nAllowed catalog: {"key": "catalog secret"}\nEnabled archetypes: ["a"]\nDirection: LONG\nValidation feedback: []'),
        LLMMessage(LLMRole.ASSISTANT, "answer"),
        LLMMessage(LLMRole.USER, "next\n<CATALOG>catalog secret</CATALOG>\nfeedback"),
    ]
    result = variable_messages(messages, "system secret", [("<CATALOG>", "</CATALOG>")])
    assert result == [
        {"role": "user", "content": 'brief\nEnabled archetypes: ["a"]\nDirection: LONG\nValidation feedback: []'},
        {"role": "assistant", "content": "answer"},
        {"role": "user", "content": "next\n\nfeedback"},
    ]


def test_oversized_fields_are_truncated_including_nested_messages(tmp_path):
    append_transcript(tmp_path, "llm_123", {"iteration": 1, "response": "é" * 70000, "messages": [{"role": "user", "content": "x" * 70000}]})
    result = read_transcript(tmp_path, "llm_123")[0]
    for value in (result["response"], result["messages"][0]["content"]):
        assert len(value.encode("utf-8")) <= 65536
        assert value.endswith("[truncated]")


def test_write_failure_is_fail_soft_and_warns_once(tmp_path, caplog, monkeypatch):
    import backend.generator.llm_designer.transcript as transcript
    monkeypatch.setattr(transcript, '_warned_write_failure', False)
    root = tmp_path / "not_a_directory"
    root.write_text("file", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert append_transcript(root, "llm_123", {"iteration": 1}) is None
    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == logging.WARNING


@pytest.mark.parametrize("run_id", ["../x", "/absolute", "a/b", r"a\b", "..", "", "C:foo"])
def test_invalid_run_id_rejected(tmp_path, run_id):
    with pytest.raises(ValueError):
        append_transcript(tmp_path, run_id, {})
    with pytest.raises(ValueError):
        read_transcript(tmp_path, run_id)


def test_retention_keeps_recent_files_and_newest_200(tmp_path):
    from backend.generator.llm_designer.transcript import prune_transcripts
    folder = tmp_path / 'llm_transcripts'
    folder.mkdir()
    now = time.time()
    for i in range(205):
        path = folder / f'old_{i}.jsonl.gz'
        path.touch()
        os.utime(path, (now - 100 * 86400 - i, now - 100 * 86400 - i))
    recent = folder / 'recent.jsonl.gz'
    recent.touch()
    untouched = folder / 'other.txt'
    untouched.touch()
    prune_transcripts(tmp_path)
    assert recent.exists() and untouched.exists()
    assert len(list(folder.glob('*.jsonl.gz'))) == 200
    assert not (folder / 'old_204.jsonl.gz').exists()
    assert (folder / 'old_0.jsonl.gz').exists()


def test_retention_keeps_all_recent_even_when_over_200(tmp_path):
    from backend.generator.llm_designer.transcript import prune_transcripts
    folder = tmp_path / 'llm_transcripts'
    folder.mkdir()
    for i in range(201):
        (folder / f'recent_{i}.jsonl.gz').touch()
    prune_transcripts(tmp_path)
    assert len(list(folder.glob('*.jsonl.gz'))) == 201


def test_retention_failure_is_nonfatal(tmp_path, caplog):
    from backend.generator.llm_designer.transcript import prune_transcripts
    invalid = tmp_path / 'file'
    invalid.write_text('file', encoding='utf-8')
    with caplog.at_level(logging.WARNING):
        prune_transcripts(invalid)
    assert any('retention' in record.message.lower() for record in caplog.records)


def test_transcript_api_filters_and_rejects_bad_ids(monkeypatch, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.api.generator_routes import router
    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path))
    append_transcript(tmp_path, 'llm_api', {'iteration': 1, 'response': 'one'})
    append_transcript(tmp_path, 'llm_api', {'iteration': 2, 'response': 'two'})
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    assert client.get('/api/generator/llm/runs/llm_api/transcript').json() == [
        {'iteration': 1, 'response': 'one'}, {'iteration': 2, 'response': 'two'}]
    assert client.get('/api/generator/llm/runs/llm_api/transcript?iteration=2').json() == [
        {'iteration': 2, 'response': 'two'}]
    assert client.get('/api/generator/llm/runs/missing/transcript').status_code == 404
    assert client.get('/api/generator/llm/runs/..%5cx/transcript').status_code == 400
    assert client.get('/api/generator/llm/runs/..%2fx/transcript').status_code in (400, 404)


def _two_iteration_run(monkeypatch, root):
    from backend.generator.llm_designer import iterator as it
    from backend.generator.llm_designer.models import DesignerConfig
    from backend.generator.models import LLMRunConfig
    from backend.llm.base import LLMRequest, LLMResponse, LLMUsage

    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(root))
    request = LLMRequest(system_prompt='private system text', model='gpt-6.1-sol', max_tokens=100,
                         messages=[LLMMessage(LLMRole.USER, 'brief\n## ALLOWED INDICATORS — SOLO USA ESTOS, cualquier otro será rechazado\nprivate catalog text\n## Cómo usar los indicadores — REGLA ÚNICA\nfeedback')])

    class Provider:
        provider_name = 'openai'
        default_model = 'gpt-6.1-sol'
        def count_tokens(self, text, model=None):
            return 1
        async def generate(self, request):
            return LLMResponse(content='invalid', provider=self.provider_name, model=self.default_model,
                               usage=LLMUsage.from_counts(10, 5, 0.001))

    builder = SimpleNamespace(strategy_brief_context='', current_archetype='momentum_continuation',
                              build_request=lambda **kwargs: request)
    monkeypatch.setattr(it, 'PromptBuilder', lambda *args, **kwargs: configure_prompt_builder_stub(builder))
    loop = it.StrategyIterator(LLMRunConfig(run_id='llm_hook_test', max_iterations=2,
                                           date_from='2025-02-01', date_to='2025-02-03'),
                               DesignerConfig(provider='openai', model='gpt-6.1-sol', max_budget_usd=1),
                               AsyncMock(), Provider())
    loop._persist_nearmiss_to_memory = Mock()
    return asyncio.run(loop.run())


def test_retention_runs_once_at_start(monkeypatch, tmp_path):
    import backend.generator.llm_designer.transcript as transcript
    prune = Mock()
    monkeypatch.setattr(transcript, 'prune_transcripts', prune)
    summary = _two_iteration_run(monkeypatch, tmp_path)
    assert summary.total_iterations == 2
    prune.assert_called_once_with(str(tmp_path))


def test_two_iteration_run_transcribes_outer_designer_calls(monkeypatch, tmp_path):
    summary = _two_iteration_run(monkeypatch, tmp_path)
    assert summary.total_iterations == 2
    assert summary.total_cost_usd == pytest.approx(0.002)
    records = read_transcript(tmp_path, 'llm_hook_test')
    assert [(r['iteration'], r['phase']) for r in records] == [(1, 'designer'), (2, 'designer')]
    assert all(r['tokens_in'] == 10 and r['tokens_out'] == 5 and r['cost'] == 0.001 for r in records)
    assert all(r['response'] == 'invalid' and r['outcome'] == 'success' for r in records)
    assert 'private system text' not in json.dumps(records)
    assert 'private catalog text' not in json.dumps(records)
    assert all(len(r['request_sha256']) == 64 and len(r['system_prompt_sha256']) == 64 for r in records)


def test_planner_repair_and_critic_outer_calls(monkeypatch, tmp_path):
    from backend.generator.llm_designer import iterator as it
    from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome, IterationResult
    from backend.generator.models import LLMRunConfig
    from backend.llm.base import LLMRequest, LLMResponse, LLMUsage

    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path))
    class Provider:
        provider_name = 'openai'
        default_model = 'gpt-6.1-sol'
        async def generate(self, request):
            if request.metadata.get('purpose') == 'llm_critic':
                content = '{"issues": []}'
            elif request.messages[-1].content == 'fail':
                raise ValueError('private exception')
            else:
                content = 'reply'
            return LLMResponse(content=content, provider=self.provider_name, model=self.default_model,
                               usage=LLMUsage.from_counts(3, 2, 0.01))
    provider = Provider()
    loop = it.StrategyIterator.__new__(it.StrategyIterator)
    loop._run = LLMRunConfig(run_id='llm_phases')
    loop._cfg = DesignerConfig(provider='openai', model=provider.default_model, max_budget_usd=1)
    loop._provider = provider
    loop._total_cost = 0
    loop._switch_credit_provider = AsyncMock(return_value=False)
    monkeypatch.setattr('backend.generator.nautilus_indicator_gate.find_unsupported_nautilus_indicators', lambda value: [])

    async def exercise():
        planner = LLMRequest(system_prompt='planner secret', messages=[LLMMessage(LLMRole.USER, 'brief\nAllowed catalog: {"x":"planner catalog"}\nEnabled archetypes: []')])
        repair = LLMRequest(system_prompt='repair secret', messages=[LLMMessage(LLMRole.USER, 'repair feedback')])
        await loop._generate_with_credit_fallback(planner, 1, phase='planner')
        await loop._generate_with_credit_fallback(repair, 1, phase='repair')
        result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE)
        result._critic_issues = []
        await loop._apply_llm_critic(result, None, {}, 1)
        with pytest.raises(ValueError):
            await loop._generate_with_credit_fallback(LLMRequest(messages=[LLMMessage(LLMRole.USER, 'fail')]), 2, phase='designer')
        return result
    result = asyncio.run(exercise())
    assert result.cost_usd == 0.01
    records = read_transcript(tmp_path, 'llm_phases')
    assert [r['phase'] for r in records] == ['planner', 'repair', 'critic', 'designer']
    assert records[-1]['outcome'] == 'error' and records[-1]['error_class'] == 'ValueError'
    assert 'private exception' not in json.dumps(records)
    assert 'planner secret' not in json.dumps(records) and 'planner catalog' not in json.dumps(records)


def test_bad_transcript_directory_does_not_change_run(monkeypatch, tmp_path):
    import backend.generator.llm_designer.transcript as transcript
    with monkeypatch.context() as baseline:
        baseline.setattr(transcript, 'append_transcript', lambda *args: None)
        expected = _two_iteration_run(baseline, tmp_path / 'unused')
    invalid = tmp_path / 'invalid'
    invalid.write_text('file', encoding='utf-8')
    actual = _two_iteration_run(monkeypatch, invalid)
    assert actual.stop_reason == expected.stop_reason
    assert actual.total_iterations == expected.total_iterations == 2
    assert actual.total_cost_usd == expected.total_cost_usd == pytest.approx(0.002)
    assert actual.total_prompt_tokens == expected.total_prompt_tokens
    assert actual.total_completion_tokens == expected.total_completion_tokens
