"""Fail-closed campaign policy for evaluated OAT evidence."""

import hashlib
import json
import math
from pathlib import Path

from backend_nautilus.analysis.sensitivity_oat import build_oat_plan, evaluate_oat
from backend_nautilus.campaign.contracts import Verdict

OAT_MIN_TRADES = 10
OAT_RETENTION = 0.5
OAT_DEFAULT_MAX_POINTS = 50
OAT_SKIPPED_DSR = {'status': 'skipped', 'reason': 'dsr_failed'}


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def oat_verdict(evaluation, threshold):
    if not _number(threshold) or not 0 <= threshold <= 1 or not isinstance(evaluation, dict):
        return Verdict.INCONCLUSIVE
    baseline = evaluation.get('baseline')
    if not isinstance(baseline, dict) or baseline.get('status') != 'VALID':
        return Verdict.INCONCLUSIVE
    pnl, trades = baseline.get('pnl'), baseline.get('trades')
    if not _number(pnl) or type(trades) is not int or trades < 0:
        return Verdict.INCONCLUSIVE
    if trades < OAT_MIN_TRADES or evaluation.get('n_invalid') != 0:
        return Verdict.INCONCLUSIVE
    if pnl <= 0:
        return Verdict.FAIL
    neighbours, fraction = evaluation.get('n_neighbours'), evaluation.get('robust_fraction')
    if type(neighbours) is not int or neighbours < 1 or not _number(fraction) or not 0 <= fraction <= 1:
        return Verdict.INCONCLUSIVE
    return Verdict.PASS if fraction >= threshold else Verdict.FAIL


def oat_artifact_path(robustness_json_path):
    """Default OAT location for a standalone wrapper run without --out-dir."""
    path = Path(robustness_json_path)
    return path.parent / f'oat_{path.stem}' / 'oat.json'


def build_plan(yaml_bytes, declaration, load_strategy):
    return build_oat_plan(yaml_bytes, declaration['parameters'],
                          declaration.get('max_points', OAT_DEFAULT_MAX_POINTS),
                          load_strategy=load_strategy)


def oat_binding(yaml_bytes, declaration, is_from, is_to, load_strategy):
    """Stable identity of the OAT point Replays: plan + frozen IS window + replay
    capital/leverage (campaign Replays use the CLI defaults, recorded as None).
    The threshold is deliberately excluded: changing it re-evaluates, never re-runs."""
    plan, _files = build_plan(yaml_bytes, declaration, load_strategy)
    payload = json.dumps([plan['plan_sha256'], is_from, is_to, None, None], separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def oat_summary(evaluation, threshold, verdict):
    points = []
    for point in evaluation.get('per_point', ()) if isinstance(evaluation, dict) else ():
        points.append({key: point.get(key) for key in
                       ('point_id', 'parameter', 'value', 'offset', 'trades', 'pnl', 'robust', 'status')})
    return {'verdict': verdict.value, 'threshold': threshold,
            'robust_fraction': evaluation.get('robust_fraction') if isinstance(evaluation, dict) else None,
            'n_neighbours': evaluation.get('n_neighbours') if isinstance(evaluation, dict) else None,
            'n_robust': evaluation.get('n_robust') if isinstance(evaluation, dict) else None,
            'n_invalid': evaluation.get('n_invalid') if isinstance(evaluation, dict) else None,
            'points': points}


def verify_oat_artifact(oat_path, yaml_bytes, declaration, threshold, load_strategy, is_window=None,
                        robustness_sha256=None):
    """Re-derive the OAT verdict from bound evidence; never trust the stored verdict.

    Returns ``(verdict, summary, reason)``. Any binding, hash or shape problem is
    INCONCLUSIVE (nonterminal): the evidence cannot be trusted, which says nothing
    about the strategy.
    """
    def fail(reason):
        return Verdict.INCONCLUSIVE, None, reason

    try:
        artifact = json.loads(Path(oat_path).read_bytes())
    except (OSError, ValueError) as exc:
        return fail(f'oat artifact unreadable: {exc}')
    if not isinstance(artifact, dict) or artifact.get('status') != 'complete':
        status = artifact.get('status') if isinstance(artifact, dict) else None
        return fail(f'oat artifact not complete: status={status!r}')
    if artifact.get('candidate_yaml_sha256') != hashlib.sha256(yaml_bytes).hexdigest():
        return fail('oat artifact bound to another candidate YAML')
    if robustness_sha256 is not None and artifact.get('robustness_sha256') != robustness_sha256:
        return fail('oat artifact belongs to another sensitivity run')
    if artifact.get('threshold') != threshold:
        return fail('oat artifact threshold differs from the configured threshold')
    try:
        plan, _files = build_plan(yaml_bytes, declaration, load_strategy)
    except (KeyError, TypeError, ValueError) as exc:
        return fail(f'oat plan cannot be rebuilt: {exc}')
    if artifact.get('plan_sha256') != plan['plan_sha256']:
        return fail('oat plan hash mismatch')
    stored = artifact.get('points')
    expected = [(p['point_id'], p['yaml_sha256']) for p in plan['points']]
    if not isinstance(stored, list) or [(p.get('point_id'), p.get('yaml_sha256')) if isinstance(p, dict) else None
                                        for p in stored] != expected:
        return fail('oat points do not match the plan')
    result_dirs = {}

    def hashes_match():
        for point in stored:
            try:
                data = (Path(point.get('result_dir')) / 'metrics.json').read_bytes()
            except (OSError, TypeError):
                return f'oat point {point["point_id"]} metrics unreadable'
            if hashlib.sha256(data).hexdigest() != point.get('metrics_sha256'):
                return f'oat point {point["point_id"]} metrics hash mismatch'
            if is_window is not None:
                try:
                    metrics = json.loads(data)
                except ValueError:
                    return f'oat point {point["point_id"]} metrics malformed'
                if not isinstance(metrics, dict):
                    return f'oat point {point["point_id"]} metrics malformed'
                if (metrics.get('date_from'), metrics.get('date_to')) != tuple(is_window):
                    return f'oat point {point["point_id"]} is not on the frozen IS window'
        return None

    problem = hashes_match()
    if problem:
        return fail(problem)
    for point in stored:
        result_dirs[point['point_id']] = point['result_dir']
    try:
        evaluation = evaluate_oat(plan, result_dirs, min_trades=OAT_MIN_TRADES, retention=OAT_RETENTION)
    except (KeyError, TypeError, ValueError) as exc:
        return fail(f'oat evaluation failed: {exc}')
    problem = hashes_match()
    if problem:
        return fail(f'{problem} (changed during evaluation)')
    if artifact.get('evaluation') != json.loads(json.dumps(evaluation)):
        return fail('stored oat evaluation differs from the re-derived evaluation')
    verdict = oat_verdict(evaluation, threshold)
    if artifact.get('verdict') != verdict.value:
        return fail('stored oat verdict differs from the re-derived verdict')
    return verdict, oat_summary(evaluation, threshold, verdict), None
