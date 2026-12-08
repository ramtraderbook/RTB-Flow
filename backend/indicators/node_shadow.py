"""Comparación de indicadores legacy con el nodo, sin modificar consumidores."""

import json
import math
import struct
from datetime import datetime, timezone
from pathlib import Path

_FIXTURES = Path(__file__).resolve().parents[2] / 'backend_nautilus' / 'tests' / 'fixtures' / 'data_indicator_contract'
_CONSUMERS = ('trading_ui_components', 'trading_ui_signals', 'ai_snapshot',
              'legacy_signal_engine', 'rest_endpoints')


def consumed_keys() -> set[str]:
    """Expande el contrato por consumidor, excluyendo profundidad."""
    result = set()
    for name in _CONSUMERS:
        inventory = json.loads((_FIXTURES / f'{name}.json').read_text(encoding='utf-8'))
        def expand(section):
            keys = set()
            for item in inventory[section]:
                key = item['key']
                if '{tf}' in key:
                    keys.update(key.replace('{tf}', tf) for tf in item.get('timeframes', inventory['timeframes']))
                else:
                    keys.add(key)
            return keys
        result.update(expand('keys') - expand('depth_keys'))
    return result


def compare(legacy: dict, node: dict, keys) -> dict:
    counts = dict.fromkeys(('equal', 'different', 'missing_legacy', 'missing_node',
                            'both_none', 'within_1e-9_relative'), 0)
    diffs = []
    for key in sorted(keys):
        left, right = legacy.get(key), node.get(key)
        if key not in legacy:
            category = 'missing_legacy'
        elif key not in node:
            category = 'missing_node'
        elif left is None and right is None:
            category = 'both_none'
        else:
            numeric = type(left) in (int, float) and type(right) in (int, float)
            if numeric and (isinstance(left, float) or isinstance(right, float)):
                equal = (math.isnan(left) and math.isnan(right)) or struct.pack('!d', float(left)) == struct.pack('!d', float(right))
            else:
                equal = left == right
            category = 'equal' if equal else 'different'
        counts[category] += 1
        if category in ('different', 'missing_legacy', 'missing_node'):
            diff = {'key': key, 'legacy': left, 'node': right}
            if type(left) in (int, float) and type(right) in (int, float):
                absolute = abs(left - right)
                scale = max(abs(left), abs(right))
                relative = absolute / scale if scale else 0.0
                diff.update(abs_diff=absolute, rel_diff=relative)
                if relative <= 1e-9:
                    counts['within_1e-9_relative'] += 1
            if len(diffs) < 50:
                diffs.append(diff)
    return {'counts': counts, 'top_diffs': diffs}


def write_shadow_line(log_dir, record: dict) -> None:
    """Añade un registro al archivo diario UTC."""
    day = datetime.fromtimestamp(record['ts_wall_ms'] / 1000, timezone.utc).date().isoformat()
    directory = Path(log_dir) / 'indicator_shadow'
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / f'{day}.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(record, default=repr, ensure_ascii=False) + '\n')
