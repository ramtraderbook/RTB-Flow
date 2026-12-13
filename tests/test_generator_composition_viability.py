from backend.generator.composition_viability import check_viability
from backend.generator.llm_designer.composition import CompositionRules


def test_catalog_viability_reports_each_rule_and_timeframe_keys():
    rules = CompositionRules.from_dict({'required_modules': ['technical', 'orderflow'],
        'required_indicator_patterns': ['macd_4h', 'missing_*'],
        'forbidden_indicator_patterns': ['macd_*', 'rsi_*']})
    catalog = {'technical': [{'name': 'macd_4h'}, {'name': 'rsi_5m'}], 'orderflow': []}
    problems = check_viability(rules, catalog)
    assert [(p['rule_type'], p['value']) for p in problems] == [
        ('required_modules', 'orderflow'), ('required_indicator_patterns', 'macd_4h'),
        ('required_indicator_patterns', 'missing_*'),
        ('required_modules', 'technical')]
    assert all(p['value'] in p['message_es'] for p in problems)


def test_required_pattern_fully_forbidden_but_partial_overlap_viable():
    rules = CompositionRules.from_dict({'required_indicator_patterns': ['rsi_*'],
                                        'forbidden_indicator_patterns': ['rsi_5m']})
    single = {'technical': [{'name': 'rsi_5m'}]}
    problems = check_viability(rules, single)
    assert [(p['rule_type'], p['value']) for p in problems] == [('required_indicator_patterns', 'rsi_*')]
    assert 'forbidden_indicator_patterns' in problems[0]['message_es']
    assert check_viability(rules, {'technical': single['technical'] + [{'name': 'rsi_15m'}]}) == []


def test_forbidden_patterns_cannot_empty_effective_catalog():
    rules = CompositionRules.from_dict({'forbidden_indicator_patterns': ['macd*', 'rsi*']})
    problems = check_viability(rules, {'technical': [{'name': 'macd_4h'}, {'name': 'rsi_5m'}]})
    assert any('macd*, rsi*' in p['message_es'] for p in problems)
    assert check_viability(rules, {'technical': [{'name': 'atr_5m'}]}) == []


def test_viable_and_absent_rules():
    catalog = {'technical': [{'name': 'macd_4h'}, {'name': 'rsi_5m'}]}
    assert check_viability(CompositionRules.from_dict({'required_modules': ['technical'],
        'required_indicator_patterns': ['macd_4h'], 'forbidden_indicator_patterns': ['rsi_*']}), catalog) == []
    assert check_viability(CompositionRules.from_dict(None), catalog) == []
