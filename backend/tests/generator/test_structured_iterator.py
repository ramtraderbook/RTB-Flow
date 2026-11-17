from unittest.mock import MagicMock

import pytest

from backend.tests.generator.test_hypothesis_planner_iterator import setup_iterator
from backend.generator.llm_designer.hypothesis_planner import PlannerResult


@pytest.mark.asyncio
async def test_off_preserves_request_and_parser(tmp_path):
    iterator, provider, _, _ = setup_iterator(False, 'off', PlannerResult())
    original = iterator._prompt_builder.build_request
    iterator._prompt_builder.build_request = MagicMock(wraps=original)
    iterator._parser.parse = MagicMock(wraps=iterator._parser.parse)
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    request = provider.generate.await_args.args[0]
    from backend.llm.base import ResponseFormat
    assert request.response_format == ResponseFormat.YAML_STRATEGY
    assert 'Return only one JSON object matching this schema' not in request.messages[-1].content
    iterator._parser.parse.assert_called_once_with('bad: [')
    assert result.outcome.value == 'fail_parse'


@pytest.mark.asyncio
@pytest.mark.parametrize('content,outcome,detail', [
    ('not json', 'fail_parse', 'parse_error'),
    ('{}', 'fail_validate', 'name'),
])
async def test_structured_failure_classified(tmp_path, content, outcome, detail):
    iterator, provider, _, storage = setup_iterator(False, 'off', PlannerResult())
    from backend.generator.features import GeneratorFeatures
    iterator._cfg.features = GeneratorFeatures(structured_strategy_draft_v1=True)
    iterator._cfg.semantic_repair_attempts = 0
    provider.generate.return_value.content = content
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome.value == outcome
    assert detail in result.error_msg
    assert 'Return only one JSON object matching this schema' in provider.generate.await_args.args[0].messages[-1].content
    assert 'structured_draft' in storage.save_rejected_strategy.await_args.kwargs['audit_blob']


def _valid_draft_json() -> tuple[str, str]:
    """Draft válido derivado de una estrategia de producción (solo lectura)."""
    from pathlib import Path

    import yaml

    from backend.generator.llm_designer.structured_contract import (
        draft_to_existing_yaml_dict, dump_canonical_yaml, existing_yaml_dict_to_draft,
    )
    source = sorted(Path('backend/signals/strategies').glob('*.yaml'))[0]
    draft = existing_yaml_dict_to_draft(yaml.safe_load(source.read_text(encoding='utf-8')))
    return draft.model_dump_json(), dump_canonical_yaml(draft_to_existing_yaml_dict(draft))


def _enable_structured(iterator):
    from backend.generator.features import GeneratorFeatures
    iterator._cfg.features = GeneratorFeatures(structured_strategy_draft_v1=True)


def _capture_requests(provider):
    """Snapshot de cada request al momento del call (el historial se muta después)."""
    import copy
    seen = []
    reply = provider.generate.return_value

    async def _generate(request):
        seen.append(copy.deepcopy(request))
        return reply

    provider.generate.side_effect = _generate
    return seen


@pytest.mark.asyncio
async def test_on_valid_draft_compiles_to_canonical_yaml_in_text_mode(tmp_path):
    from backend.llm.base import ResponseFormat
    off_iterator, off_provider, _, _ = setup_iterator(False, 'off', PlannerResult())
    off_seen = _capture_requests(off_provider)
    import random
    random.seed(1234)
    await off_iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    off_request = off_seen[0]

    iterator, provider, _, _ = setup_iterator(False, 'off', PlannerResult())
    _enable_structured(iterator)
    draft_json, compiled = _valid_draft_json()
    import json
    names = [c['indicator'] for group in ('required_conditions', 'optional_conditions') for c in json.loads(draft_json)[group]]
    iterator._structured_adapter().allowed_catalog = {'general': names}
    provider.generate.return_value.content = '```json\n' + draft_json + '\n```'
    seen = _capture_requests(provider)
    random.seed(1234)
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    request = seen[0]

    assert request.system_prompt.startswith(off_request.system_prompt)
    assert 'OUTPUT FORMAT OVERRIDE' in request.system_prompt
    assert iterator._ctx_manager.history[0].content == off_request.messages[-1].content
    assert request.response_format == ResponseFormat.TEXT
    # Solo el último mensaje USER recibe el contrato; system y el resto intactos.
    assert [m.content for m in request.messages[:-1]] == [m.content for m in off_request.messages[:-1]]
    assert request.messages[-1].content.startswith(off_request.messages[-1].content)
    assert 'Return only one JSON object matching this schema' in request.messages[-1].content
    assert result.yaml_raw == compiled
    audit = result._structured_draft_audit
    assert audit['metrics']['parse_success'] is True
    assert audit['metrics']['schema_success'] is True
    import hashlib
    assert audit['yaml_raw_sha256'] == hashlib.sha256(compiled.encode('utf-8')).hexdigest()


@pytest.mark.asyncio
@pytest.mark.parametrize('content', ['', '{"name": "x"', 'I cannot help with that.'])
async def test_truncated_empty_or_refusal_is_parse_error(tmp_path, content):
    iterator, provider, _, _ = setup_iterator(False, 'off', PlannerResult())
    _enable_structured(iterator)
    iterator._cfg.semantic_repair_attempts = 0
    provider.generate.return_value.content = content
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome.value == 'fail_parse'
    assert result.error_msg.startswith('parse_error: ')
    assert result._structured_draft_audit['metrics']['parse_success'] is False


def test_audit_blob_merges_structured_draft_and_caps_size():
    import json

    from backend.generator.llm_designer.iterator import StrategyIterator
    from backend.generator.llm_designer.models import IterationOutcome, IterationResult

    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE, audit_blob='{"hypothesis": "h"}')
    result._structured_draft_audit = {
        'schema_version': 1,
        'raw_response': StrategyIterator._cap_structured_text('x' * (40 * 1024)),
        'metrics': {'parse_success': False, 'schema_success': False, 'semantic_success': None, 'repair_attempts': 0},
    }
    audit = json.loads(StrategyIterator._iteration_audit_blob(result))
    assert audit['hypothesis'] == 'h'
    raw = audit['structured_draft']['raw_response']
    assert raw.endswith('[truncated]') and len(raw) == 32 * 1024 + len('[truncated]')


@pytest.mark.asyncio
async def test_truncation_has_structured_audit(tmp_path):
    iterator, provider, _, _ = setup_iterator(False, 'off', PlannerResult())
    _enable_structured(iterator)
    provider.generate.return_value.finish_reason = 'length'
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result._structured_draft_audit['attempts'][0]['failure_class'] == 'truncated'
    import hashlib
    assert result._structured_draft_audit['final_yaml_raw_sha256'] == hashlib.sha256(result.yaml_raw.encode()).hexdigest()


def test_retry_feedback_and_audit_are_sanitized():
    import json
    import hashlib
    from backend.generator.llm_designer.models import IterationOutcome, IterationResult
    iterator, _, _, _ = setup_iterator(False, 'off', PlannerResult())
    _enable_structured(iterator)
    retry = iterator._prompt_builder.build_semantic_retry_request([], [], 1)
    transformed = iterator._structured_request(retry, iterator._structured_adapter())
    assert 'Output ONLY valid YAML' not in transformed.messages[-1].content
    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE, yaml_raw='kept', audit_blob=json.dumps({str(i): 'api_key=abcdef' + 'x' * 3000 for i in range(20)}))
    from types import SimpleNamespace
    failed = SimpleNamespace(success=False, structured_failure_class='parse_error', structured_draft=None, yaml_raw='')
    iterator._record_structured_draft(result, 'Bearer abcdef sk-secretvalue', failed)
    iterator._record_structured_draft(result, 'bad', failed, repair_attempts=1)
    blob = json.loads(iterator._iteration_audit_blob(result))
    assert len(blob['structured_draft']['attempts']) == 2
    assert blob['structured_draft']['final_yaml_raw_sha256'] == hashlib.sha256(b'kept').hexdigest()
    assert len([k for k in blob if k != 'structured_draft']) <= 16
    assert 'abcdef' not in json.dumps(blob) and 'sk-secretvalue' not in json.dumps(blob)


@pytest.mark.asyncio
async def test_failed_semantic_retry_preserves_original_yaml_and_attempts(tmp_path, monkeypatch):
    import hashlib
    import json
    from types import SimpleNamespace
    iterator, provider, _, storage = setup_iterator(False, 'off', PlannerResult())
    _enable_structured(iterator)
    draft_json, compiled = _valid_draft_json()
    names = [c['indicator'] for group in ('required_conditions', 'optional_conditions') for c in json.loads(draft_json)[group]]
    iterator._structured_adapter().allowed_catalog = {'general': names}
    provider.generate.side_effect = [SimpleNamespace(content=draft_json, reasoning='', latency_ms=1, finish_reason='', usage=provider.generate.return_value.usage),
                                     SimpleNamespace(content='broken', reasoning='', latency_ms=1, finish_reason='', usage=provider.generate.return_value.usage)]
    import backend.generator.llm_designer.iterator as module
    issue = SimpleNamespace(rule_id='R02', message='bad', offending_indicators=[], details={})
    monkeypatch.setattr(module, 'validate_strategy_for_archetype', lambda **kwargs: SimpleNamespace(is_valid=False, errors=[issue]))
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    audit = result._structured_draft_audit
    assert result.yaml_raw == compiled
    assert [a['failure_class'] for a in audit['attempts']] == [None, 'parse_error']
    assert audit['final_yaml_raw_sha256'] == hashlib.sha256(result.yaml_raw.encode()).hexdigest()
    assert 'Return only one JSON object matching this schema' not in iterator._ctx_manager.history[-2].content
    assert storage.save_rejected_strategy.await_count == 1


def test_audit_blob_unchanged_when_flag_off():
    from backend.generator.llm_designer.iterator import StrategyIterator
    from backend.generator.llm_designer.models import IterationOutcome, IterationResult

    result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE, audit_blob='{"a": 1}')
    assert StrategyIterator._iteration_audit_blob(result) == '{"a": 1}'
