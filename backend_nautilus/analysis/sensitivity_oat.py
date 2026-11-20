"""Deterministic, offline one-at-a-time sensitivity planning and evaluation.

build_oat_plan returns (canonical plan, mapping of point IDs to YAML bytes).
"""
import copy
import hashlib
import json
import math
from pathlib import Path

import yaml


class OATError(ValueError):
    """Invalid sensitivity input."""


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _json(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode('utf-8')


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def build_oat_plan(yaml_bytes, parameters, max_points=50):
    """Return the canonical envelope and point-id to YAML bytes mapping."""
    try:
        source = yaml.safe_load(yaml_bytes)
    except (yaml.YAMLError, UnicodeError) as exc:
        raise OATError('invalid YAML') from exc
    if not isinstance(source, dict) or not isinstance(source.get('parameters'), dict):
        raise OATError('top-level parameters mapping required')
    if not isinstance(parameters, dict) or type(max_points) is not int or max_points < 1:
        raise OATError('invalid parameters or max_points')
    points, files = [], {}

    def add(name, offset, value, data):
        point_id = f'p{len(points):04d}'
        points.append(dict(point_id=point_id, parameter=name, offset=offset, value=value, yaml_sha256=_hash(data)))
        files[point_id] = data
        if len(points) > max_points:
            raise OATError('plan exceeds max_points')

    add(None, 0, None, yaml_bytes)
    for name, spec in parameters.items():
        if name not in source['parameters']:
            raise OATError(f'missing parameter: {name}')
        if not isinstance(name, str) or not isinstance(spec, dict):
            raise OATError('invalid parameter specification')
        base, step, count = source['parameters'][name], spec.get('step'), spec.get('n_steps', 2)
        if not _number(base) or not _number(step) or step <= 0 or type(count) is not int or count < 1:
            raise OATError('invalid parameter value, step or n_steps')
        low, high = spec.get('min'), spec.get('max')
        if (low is not None and not _number(low)) or (high is not None and not _number(high)) or (low is not None and high is not None and low > high):
            raise OATError('invalid bounds')
        for offset in list(range(-count, 0)) + list(range(1, count + 1)):
            value = base + offset * step
            if not _number(value):
                raise OATError('non-finite point')
            if (low is not None and value < low) or (high is not None and value > high):
                continue
            modified = copy.deepcopy(source)
            modified['parameters'][name] = value
            data = yaml.safe_dump(modified, sort_keys=False, allow_unicode=True).encode('utf-8')
            add(name, offset, value, data)
    plan = dict(version='oat-v1', baseline_sha256=_hash(yaml_bytes), points=points)
    plan['plan_sha256'] = _hash(_json(plan))
    return plan, files


def evaluate_oat(plan, results, min_trades=10, retention=0.5):
    if type(min_trades) is not int or min_trades < 0 or not _number(retention) or not 0 <= retention <= 1:
        raise OATError('invalid evaluation thresholds')
    if not isinstance(plan, dict) or plan.get('version') != 'oat-v1' or not isinstance(plan.get('points'), list) or not plan['points']:
        raise OATError('invalid plan')
    body = {k: v for k, v in plan.items() if k != 'plan_sha256'}
    if plan.get('plan_sha256') != _hash(_json(body)) or plan['points'][0].get('yaml_sha256') != plan.get('baseline_sha256'):
        raise OATError('plan hash mismatch')
    table = []
    for point in plan['points']:
        row = dict(point)
        try:
            metrics = json.loads((Path(results[point['point_id']]) / 'metrics.json').read_text(encoding='utf-8'))
            trades, pnl = metrics['total_trades'], metrics['total_pnl']
            valid = (metrics.get('result_class') == 'VALIDATED' and metrics.get('execution_mode') == 'nautilus_trade_fill' and metrics.get('strategy_yaml_sha256') == point['yaml_sha256'] and type(trades) is int and trades >= 0 and _number(pnl))
        except (KeyError, TypeError, OSError, ValueError):
            valid = False
        row.update(status='VALID' if valid else 'INVALID', trades=trades if valid else None, pnl=pnl if valid else None, robust=False)
        table.append(row)
    baseline = table[0]
    eligible = baseline['status'] == 'VALID' and baseline['trades'] >= min_trades and baseline['pnl'] > 0
    for row in table[1:]:
        row['robust'] = bool(eligible and row['status'] == 'VALID' and row['trades'] >= min_trades and row['pnl'] > 0 and row['pnl'] >= retention * baseline['pnl'])
    neighbours = table[1:]
    n_robust = sum(row['robust'] for row in neighbours)
    n_invalid = sum(row['status'] == 'INVALID' for row in neighbours)
    n_valid = len(neighbours) - n_invalid
    return dict(robust_fraction=n_robust / n_valid if eligible and n_valid else None, n_neighbours=len(neighbours), n_robust=n_robust, n_invalid=n_invalid, per_point=table, baseline=baseline, parameters=list(dict.fromkeys(row['parameter'] for row in neighbours)))
