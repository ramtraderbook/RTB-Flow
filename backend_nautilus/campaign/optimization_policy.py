"""Engine-free, fail-closed campaign grid optimization policy."""
import hashlib
import json
import math
from pathlib import Path

from backend_nautilus.analysis.optimization_grid import build_grid_plan
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.maker_replay import (
    MAKER_FIELDS, MAKER_SHORTLIST_REASON, cribado_activity_count, is_maker_screening,
    maker_grid_shortlist, maker_metrics, maker_replay_argv,
)


def _number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def validate_declaration(declaration, *, for_approval=False):
    """`for_approval` applies rules for NEW approvals only (shortlist_k >= 2 so a
    neighbour can be replayed); verification of recorded evidence accepts every
    declaration that was valid when it was approved (JD-A-201 round 2)."""
    if not isinstance(declaration, dict) or set(declaration) - {'parameters', 'max_points', 'shortlist_k', 'min_trades', 'shortlist_policy'}:
        raise ValueError('invalid optimization declaration')
    parameters = declaration.get('parameters')
    if not isinstance(parameters, dict):
        raise ValueError('parameters mapping required')
    for name, spec in parameters.items():
        if not isinstance(name, str) or not name or not isinstance(spec, dict) or set(spec) - {'step', 'n_steps', 'min', 'max'}:
            raise ValueError('invalid parameter declaration')
        if not _number(spec.get('step')) or spec['step'] <= 0 or type(spec.get('n_steps')) is not int or spec['n_steps'] < 1:
            raise ValueError('invalid step or n_steps')
        low, high = spec.get('min'), spec.get('max')
        if (low is not None and not _number(low)) or (high is not None and not _number(high)) or (low is not None and high is not None and low > high):
            raise ValueError('invalid bounds')
    maximum = declaration.get('max_points', 100)
    k = declaration.get('shortlist_k', 3)
    minimum = declaration.get('min_trades', 10)
    if type(maximum) is not int or not 1 <= maximum <= 2000 or type(k) is not int or not (2 if for_approval else 1) <= k <= 3 or type(minimum) is not int or minimum < 0:
        raise ValueError('invalid optimization thresholds')
    result = {'parameters': parameters, 'max_points': maximum, 'shortlist_k': k, 'min_trades': minimum}
    if 'shortlist_policy' in declaration:
        if declaration['shortlist_policy'] not in ('cribado-rank-v2', 'cribado-plateau-v1'):
            raise ValueError('invalid shortlist policy')
        result['shortlist_policy'] = declaration['shortlist_policy']
    return result


def validate_monte_carlo(declaration):
    """Validate and resolve the immutable pilot MC declaration."""
    allowed = {'seed', 'n_sims', 'dropout', 'method', 'block_length', 'cost_ranges', 'policy'}
    if not isinstance(declaration, dict) or set(declaration) - allowed:
        raise ValueError('invalid monte_carlo declaration')
    seed = declaration.get('seed')
    n_sims = declaration.get('n_sims', 1000)
    dropout = declaration.get('dropout', 0.1)
    method = declaration.get('method', 'moving_block')
    block_length = declaration.get('block_length', 5)
    if type(seed) is not int or seed < 0 or type(n_sims) is not int or not 1 <= n_sims <= 100000:
        raise ValueError('invalid seed or n_sims')
    if not _number(dropout) or not 0 <= dropout <= 0.5 or method not in ('moving_block', 'stationary_block') or type(block_length) is not int or block_length < 1:
        raise ValueError('invalid dropout or block policy')
    costs = declaration.get('cost_ranges')
    if not isinstance(costs, dict) or set(costs) - {'source', 'maker_fee', 'taker_fee', 'slippage', 'funding'} or not isinstance(costs.get('source'), str) or not costs['source'].strip():
        raise ValueError('sourced cost ranges required')
    for key in ('maker_fee', 'taker_fee', 'slippage') + (('funding',) if 'funding' in costs else ()):
        pair = costs.get(key)
        if not isinstance(pair, list) or len(pair) != 2 or not all(_number(v) for v in pair) or not 0 <= pair[0] <= pair[1]:
            raise ValueError('invalid cost range')
    policy = declaration.get('policy', {'version': 'pilot-v1', 'min_trades': 30, 'drawdown_percentile': 90, 'max_drawdown_pct': 30, 'min_profit_p10_pct': 0})
    if (not isinstance(policy, dict) or set(policy) != {'version', 'min_trades', 'drawdown_percentile', 'max_drawdown_pct', 'min_profit_p10_pct'}
            or policy['version'] != 'pilot-v1' or type(policy['min_trades']) is not int or policy['min_trades'] < 30
            or type(policy['drawdown_percentile']) is not int or policy['drawdown_percentile'] not in (50, 80, 90, 95)
            or not _number(policy['max_drawdown_pct']) or not 0 <= policy['max_drawdown_pct'] <= 100
            or not _number(policy['min_profit_p10_pct'])):
        raise ValueError('invalid monte_carlo policy')
    return {'seed': seed, 'n_sims': n_sims, 'dropout': dropout, 'method': method,
            'block_length': block_length, 'cost_ranges': costs, 'policy': policy}


def validate_true_wfo(declaration, optimization, yaml_document=None):
    """Validate the approved fold policy; days are UTC calendar days."""
    required = {'holding_bound_days', 'purge_days', 'embargo_days', 'budget_margin'}
    if not isinstance(declaration, dict) or set(declaration) != required:
        raise ValueError('true_wfo requires holding_bound_days, purge_days, embargo_days and budget_margin')
    holding, purge, embargo = (declaration[k] for k in ('holding_bound_days', 'purge_days', 'embargo_days'))
    margin = declaration['budget_margin']
    if type(holding) is not int or holding < 1 or type(purge) is not int or purge < 0 or type(embargo) is not int or embargo < holding or not _number(margin) or margin < 0:
        raise ValueError('invalid true_wfo holding bound, purge, embargo or budget margin')
    if not isinstance(optimization, dict):
        raise ValueError('true_wfo requires an optimization declaration')
    config = validate_declaration({**optimization, 'shortlist_k': optimization.get('shortlist_k', 2)}, for_approval=True)
    if config['max_points'] > 50 or config['shortlist_k'] != 2 or not config['parameters']:
        raise ValueError('true_wfo requires optimization max_points <= 50 and shortlist_k = 2')
    if yaml_document is not None:
        if not isinstance(yaml_document, dict) or not isinstance(yaml_document.get('exit_config', {}), dict):
            raise ValueError('invalid strategy exit_config')
        hold = yaml_document.get('exit_config', {}).get('max_hold_seconds')
        if hold is not None and (not _number(hold) or hold <= 0 or hold > holding * 86400):
            raise ValueError('strategy max_hold_seconds exceeds true_wfo holding bound or is invalid')
    return dict(declaration)


def _trades_pnl(metrics, *, cribado=False):
    if not isinstance(metrics, dict) or (cribado and is_maker_screening(metrics)):
        return None
    trades = metrics.get('total_trades')
    pnl = metrics.get('total_pnl_haircut', metrics.get('total_pnl') if cribado else None)
    if type(trades) is not int or trades < 0 or not _number(pnl):
        return None
    return trades, pnl


def prefilter(cribado_metrics, min_trades):
    values = _trades_pnl(cribado_metrics, cribado=True)
    return bool(values is not None and values[0] >= min_trades and values[1] > 0)


def cribado_point_evidence(metrics, min_trades):
    if is_maker_screening(metrics):
        return {'trades': None, 'pnl': None, 'kept': None,
                'signal_count': cribado_activity_count(metrics)}
    values = _trades_pnl(metrics, cribado=True)
    return {'trades': values[0] if values else None, 'pnl': values[1] if values else None,
            'kept': prefilter(metrics, min_trades)}


SHORTLIST_POLICY = 'cribado-rank-v2'


def shortlist_grid_order_v1(plan_points, kept_ids, k):
    """Legacy rule (artifacts without `shortlist_policy`): first k survivors in grid order."""
    chosen = [point['point_id'] for point in plan_points if point['point_id'] in kept_ids][:k]
    return chosen or ['p0000']


def shortlist(plan_points, kept_pnl, k):
    """Which points earn a fresh Replay (owner decision 2026-11-24, L10).

    The base point p0000 is ALWAYS replayed. The remaining k-1 slots go to the
    surviving neighbours with the highest Cribado PnL (ties: grid order). This
    ordering only selects what to replay: the Replay objective alone picks the
    winner, and the Cribado ordering is never stored as performance evidence.
    The result is returned in grid order for deterministic artifacts."""
    if not plan_points:
        return []
    base = plan_points[0]['point_id']
    order = {point['point_id']: index for index, point in enumerate(plan_points)}
    ranked = sorted((pid for pid in kept_pnl if pid != base and pid in order),
                    key=lambda pid: (-kept_pnl[pid], order[pid]))
    chosen = {base, *ranked[:max(0, k - 1)]}
    return [point['point_id'] for point in plan_points if point['point_id'] in chosen]


def _validated(metrics):
    return isinstance(metrics, dict) and metrics.get('result_class') == 'VALIDATED' and metrics.get('execution_mode') == 'nautilus_trade_fill'


def objective(metrics, min_trades=10):
    values = _trades_pnl(metrics)
    dd = metrics.get('max_drawdown_abs') if isinstance(metrics, dict) else None
    if not _validated(metrics) or values is None or values[0] < min_trades or values[1] <= 0 or not _number(dd) or dd <= 0:
        return None
    try:
        score = values[1] / dd
    except OverflowError:
        return None
    return score if math.isfinite(score) else None


def select_winner(plan_points, metrics_by_id, min_trades=10):
    winner = None
    for point in plan_points:
        score = objective(metrics_by_id.get(point['point_id']), min_trades)
        if score is not None and (winner is None or score > winner['objective']):
            winner = {'point_id': point['point_id'], 'yaml_sha256': point.get('yaml_sha256'), 'objective': score}
    return winner


def verdict(shortlisted_points, metrics_by_id, min_trades=10):
    if select_winner(shortlisted_points, metrics_by_id, min_trades) is not None:
        return Verdict.PASS
    # Deterministic, fully measured non-results are a FAIL: every shortlisted Replay is
    # VALIDATED and none is selectable (losing, or too little activity). Only missing or
    # unvalidated evidence is INCONCLUSIVE (JD-B-203 follow-up).
    if shortlisted_points and all(_validated(metrics_by_id.get(p['point_id'])) and (values := _trades_pnl(metrics_by_id.get(p['point_id']))) is not None and (values[0] < min_trades or values[1] <= 0) for p in shortlisted_points):
        return Verdict.FAIL
    return Verdict.INCONCLUSIVE


def _civil_day(value):
    """Return a Gregorian ordinal for a strict YYYY-MM-DD, or None."""
    if (not isinstance(value, str) or len(value) != 10 or value[4] != '-' or value[7] != '-'
            or any(c not in '0123456789' for c in value[:4] + value[5:7] + value[8:])):
        return None
    year, month, day = int(value[:4]), int(value[5:7]), int(value[8:])
    if year < 1 or not 1 <= month <= 12:
        return None
    leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    lengths = (31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
    if not 1 <= day <= lengths[month - 1]:
        return None
    previous_year = year - 1
    return (365 * previous_year + previous_year // 4 - previous_year // 100
            + previous_year // 400 + sum(lengths[:month - 1]) + day)


def complete_cribado(metrics, date_from, date_to):
    start, end = _civil_day(date_from), _civil_day(date_to)
    if not isinstance(metrics, dict) or start is None or end is None or end < start:
        return False
    requested = end - start + 1
    return (metrics.get('result_class') == 'SCREENING'
            and type(metrics.get('days_requested')) is int and metrics['days_requested'] == requested
            and type(metrics.get('days_covered')) is int and metrics['days_covered'] == requested
            and metrics.get('days_missing') == [])


def verify_optimization_artifact(path, yaml_bytes, declaration, load_strategy, is_window, expected_replay_identity,
                                 artifact_bytes=None):
    """Recompute every decision from hash-bound metrics, read once per entry."""
    def fail(reason):
        return Verdict.INCONCLUSIVE, None, reason

    try:
        config = validate_declaration(declaration)
        plan, files = build_grid_plan(yaml_bytes, config['parameters'], config['max_points'], load_strategy=load_strategy)
        # JD-A-110/116: callers pass the exact bytes they hash; verify those bytes only.
        artifact = json.loads(artifact_bytes if artifact_bytes is not None else Path(path).read_bytes())
        if not isinstance(artifact, dict) or artifact.get('status') != 'complete':
            return fail('artifact not complete')
        if not isinstance(expected_replay_identity, str) or not expected_replay_identity or artifact.get('replay_identity') != expected_replay_identity:
            return fail('replay identity mismatch')
        if artifact.get('plan_sha256') != plan['plan_sha256'] or artifact.get('base_yaml_sha256') != hashlib.sha256(yaml_bytes).hexdigest():
            return fail('plan or base YAML mismatch')
        if artifact.get('thresholds') != config:
            return fail('threshold mismatch')
        if not isinstance(is_window, (tuple, list)) or len(is_window) != 2 or not all(isinstance(x, str) and x for x in is_window) or is_window[0] > is_window[1]:
            return fail('invalid IS window')
        stored = artifact.get('points')
        if not isinstance(stored, list) or [(p.get('point_id'), p.get('yaml_sha256')) if isinstance(p, dict) else None for p in stored] != [(p['point_id'], p['yaml_sha256']) for p in plan['points']]:
            return fail('points mismatch')

        settings = {}

        def read_metrics(entry, point, mode):
            if not isinstance(entry, dict):
                raise ValueError('missing metrics entry')
            data = (Path(entry['result_dir']) / 'metrics.json').read_bytes()
            if hashlib.sha256(data).hexdigest() != entry.get('metrics_sha256'):
                raise ValueError('metrics hash mismatch')
            metrics = json.loads(data)
            if not isinstance(metrics, dict) or (metrics.get('date_from'), metrics.get('date_to')) != tuple(is_window) or metrics.get('strategy_yaml_sha256') != point['yaml_sha256'] or metrics.get('execution_mode') != mode:
                raise ValueError('metrics context mismatch')
            # JD-A-114: every point of a phase must share the same execution settings.
            screening = mode == 'compat_fixed_slippage'
            maker = bool(maker_replay_argv(files[point['point_id']]))
            if screening and is_maker_screening(metrics) != maker:
                raise ValueError('Cribado execution labeling differs from the strategy')
            capital_key = 'capital' if screening and maker else 'initial_capital'
            required = (capital_key, 'leverage', 'fees_pct', 'slippage_pct') + (
                ('maker_fees_pct',) if mode == 'nautilus_trade_fill' else ())
            for key in required:
                if not _number(metrics.get(key)):
                    raise ValueError(f'execution setting {key} missing')
            current = tuple(metrics.get(key) for key in (capital_key, 'leverage', 'fees_pct', 'maker_fees_pct', 'slippage_pct'))
            if settings.setdefault(mode, current) != current:
                raise ValueError('execution settings differ across points')
            return metrics

        kept = {}
        cribado_metrics = {}
        for point in stored:
            entry = point.get('cribado')
            metrics = read_metrics(entry, point, 'compat_fixed_slippage')
            if (is_maker_screening(metrics) or config.get('shortlist_policy') == 'cribado-plateau-v1') and not complete_cribado(metrics, *is_window):
                raise ValueError('incomplete or invalid cribado coverage')
            cribado_metrics[point['point_id']] = metrics
            evidence = cribado_point_evidence(metrics, config['min_trades'])
            if entry.get('kept') is not evidence['kept'] or any(entry.get(k) != v for k, v in evidence.items()):
                raise ValueError('cribado evaluation mismatch')
            if evidence['kept']:
                kept[point['point_id']] = evidence['pnl']
        # JD-A-201: artifacts carry the shortlist policy that produced them; legacy
        # artifacts (no field) are re-derived with the rule they were written under.
        policy = artifact.get('shortlist_policy')
        declared_policy = config.get('shortlist_policy', SHORTLIST_POLICY)
        maker_chosen = maker_grid_shortlist(plan['points'], cribado_metrics, config['shortlist_k'])
        selection = {}
        if maker_chosen is not None:
            if policy != declared_policy or artifact.get('shortlist_reason') != MAKER_SHORTLIST_REASON or 'selection_diagnostics' in artifact:
                raise ValueError('maker shortlist reason or policy mismatch')
            chosen = maker_chosen
            selection['shortlist_reason'] = MAKER_SHORTLIST_REASON
        elif 'shortlist_reason' in artifact:
            raise ValueError('unexpected shortlist reason')
        elif policy == 'cribado-plateau-v1' and declared_policy == policy:
            from backend_nautilus.campaign.plateau import select_plateau
            diagnostics = select_plateau(plan['points'], cribado_metrics, config['shortlist_k'], config['min_trades'])
            if artifact.get('selection_diagnostics') != diagnostics:
                raise ValueError('selection diagnostics mismatch')
            chosen = diagnostics['shortlist']
        elif policy == SHORTLIST_POLICY and declared_policy == SHORTLIST_POLICY:
            chosen = shortlist(plan['points'], kept, config['shortlist_k'])
        elif policy is None and 'shortlist_policy' not in config:
            chosen = shortlist_grid_order_v1(plan['points'], set(kept), config['shortlist_k'])
        else:
            raise ValueError('unknown shortlist policy')
        if artifact.get('shortlist') != chosen:
            raise ValueError('shortlist mismatch')
        results = {}
        for point in stored:
            entry = point.get('replay')
            if point['point_id'] not in chosen:
                if entry is not None:
                    raise ValueError('unexpected replay')
                continue
            metrics = read_metrics(entry, point, 'nautilus_trade_fill')
            values = _trades_pnl(metrics)
            score = objective(metrics, config['min_trades'])
            dd = metrics.get('max_drawdown_abs')
            dd = dd if _number(dd) else None
            if entry.get('trades') != (values[0] if values else None) or entry.get('pnl') != (values[1] if values else None) or entry.get('max_drawdown_abs') != dd or entry.get('objective') != score or entry.get('selectable') is not (score is not None):
                raise ValueError('replay evaluation mismatch')
            if {k: entry[k] for k in MAKER_FIELDS if k in entry} != maker_metrics(metrics):
                raise ValueError('replay maker metrics mismatch')
            results[point['point_id']] = metrics
        selected_points = [p for p in plan['points'] if p['point_id'] in chosen]
        winner = select_winner(selected_points, results, config['min_trades'])
        result = verdict(selected_points, results, config['min_trades'])
        if artifact.get('winner') != winner or artifact.get('verdict') != result.value:
            raise ValueError('winner or verdict mismatch')
        return result, {'shortlist': chosen, 'winner': winner, 'verdict': result.value, **selection}, None
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        return fail(f'optimization evidence invalid: {exc}')
