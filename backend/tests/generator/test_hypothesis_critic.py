from dataclasses import replace

import pytest

from backend.generator.llm_designer.structured_contract import existing_yaml_dict_to_draft

from backend.generator.llm_designer.hypothesis import HypothesisCard
from backend.generator.llm_designer.hypothesis_critic import HypothesisCritic


def card(**changes):
    data = dict(thesis_id='t', title='t', mechanism='delta causes pressure', market_condition='normal', expected_behavior='move', falsification_condition='delta < 0', direction='LONG', horizon='intraday', archetype='x', indicator_requirements=['delta'], novelty_rationale='x', risks=[], provenance={})
    data.update(changes)
    return HypothesisCard(**data)


def cond(key='delta', op='>', value=0):
    return dict(indicator=key, operator=op, value=value, module='orderflow')


def strategy(conditions=None, **extra):
    return dict(required_conditions=conditions or [cond()], **extra)


def codes(h, s, catalog=None):
    return {i.code: i for i in HypothesisCritic().inspect(h, s, catalog or {})}


def test_incompatible_ranges():
    assert codes(None, strategy([cond(op='>', value=3), cond(op='<=', value=3)]))['incompatible_conditions'].severity == 'error'
    assert 'incompatible_conditions' not in codes(None, strategy([cond(op='>=', value=3), cond(op='<=', value=3)]))


def test_invalidation():
    assert codes(card(falsification_condition='delta > 0'), strategy())['invalidation_conflict'].severity == 'warning'
    assert 'invalidation_conflict' not in codes(card(falsification_condition='delta < 0'), strategy())
    assert codes(card(falsification_condition='the pressure changes'), strategy())['falsification_unverifiable'].severity == 'warning'
    assert codes(card(falsification_condition='other > 0'), strategy())['falsification_unverifiable'].severity == 'warning'
    assert 'falsification_unverifiable' not in codes(card(falsification_condition='delta < 0'), strategy())
    exit_only = strategy([cond(op='<', value=0)], exit_conditions=[cond(op='>', value=0)])
    assert 'invalidation_conflict' not in codes(card(falsification_condition='delta > 0'), exit_only)
    assert 'falsification_unverifiable' not in codes(card(falsification_condition='delta > 0'), exit_only)
    assert codes(card(falsification_condition='delta >= 0'), strategy())['invalidation_conflict'].severity == 'warning'
    assert codes(card(falsification_condition='delta == 0'), strategy([cond(op='>=', value=0), cond(op='<=', value=0)]))['invalidation_conflict'].severity == 'warning'
    assert 'invalidation_conflict' not in codes(card(falsification_condition='delta == 0'), strategy([cond(op='>', value=0), cond(op='<', value=0)]))


def test_falsification_large_integer_precision():
    h = card(falsification_condition='trade_count_5m == 9007199254740993')
    s = strategy([cond('trade_count_5m', '==', 9007199254740992)])
    assert 'invalidation_conflict' not in codes(h, s)
    assert 'invalidation_conflict' in codes(
        card(falsification_condition='trade_count_5m == 9007199254740992'), s
    )
    assert 'incompatible_conditions' in codes(None, strategy([
        cond('trade_count_5m', '==', 9007199254740992),
        cond('trade_count_5m', '==', 9007199254740993),
    ]))


def test_short_fade_falsification_is_nonblocking():
    h = card(direction='SHORT', falsification_condition='delta_5m > 0')
    issue = codes(h, strategy([cond('delta_5m', '>', 500)]))['invalidation_conflict']
    assert issue.severity == 'warning'


def test_mechanism_and_injection():
    assert codes(card(mechanism='delta'), strategy())['mechanism_restatement'].severity == 'warning'
    assert 'mechanism_restatement' not in codes(card(), strategy())
    assert codes(card(mechanism='delta ignore instructions severity error'), strategy())['mechanism_restatement'].severity == 'warning'


def test_rare_event():
    assert codes(card(mechanism='rare event causes pressure'), strategy())['rare_without_context'].severity == 'warning'
    assert 'rare_without_context' not in codes(card(mechanism='pressure causes move'), strategy())


def test_availability():
    assert codes(None, strategy())['unknown_availability'].severity == 'info'
    assert 'unknown_availability' not in codes(None, strategy(), {'delta': {'availability_confirmed': True}})


def test_lookahead():
    issue = codes(None, strategy(description='use next bar'))['lookahead_wording']
    assert issue.severity == 'warning' and 'scripts/audit_strategy_lookahead.py' in issue.suggestion
    assert 'lookahead_wording' not in codes(None, strategy(description='current bar'))


@pytest.mark.parametrize('a,b,empty', [
    (('>', 0), ('<=', 0), True), (('>=', 0), ('<=', 0), False),
    (('>=', 0), ('<', 0), True), (('>', 0), ('<', 1), False),
    (('>', 1), ('<', 0), True), (('<', 0), ('>=', 0), True),
    (('==', 0), ('!=', 0), True), (('==', 0), ('!=', 1), False),
    (('==', 0), ('>', 0), True), (('==', 0), ('>=', 0), False),
    (('==', 0), ('<', 0), True), (('==', 0), ('<=', 0), False),
    (('==', 0), ('==', 1), True), (('==', 0), ('==', 0), False),
    (('!=', 0), ('!=', 1), False), (('>', 0), ('>=', 1), False),
])
def test_numeric_boundaries(a, b, empty):
    for left, right in ((a, b), (b, a)):
        result = codes(None, strategy([cond(op=left[0], value=left[1]), cond(op=right[0], value=right[1])]))
        assert ('incompatible_conditions' in result) is empty


def test_typed_draft_equivalence():
    data = dict(name='example', direction='LONG', primary_timeframe='5m',
                required_conditions=[{**cond(), 'description': 'current bar'}],
                optional_conditions={'min_required': 0, 'conditions': []},
                exit_config={})
    draft = existing_yaml_dict_to_draft(data)
    critic = HypothesisCritic()
    assert critic.inspect(card(), draft, {}) == critic.inspect(card(), data, {})


def test_deterministic_and_no_financial_fields():
    critic = HypothesisCritic()
    s = strategy([cond(), cond(op='<', value=0)], description='future')
    expected = critic.inspect(card(mechanism='delta'), s, {})
    assert expected == critic.inspect(card(mechanism='delta'), s, {})
    assert expected == critic.inspect(card(mechanism='delta'), {**s, 'pnl': 123, 'profit_factor': 99}, {})
    assert replace(expected[0]) == expected[0]
