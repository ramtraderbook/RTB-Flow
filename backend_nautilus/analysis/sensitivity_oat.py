"""Deterministic, offline one-at-a-time sensitivity planning and evaluation.

build_oat_plan returns (canonical plan, mapping of point IDs to YAML bytes).

This package must not import strategy loaders (test_robustness_isolation):
the caller injects `load_strategy(dict) -> comparable` (the CLI passes the
Nautilus `parse_strategy_dict`), used to refuse neighbours that load
identical to the baseline.
"""
import copy
import hashlib
import json
import math
from decimal import Decimal, localcontext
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


def build_oat_plan(yaml_bytes, parameters, max_points=50, *, load_strategy):
    """Return the canonical envelope and point-id to YAML bytes mapping.

    `load_strategy` is required (fail closed): it maps a parsed YAML dict to a
    comparable representation of the strategy as the Replay loads it.
    """
    if not callable(load_strategy):
        raise OATError('load_strategy callable required')
    try:
        source = yaml.safe_load(yaml_bytes)
    except (yaml.YAMLError, UnicodeError) as exc:
        raise OATError('invalid YAML') from exc
    if not isinstance(source, dict):
        raise OATError('strategy mapping required')
    if not isinstance(parameters, dict) or type(max_points) is not int or max_points < 1:
        raise OATError('invalid parameters or max_points')
    points, files = [], {}
    baseline = load_strategy(yaml.safe_load(yaml_bytes))

    def add(name, offset, value, data):
        point_id = f'p{len(points):04d}'
        points.append(dict(point_id=point_id, parameter=name, offset=offset, value=value, yaml_sha256=_hash(data)))
        files[point_id] = data
        if len(points) > max_points:
            raise OATError('plan exceeds max_points')

    add(None, 0, None, yaml_bytes)
    for name, spec in parameters.items():
        if not isinstance(name, str) or not isinstance(spec, dict):
            raise OATError('invalid parameter specification')
        # Resolve against the actual YAML containers, preserving arbitrary dict keys.
        node, keys = source, []
        try:
            for segment in name.split('.'):
                if isinstance(node, list):
                    if not segment.isascii() or not segment.isdecimal():
                        raise ValueError('invalid list index')
                    key = int(segment)
                elif isinstance(node, dict):
                    key = segment
                else:
                    raise TypeError('not a container')
                node = node[key]
                keys.append(key)
        except (KeyError, IndexError, TypeError, ValueError):
            raise OATError(f'missing parameter: {name}') from None
        base, step, count = node, spec.get('step'), spec.get('n_steps', 2)
        if not _number(base) or not _number(step) or step <= 0 or type(count) is not int or count < 1:
            raise OATError('invalid parameter value, step or n_steps')
        if type(base) is int and type(step) is not int:
            raise OATError('integer parameter requires integer step')
        low, high = spec.get('min'), spec.get('max')
        if (low is not None and not _number(low)) or (high is not None and not _number(high)) or (low is not None and high is not None and low > high):
            raise OATError('invalid bounds')
        for offset in list(range(-count, 0)) + list(range(1, count + 1)):
            base_decimal, step_decimal = Decimal(str(base)), Decimal(str(step))
            with localcontext() as context:
                context.prec = max(base_decimal.adjusted(), step_decimal.adjusted() + len(str(abs(offset)))) - min(base_decimal.as_tuple().exponent, step_decimal.as_tuple().exponent) + 3
                exact = base_decimal + offset * step_decimal
            value = int(exact) if type(base) is int and type(step) is int else float(exact)
            if not _number(value):
                raise OATError('non-finite point')
            if (low is not None and value < low) or (high is not None and value > high):
                raise OATError('point outside bounds')
            modified = copy.deepcopy(source)
            target = modified
            for key in keys[:-1]:
                target = target[key]
            target[keys[-1]] = value
            data = yaml.safe_dump(modified, sort_keys=False, allow_unicode=True).encode('utf-8')
            if load_strategy(yaml.safe_load(data)) == baseline:
                raise OATError(f'neighbour p{len(points):04d} is identical to baseline after loading: path not read by the strategy loader, value clamped, or step below resolution')
            add(name, offset, value, data)
    plan = dict(version='oat-v1', baseline_sha256=_hash(yaml_bytes), points=points)
    plan['plan_sha256'] = _hash(_json(plan))
    return plan, files


def evaluate_oat(plan, results, min_trades=10, retention=0.5):
    metrics = {}
    for point_id, directory in results.items():
        try:
            metrics[point_id] = json.loads((Path(directory) / 'metrics.json').read_bytes())
        except (OSError, ValueError):
            pass
    return evaluate_oat_metrics(plan, metrics, min_trades=min_trades, retention=retention)


def evaluate_oat_metrics(plan, results, min_trades=10, retention=0.5):
    """Evaluate already-loaded metrics without reopening their paths."""
    if type(min_trades) is not int or min_trades < 0 or not _number(retention) or not 0 <= retention <= 1:
        raise OATError('invalid evaluation thresholds')
    if not isinstance(plan, dict) or plan.get('version') != 'oat-v1' or not isinstance(plan.get('points'), list) or not plan['points']:
        raise OATError('invalid plan')
    body = {k: v for k, v in plan.items() if k != 'plan_sha256'}
    if plan.get('plan_sha256') != _hash(_json(body)) or plan['points'][0].get('yaml_sha256') != plan.get('baseline_sha256'):
        raise OATError('plan hash mismatch')
    table = []
    baseline_context = None
    for point in plan['points']:
        row = dict(point)
        try:
            metrics = results[point['point_id']]
            trades, pnl = metrics['total_trades'], metrics['total_pnl_haircut']
            fields = ('date_from', 'date_to', 'initial_capital', 'leverage', 'fees_pct', 'maker_fees_pct', 'slippage_pct')
            context = tuple(metrics[field] for field in fields)
            if any(not isinstance(v, str) or not v for v in context[:2]) or any(not _number(v) for v in context[2:]):
                raise ValueError('invalid replay context')
            if 'capital' in metrics and (not _number(metrics['capital']) or metrics['capital'] != metrics['initial_capital']):
                raise ValueError('inconsistent capital')
            valid = (metrics.get('result_class') == 'VALIDATED' and metrics.get('execution_mode') == 'nautilus_trade_fill' and metrics.get('strategy_yaml_sha256') == point['yaml_sha256'] and type(trades) is int and trades >= 0 and _number(pnl))
        except (KeyError, TypeError, OSError, ValueError):
            valid = False
        if not table:
            baseline_context = context if valid else None
        else:
            valid = valid and baseline_context is not None and context == baseline_context
        row.update(status='VALID' if valid else 'INVALID', trades=trades if valid else None, pnl=pnl if valid else None, robust=False)
        table.append(row)
    baseline = table[0]
    eligible = baseline['status'] == 'VALID' and baseline['trades'] >= min_trades and baseline['pnl'] > 0
    for row in table[1:]:
        row['robust'] = bool(eligible and row['status'] == 'VALID' and row['trades'] >= min_trades and row['pnl'] > 0 and row['pnl'] >= retention * baseline['pnl'])
    neighbours = table[1:]
    n_robust = sum(row['robust'] for row in neighbours)
    n_invalid = sum(row['status'] == 'INVALID' for row in neighbours)
    return dict(robust_fraction=n_robust / len(neighbours) if eligible and neighbours else None, n_neighbours=len(neighbours), n_robust=n_robust, n_invalid=n_invalid, per_point=table, baseline=baseline, parameters=list(dict.fromkeys(row['parameter'] for row in neighbours)))
