"""Campaign policy for maker Replay dispatch and diagnostic evidence."""
from collections.abc import Mapping
from dataclasses import fields
import math
from pathlib import Path

import yaml

from backend_nautilus.signals.execution_config import parse_execution_config
from backend_nautilus.signals.limit_entry import LimitEntryStats

LIMIT_FILL_RULE = 'cross'
MAKER_SHORTLIST_REASON = 'maker_screening_signals_only'
MAKER_FIELDS = ('limit_fill_rule', 'limit_entry', 'limit_execution')
_ENTRY_COUNTS = tuple(field.name for field in fields(LimitEntryStats))
_FILL_COUNTS = ('maker_fill_count', 'taker_fill_count')
_FEE_FIELDS = ('maker_fees', 'taker_fees')


def maker_replay_argv(yaml_bytes: bytes) -> list[str]:
    """Use the CLI's opt-in predicate; leave admission/errors to the Replay CLI."""
    try:
        document = yaml.safe_load(yaml_bytes)
        from backend_nautilus.signals.strategy_loader import reject_duplicate_evaluation_keys
        reject_duplicate_evaluation_keys(yaml_bytes, document, source="maker_replay_argv")
        if isinstance(document, dict) and 'execution' in document:
            if parse_execution_config(document['execution']).uses_maker_execution:
                return ['--limit-fill-rule', LIMIT_FILL_RULE]
    except (ValueError, yaml.YAMLError):
        pass
    return []


def maker_replay_argv_for_strategy(strategies_dir: str | Path, strategy: str) -> list[str]:
    """Resolve in the Replay CLI's .yaml/.yml order without changing its errors."""
    for suffix in ('.yaml', '.yml'):
        try:
            return maker_replay_argv((Path(strategies_dir) / f'{strategy}{suffix}').read_bytes())
        except FileNotFoundError:
            continue
    return []


def is_maker_screening(metrics) -> bool:
    return isinstance(metrics, Mapping) and metrics.get('execution_ignored') == 'maker'


def cribado_activity_count(metrics):
    """Use explicit entry signals for maker, the historical count for MARKET."""
    if is_maker_screening(metrics):
        times = metrics.get('entry_times')
        if isinstance(times, list) and all(type(value) is int and value >= 0 for value in times):
            return len(times)
        return None
    return metrics.get('total_trades') if isinstance(metrics, Mapping) else None


def maker_grid_shortlist(points, metrics_by_id, k):
    """No financial prefilter or ranking when execution was ignored."""
    metrics = [metrics_by_id.get(point['point_id']) for point in points]
    if not any(map(is_maker_screening, metrics)):
        return None
    if not all(is_maker_screening(item) and cribado_activity_count(item) is not None for item in metrics):
        raise ValueError('incomplete maker signals-only Cribado evidence')
    if points[0]['point_id'] != 'p0000':
        raise ValueError('baseline required for maker shortlist')
    return [point['point_id'] for point in points[:k]]


def _project(data, counts, fees=()):
    result = {}
    if isinstance(data, Mapping):
        for key in counts:
            if type(data.get(key)) is int and data[key] >= 0:
                result[key] = data[key]
        for key in fees:
            value = data.get(key)
            if (type(value) is float and math.isfinite(value)) or type(value) is int:
                result[key] = value
    return result


def maker_metrics(payload: Mapping) -> dict:
    """Closed public projection: no producer paths, labels or arbitrary keys."""
    result = {}
    if payload.get('limit_fill_rule') in ('cross', 'touch'):
        result['limit_fill_rule'] = payload['limit_fill_rule']
    entry = payload.get('limit_entry')
    if isinstance(entry, Mapping):
        result['limit_entry'] = _project(entry, _ENTRY_COUNTS)
    execution = payload.get('limit_execution')
    if isinstance(execution, Mapping):
        result['limit_execution'] = _project(execution, (*_FILL_COUNTS, 'tp_post_only_fallbacks'), _FEE_FIELDS)
        legs = execution.get('by_leg')
        if isinstance(legs, Mapping):
            result['limit_execution']['by_leg'] = {
                leg: _project(legs[leg], _FILL_COUNTS, _FEE_FIELDS)
                for leg in ('entry', 'tp', 'sl', 'other_exit') if isinstance(legs.get(leg), Mapping)
            }
    return result
