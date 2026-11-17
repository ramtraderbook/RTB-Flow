import json

from backend.generator.llm_designer.structured_adapter import GeneratorStructuredAdapter
from backend.generator.llm_designer.structured_contract import StrategyDraftV1, draft_to_existing_yaml_dict, dump_canonical_yaml


def test_valid_and_fenced_drafts_compile():
    data = {'name': 'demo', 'direction': 'LONG', 'primary_timeframe': '5m',
            'required_conditions': [{'module': 'general', 'indicator': 'x', 'operator': '==', 'value': True, 'description': 'x'}],
            'optional_min_required': 0, 'optional_conditions': [], 'exit_config': {'max_hold_seconds': 60, 'stop_loss': {'type': 'fixed_pct', 'value': 0.5}}}
    adapter = GeneratorStructuredAdapter({'general': [{'name': 'x'}]})
    expected = dump_canonical_yaml(draft_to_existing_yaml_dict(StrategyDraftV1.model_validate(data)))
    for content in (json.dumps(data), '```json\n' + json.dumps(data) + '\n```'):
        result = adapter.parse(content)
        assert result.success
        assert result.yaml_content == expected
    instructions = adapter.instructions()
    assert 'required_conditions' in instructions and '"x"' in instructions


def test_adapter_rejects_loader_normalization():
    data = {'name': 'demo', 'direction': 'LONG', 'primary_timeframe': '5m',
            'required_conditions': [{'module': 'general', 'indicator': 'x', 'operator': '==', 'value': True, 'description': 'x'}],
            'optional_min_required': 0, 'optional_conditions': [],
            'exit_config': {'stop_loss': {'type': 'fixed_pct', 'value': 0.5}, 'trailing': {'pct': 1.0}, 'trailing_pct': 2.0}}
    result = GeneratorStructuredAdapter({'general': ['x']}).parse(json.dumps(data))
    assert not result.success and result.kind == 'schema_error'
    assert 'normalization changed trailing_pct' in result.error


def test_rejects_indicators_outside_allowed_catalog():
    data = {'name': 'demo', 'direction': 'LONG', 'primary_timeframe': '5m',
            'required_conditions': [{'module': 'general', 'indicator': 'x', 'operator': '==', 'value': True, 'description': 'x'}],
            'optional_min_required': 0, 'optional_conditions': [],
            'exit_config': {'stop_loss': {'type': 'fixed_pct', 'value': 0.5}}}
    result = GeneratorStructuredAdapter({'general': ['y']}).parse(json.dumps(data))
    assert (result.kind, result.error) == ('schema_error', 'indicator_not_allowed: x')


def test_failure_classification_and_feedback():
    adapter = GeneratorStructuredAdapter({})
    for raw in ('', 'refused', '{"name":', '```python\nprint(1)\n```'):
        result = adapter.parse(raw)
        assert result.kind == 'parse_error'
        assert result.error
    result = adapter.parse('{}')
    assert result.kind == 'schema_error'
    assert 'name' in result.error and 'direction' in result.error


def test_parse_result_bridge():
    adapter = GeneratorStructuredAdapter({})
    invalid = adapter.to_parse_result('{}')
    assert not invalid.success and invalid.structured_failure_class == 'schema_error'
    assert invalid.error.startswith('schema_error: ') and 'name' in invalid.error
    invalid = adapter.to_parse_result('no json')
    assert not invalid.success and invalid.structured_failure_class == 'parse_error'
    assert invalid.error.startswith('parse_error: ')
    data = {'name': 'demo', 'direction': 'LONG', 'primary_timeframe': '5m',
            'required_conditions': [{'module': 'general', 'indicator': 'x', 'operator': '==', 'value': True, 'description': 'x'}],
            'optional_min_required': 0, 'optional_conditions': [], 'exit_config': {'max_hold_seconds': 60, 'stop_loss': {'type': 'fixed_pct', 'value': 0.5}}, 'audit': {'why': 'test'}}
    adapter.allowed_catalog = {'general': ['x']}
    result = adapter.to_parse_result(json.dumps(data))
    assert result.success and result.yaml_raw == result.yaml_content
    assert result.yaml_content == dump_canonical_yaml(draft_to_existing_yaml_dict(StrategyDraftV1.model_validate(data)))
    assert json.loads(result.audit_blob) == data['audit']
