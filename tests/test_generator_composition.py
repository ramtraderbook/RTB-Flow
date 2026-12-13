import pytest

from backend.generator.llm_designer.composition import CompositionRules, evaluate_composition, render_feedback_es


def rules(**kwargs):
    return CompositionRules.from_dict(kwargs)


def test_overwritten_required_description_does_not_satisfy_composition():
    strategy = {'required_conditions': [
        {'description': 'same', 'module': 'technical', 'indicator': 'rsi'},
        {'description': 'same', 'module': 'orderflow', 'indicator': 'delta'},
    ]}
    result = evaluate_composition(strategy, rules(required_modules=['technical', 'orderflow'],
                                                   required_indicator_patterns=['rsi*']))
    assert [(v['rule_type'], v['value']) for v in result] == [
        ('required_modules', 'technical'), ('required_indicator_patterns', 'rsi*')]


def test_required_module_rule_counts_matching_optionals_together():
    r = rules(required_modules=['technical'])
    tech = {'module': 'technical', 'indicator': 'rsi'}
    flow = {'module': 'orderflow', 'indicator': 'delta'}
    def strategy(n, conditions):
        return {'optional_conditions': {'min_required': n, 'conditions': conditions}}
    assert [v['value'] for v in evaluate_composition(strategy(1, [tech, flow]), r)] == ['technical']
    assert evaluate_composition(strategy(2, [tech, flow]), r) == []
    assert evaluate_composition(strategy(2, [tech, tech, flow]), r) == []
    assert evaluate_composition({'required_conditions': [tech]}, r) == []


def test_patterns_use_resolved_timeframe_and_forbidden_checks_optionals():
    r = rules(required_indicator_patterns=['rsi_4h'], forbidden_indicator_patterns=['vwap*'])
    strategy = {'required_conditions': [{'indicator': 'rsi', 'timeframe': '4h'}],
                'optional_conditions': {'min_required': 0, 'conditions': [{'indicator': 'vwap', 'timeframe': '1h'}]}}
    violations = evaluate_composition(strategy, r)
    assert [(v['rule_type'], v['value']) for v in violations] == [('forbidden_indicator_patterns', 'vwap*')]
    assert evaluate_composition({'required_conditions': [{'indicator': 'RSI', 'timeframe': '4h'}]}, r)[0]['value'] == 'rsi_4h'


def test_malformed_structure_fails_every_rule_and_feedback_is_deterministic():
    r = rules(required_modules=['technical'], required_indicator_patterns=['rsi*'], forbidden_indicator_patterns=['vwap*'])
    for strategy in (None, {'optional_conditions': {'min_required': 2, 'conditions': [{}]}}, {'required_conditions': 'bad'}):
        violations = evaluate_composition(strategy, r)
        assert [(v['rule_type'], v['value']) for v in violations] == [('required_modules', 'technical'), ('required_indicator_patterns', 'rsi*'), ('forbidden_indicator_patterns', 'vwap*')]
        text = render_feedback_es(violations)
        assert all(v['value'] in text for v in violations)
        assert 'un opcional sólo cuenta si min_required obliga a usarlo' in text
        assert text == render_feedback_es(evaluate_composition(strategy, r))


def test_feedback_lists_sorted_exposed_keys_and_offending_conditions():
    strategy = {'required_conditions': [{'indicator': 'vwap', 'timeframe': '1h'}],
                'optional_conditions': {'min_required': 0, 'conditions': [{'indicator': 'vwap_5m'}]}}
    violations = evaluate_composition(strategy, rules(required_modules=['technical'],
        required_indicator_patterns=['rsi_*', 'missing_*'], forbidden_indicator_patterns=['vwap*']))
    catalog = {'technical': [{'name': f'rsi_{i}'} for i in range(7)]}
    text = render_feedback_es(violations, catalog, ['rsi_6', 'rsi_4', 'rsi_3', 'rsi_2', 'rsi_1', 'rsi_0'])
    assert 'rsi_0, rsi_1, rsi_2, rsi_3, rsi_4' in text
    assert 'rsi_6' not in text
    assert 'sin claves compatibles' in text
    assert 'vwap_1h' in text and 'vwap_5m' in text
    assert 'rsi_0' in render_feedback_es(violations, catalog, [])


@pytest.mark.parametrize('value, name', [
    ({'unknown': []}, 'unknown'),
    ({'required_modules': 'technical'}, 'required_modules'),
    ({'required_modules': [' ']}, 'required_modules'),
    ({'required_indicator_patterns': ['']}, 'required_indicator_patterns'),
    ({'forbidden_indicator_patterns': [3]}, 'forbidden_indicator_patterns'),
    ({'required_modules': ['technical', 'technical']}, 'required_modules'),
    ({'required_indicator_patterns': ['rsi*'], 'forbidden_indicator_patterns': ['rsi*']}, 'rsi*'),
])
def test_invalid_rules_raise_spanish_value_error_naming_rule(value, name):
    with pytest.raises(ValueError, match=name):
        CompositionRules.from_dict(value)


def test_defaults_and_immutable_rules():
    r = rules()
    assert evaluate_composition({}, r) == []
    assert render_feedback_es([]) == ''
    with pytest.raises((AttributeError, TypeError)):
        r.required_modules = ('technical',)


def test_trimmed_rules_and_duplicates():
    assert rules(forbidden_indicator_patterns=[' *vwap* ']).forbidden_indicator_patterns == ('*vwap*',)
    with pytest.raises(ValueError, match='duplicadas'):
        rules(required_modules=['technical', ' technical '])


@pytest.mark.parametrize('block', ['exit_conditions', 'stop_loss', 'take_profit', 'take_profit_2', 'nested_stop_loss', 'nested_take_profit', 'nested_take_profit_2'])
def test_forbidden_exit_references(block):
    ref = {'indicator': 'vwap_4h', 'timeframe': '4h'}
    if block == 'exit_conditions':
        strategy = {block: [ref]}
    elif block.startswith('nested_'):
        strategy = {'exit_config': {block.removeprefix('nested_'): ref}}
    else:
        strategy = {block: ref}
    resolved = 'vwap_4h_4h' if block == 'exit_conditions' else 'vwap_4h'
    violations = evaluate_composition(strategy, rules(forbidden_indicator_patterns=[resolved]))
    assert violations[0]['offending_keys'] == [resolved]
    assert evaluate_composition(strategy, rules(required_indicator_patterns=['vwap*']))


def test_dot_notation_resolves_base_before_timeframe():
    strategy = {'exit_conditions': [{'indicator': 'vwap.signal', 'timeframe': '4h'}]}
    assert evaluate_composition(strategy, rules(forbidden_indicator_patterns=['vwap_4h']))[0]['offending_keys'] == ['vwap_4h']
    assert evaluate_composition({'required_conditions': [{'indicator': 'vwap.signal', 'timeframe': '4h'}]}, rules(required_indicator_patterns=['vwap_4h'])) == []


def test_null_timeframe_resolves_like_evaluator():
    strategy = {'required_conditions': [{'indicator': 'rsi_4h', 'timeframe': None}]}
    assert evaluate_composition(strategy, rules(required_indicator_patterns=['rsi_4h'])) == []
    assert evaluate_composition(strategy, rules(forbidden_indicator_patterns=['rsi_4h']))
