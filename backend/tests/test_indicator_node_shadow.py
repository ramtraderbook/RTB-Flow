import json
import math
from pathlib import Path

import pytest

from backend.indicators.node_shadow import compare, consumed_keys, write_shadow_line


def test_consumed_keys_contract():
    root = Path('backend_nautilus/tests/fixtures/data_indicator_contract')
    expected = set()
    for name in ('trading_ui_components', 'trading_ui_signals', 'ai_snapshot', 'legacy_signal_engine', 'rest_endpoints'):
        inventory = json.loads((root / (name + '.json')).read_text(encoding='utf-8'))
        def expand(section):
            return {key for item in inventory[section] for key in (
                [item['key'].replace('{tf}', tf) for tf in item.get('timeframes', inventory['timeframes'])]
                if '{tf}' in item['key'] else [item['key']])}
        expected.update(expand('keys') - expand('depth_keys'))
    assert consumed_keys() == expected


def test_compare_categories_and_float_bits():
    legacy = {'equal': 1.0, 'zero': 0.0, 'nan': math.nan, 'none': None, 'left': 1, 'near': 1.0, 'text': 'a'}
    node = {'equal': 1.0, 'zero': -0.0, 'nan': math.nan, 'none': None, 'right': 2, 'near': 1.0 + 1e-10, 'text': 'b'}
    result = compare(legacy, node, set(legacy) | set(node))
    assert result['counts'] == {'equal': 2, 'different': 3, 'missing_legacy': 1, 'missing_node': 1, 'both_none': 1, 'within_1e-9_relative': 2}
    assert {x['key'] for x in result['top_diffs']} == {'zero', 'near', 'text', 'left', 'right'}


def test_write_shadow_line(tmp_path):
    record = {'ts_wall_ms': 1609459200000, 'counts': {}}
    write_shadow_line(tmp_path, record)
    write_shadow_line(tmp_path, record)
    lines = (tmp_path / 'indicator_shadow' / '2021-01-01.jsonl').read_text(encoding='utf-8').splitlines()
    assert [json.loads(line) for line in lines] == [record, record]


def test_legacy_startup_does_not_create_shadow(monkeypatch):
    from backend.main import _start_indicator_shadow
    for flag in (None, 'legacy'):
        if flag is None:
            monkeypatch.delenv('RTB_DATA_INDICATOR_SOURCE', raising=False)
        else:
            monkeypatch.setenv('RTB_DATA_INDICATOR_SOURCE', flag)
        assert _start_indicator_shadow() == (None, None)
    monkeypatch.setenv('RTB_DATA_INDICATOR_SOURCE', 'invalid')
    with pytest.raises(ValueError):
        _start_indicator_shadow()
