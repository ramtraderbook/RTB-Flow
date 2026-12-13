import math
import pytest
from backend.generator.mechanism_diversity import measure_mechanism_diversity


def test_proposals_count_rejections_unknown_and_entropy():
    rows = [
        {'outcome': 'pass', 'yaml_content': 'direction: LONG\nrequired_conditions:\n - indicator: delta_5m'},
        {'outcome': 'fail_validate', 'yaml_content': 'direction: LONG\nrequired_conditions:\n - indicator: delta_ratio_5m'},
        {'outcome': 'fail_fitness', 'yaml_content': 'direction: SHORT\nrequired_conditions:\n - indicator: missing_indicator'},
        {'outcome': 'fail_parse', 'yaml_content': '---'},
    ]
    result = measure_mechanism_diversity(rows)
    assert result['yaml_count'] == 3
    assert result['unparseable_count'] == 1
    assert result['distinct_indicators'] == 3
    assert result['distinct_mechanisms'] == 2
    assert result['normalized_entropy'] == pytest.approx(-(2 / 3 * math.log(2 / 3) + 1 / 3 * math.log(1 / 3)) / math.log(3))
    assert result['dominant_mechanism'] == {'direction': 'LONG', 'families': ['orderflow_momentum']}
    assert result['dominant_share'] == pytest.approx(2 / 3)
    assert [x['count'] for x in result['mechanism_counts']] == [2, 1]


def test_entropy_normalizes_against_proposal_count():
    first = {'yaml_content': 'direction: LONG\nrequired_conditions: []'}
    second = {'yaml_content': 'direction: SHORT\nrequired_conditions: []'}
    result = measure_mechanism_diversity([first] * 8 + [second] * 7)
    expected = -(8 / 15 * math.log(8 / 15) + 7 / 15 * math.log(7 / 15)) / math.log(15)
    assert result['normalized_entropy'] == pytest.approx(expected)
    assert 0 < result['normalized_entropy'] < 1
    assert measure_mechanism_diversity([first, first])['normalized_entropy'] == 0.0
    assert measure_mechanism_diversity([first, second])['normalized_entropy'] == pytest.approx(1.0)


def test_empty_and_one_and_optional_indicators():
    assert measure_mechanism_diversity([])['normalized_entropy'] is None
    row = {'yaml_content': 'direction: LONG\nrequired_conditions: []\noptional_conditions:\n  min_required: 1\n  conditions:\n   - indicator: delta_5m\n   - indicator: delta_ratio_5m'}
    result = measure_mechanism_diversity([row])
    assert result['normalized_entropy'] is None
    assert result['distinct_indicators'] == 2
    assert result['dominant_mechanism']['families'] == []
