import pytest
import yaml

from backend.generator.llm_designer.composition import CompositionRules, evaluate_composition
from backend.generator.nautilus_indicator_gate import find_unsupported_nautilus_indicators
from backend.signals.strategy_loader import load_strategies
from backend.signals.strategy_validator import validate_strategy_dict


@pytest.mark.parametrize('placement', ['stop_loss', 'nested_stop_loss', 'take_profit', 'take_profit_2'])
@pytest.mark.parametrize('key,tf,limit', [
    ('macd_1D', '1D', None),
    ('changepoint_prob_4h', '4h', 21),
    ('vwap_session_position', '4h', None),
])
def test_exit_key_matches_loader_and_guards(tmp_path, placement, key, tf, limit):
    module = 'general' if key.startswith('vwap') else 'technical'
    block = {'type': 'below_indicator' if 'stop_loss' in placement else 'indicator_level',
             'module': module, 'indicator': key, 'timeframe': tf}
    strategy = {'name': 'key_fidelity', 'direction': 'LONG', 'description': 'fixture',
                'required_conditions': [{'module': 'general', 'indicator': 'price',
                                         'operator': '>', 'value': 0, 'description': 'fixture'}],
                'exit_config': {'tp1_rr': 2}}
    field = placement.removeprefix('nested_')
    if placement.startswith('nested_'):
        strategy['exit_config'][field] = block
    else:
        strategy[field] = block
    assert validate_strategy_dict(strategy) == []
    raw = yaml.safe_dump(strategy)
    (tmp_path / 'strategy.yaml').write_text(raw, encoding='utf-8')
    assert getattr(load_strategies(str(tmp_path))['key_fidelity'], field).indicator == key
    expected = [] if module == 'general' else [f'{module}.{key}']
    assert find_unsupported_nautilus_indicators(raw, max_warmup_days=limit) == expected
    violations = evaluate_composition(strategy, CompositionRules(forbidden_indicator_patterns=(key,)))
    assert [v['offending_keys'] for v in violations] == [[key]]


@pytest.mark.parametrize('field', ['take_profit', 'take_profit_2'])
def test_nested_take_profit_guard_uses_literal_key(field):
    strategy = {'exit_config': {field: {'indicator': 'macd_1D', 'module': 'technical', 'timeframe': '1D'}}}
    assert find_unsupported_nautilus_indicators(yaml.safe_dump(strategy)) == ['technical.macd_1D']
    violations = evaluate_composition(strategy, CompositionRules(forbidden_indicator_patterns=('macd_1D',)))
    assert [v['offending_keys'] for v in violations] == [['macd_1D']]


def test_ordinary_conditions_keep_timeframe_resolution():
    strategy = {'required_conditions': [{'module': 'technical', 'indicator': 'macd', 'timeframe': '1D'}]}
    assert find_unsupported_nautilus_indicators(yaml.safe_dump(strategy)) == ['technical.macd_1D']
    rules = CompositionRules(required_indicator_patterns=('macd_1D',), forbidden_indicator_patterns=('macd_1D',))
    violations = evaluate_composition(strategy, rules)
    assert [(v['rule_type'], v['offending_keys']) for v in violations] == [('forbidden_indicator_patterns', ['macd_1D'])]
