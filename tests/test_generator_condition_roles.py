from backend.generator.llm_designer.condition_roles import effectively_required_conditions


def test_effective_conditions_and_boundaries():
    a, b, c = ({'indicator': x} for x in ('a', 'b', 'c'))
    assert effectively_required_conditions({'required_conditions': [a], 'optional_conditions': {'min_required': 1, 'conditions': [b, c]}}) == [a]
    assert effectively_required_conditions({'required_conditions': [a], 'optional_conditions': {'min_required': 2, 'conditions': [b, c]}}) == [a, b, c]
    assert effectively_required_conditions({'optional_conditions': {'min_required': 0, 'conditions': [b]}}) == []


def test_malformed_input_is_safe():
    for value in (None, [], {'required_conditions': 'oops'}, {'optional_conditions': {'min_required': 3, 'conditions': [{}]}}, {'optional_conditions': {'min_required': True, 'conditions': [{}]}}):
        assert effectively_required_conditions(value) is None
