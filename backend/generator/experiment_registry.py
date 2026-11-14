"""Pure, descriptive experiment records; never confer promotion authority."""
from __future__ import annotations

import json
from collections import Counter
from itertools import combinations
from typing import Any

import yaml
from backend.generator.screening_priority import canonical_yaml_sha256

UNKNOWN = 'unknown'


def _object(value: Any) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return {}
    return value if isinstance(value, dict) else {}


def _value(value: Any) -> Any:
    return UNKNOWN if value is None or value == '' else value


def build_experiment(run: dict, strategies: list[dict], iterations: list[dict], intent: dict, attempts: list[dict]) -> dict:
    config = _object(run.get('config_json'))
    designer = _object(config.get('designer'))
    targets = _object(config.get('fitness_targets'))
    from backend.generator.replay_approval import FILTER_NAMES
    switch_names = {'min_avg_trade_pnl_enabled'} | {
        key for key in config if key.endswith('_enabled')
    }
    filters = {key: _value(config.get(key)) for key in (*FILTER_NAMES, *sorted(switch_names))}
    filters['fitness_targets'] = {key: _value(value) for key, value in targets.items()} if targets else UNKNOWN
    outcomes = Counter(_value(item.get('outcome')) for item in iterations)
    candidates = []
    for row in sorted(strategies, key=lambda item: item['id']):
        fitness = _object(row.get('fitness_json'))
        try:
            digest = canonical_yaml_sha256(row.get('yaml_content') or '')
        except (ValueError, TypeError, yaml.YAMLError):
            digest = UNKNOWN
        candidates.append({
            'strategy_id': row['id'], 'name': _value(row.get('strategy_name')),
            'yaml_sha256': digest,
            'provider': _value(row.get('llm_provider')), 'model': _value(row.get('llm_model')),
            'replay_approval': _value(fitness.get('replay_approval')),
            'robustness': _value(row.get('robustness')),
        })
    return {
        'run_id': run['run_id'], 'run_type': _value(run.get('run_type')), 'mode': _value(run.get('mode')),
        'identity': {'request_payload_sha256': _value(intent.get('request_payload_sha256')),
                     'admission_sha256': _value(config.get('admission_sha256'))},
        'model': {'provider': _value(designer.get('provider')), 'model': _value(designer.get('model'))},
        'prompt': {'instruction_sha256': _value(intent.get('instruction_sha256')),
                   'prompt_reference': _value(config.get('prompt_reference'))},
        'window': {key: _value(run.get(key) if run.get(key) is not None else config.get(key)) for key in ('date_from', 'date_to')},
        'economics': {key: _value(run.get(key) if run.get(key) is not None else config.get(key)) for key in ('initial_capital', 'leverage', 'taker_fee', 'maker_fee', 'slippage_pct')},
        'filters': filters,
        'counts': {'iterations': len(iterations), 'candidates': len(strategies), 'outcomes': dict(sorted(outcomes.items()))},
        'strategies': candidates,
        'fresh_validation_attempts': [{'attempt_id': _value(a.get('attempt_id')), 'status': _value(a.get('status')), 'nautilus_run_id': _value(a.get('nautilus_run_id')), 'artifact_dir': _value(a.get('artifact_dir')), 'receipt_sha256': _value(a.get('receipt_sha256'))} for a in attempts],
    }


def compare_experiments(records: list[dict]) -> dict:
    def flatten(value: Any, prefix: str = '') -> dict:
        if isinstance(value, dict) and value:
            return {k: v for key, child in value.items() for k, v in flatten(child, f'{prefix}.{key}' if prefix else key).items()}
        return {prefix: value}
    flattened = [flatten({k: v for k, v in record.items() if k != 'strategies'}) for record in records]
    differences = {}
    for key in sorted(set().union(*(item.keys() for item in flattened))):
        values = {record['run_id']: item.get(key, UNKNOWN) for record, item in zip(records, flattened)}
        if any(value != next(iter(values.values())) for value in values.values()):
            differences[key] = values
    hashes = [{s['yaml_sha256'] for s in record['strategies'] if s['yaml_sha256'] != UNKNOWN} for record in records]
    pairs = []
    for a, b in combinations(records, 2):
        def grouped(record: dict) -> dict:
            result = {}
            for strategy in record['strategies']:
                digest = strategy['yaml_sha256']
                if digest != UNKNOWN:
                    result.setdefault(digest, []).append(strategy)
            return result

        left, right = grouped(a), grouped(b)
        shared = []
        for digest in sorted(left.keys() & right.keys()):
            def values(items: list[dict], field: str) -> list:
                if field == 'replay_verdict':
                    found = [_value(_object(item['replay_approval']).get('verdict')) for item in items]
                else:
                    key = field.split('.', 1)[1]
                    found = [_value(_object(item['robustness']).get(key)) for item in items]
                return sorted(set(found))
            changed = {}
            for field in ('replay_verdict', 'robustness.fase_c', 'robustness.wfo_oos', 'robustness.dsr', 'robustness.pbo'):
                av, bv = values(left[digest], field), values(right[digest], field)
                if av != bv:
                    changed[field] = {a['run_id']: av, b['run_id']: bv}
            shared.append({'yaml_sha256': digest, 'differences': changed})
        pairs.append({'a': a['run_id'], 'b': b['run_id'],
                      'only_a': sorted(left.keys() - right.keys()),
                      'only_b': sorted(right.keys() - left.keys()), 'shared': shared})
    return {'runs': [r['run_id'] for r in records], 'differences': differences,
            'shared_strategy_hashes': sorted(set.intersection(*hashes)),
            'strategy_comparisons': pairs}
