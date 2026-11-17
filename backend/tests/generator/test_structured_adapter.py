import json

from backend.generator.llm_designer.structured_adapter import GeneratorStructuredAdapter
from backend.generator.llm_designer.structured_contract import StrategyDraftV1, draft_to_existing_yaml_dict, dump_canonical_yaml


def test_valid_and_fenced_drafts_compile():
    data = {'name': 'demo', 'direction': 'LONG', 'primary_timeframe': '5m',
            'required_conditions': [{'module': 'general', 'indicator': 'x', 'operator': '==', 'value': True, 'description': 'x'}],
            'optional_min_required': 0, 'optional_conditions': [], 'exit_config': {}}
    adapter = GeneratorStructuredAdapter({'general': [{'name': 'x'}]})
    expected = dump_canonical_yaml(draft_to_existing_yaml_dict(StrategyDraftV1.model_validate(data)))
    for content in (json.dumps(data), '```json\n' + json.dumps(data) + '\n```'):
        result = adapter.parse(content)
        assert result.success
        assert result.yaml_content == expected
    instructions = adapter.instructions()
    assert 'required_conditions' in instructions and '"x"' in instructions


def test_failure_classification_and_feedback():
    adapter = GeneratorStructuredAdapter({})
    for raw in ('', 'refused', '{"name":', '```python\nprint(1)\n```'):
        result = adapter.parse(raw)
        assert result.kind == 'parse_error'
        assert result.error
    result = adapter.parse('{}')
    assert result.kind == 'schema_error'
    assert 'name' in result.error and 'direction' in result.error
