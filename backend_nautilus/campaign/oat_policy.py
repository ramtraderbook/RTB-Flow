"""Fail-closed campaign policy for evaluated OAT evidence."""

import hashlib
import json
import math
from pathlib import Path

from backend_nautilus.analysis.sensitivity_oat import build_oat_plan, evaluate_oat_metrics
from backend_nautilus.campaign.contracts import Verdict

OAT_MIN_TRADES = 10
OAT_RETENTION = 0.5
OAT_DEFAULT_MAX_POINTS = 50
OAT_SKIPPED_DSR = {'status': 'skipped', 'reason': 'dsr_failed'}


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _distribution(evaluation):
    points = evaluation.get('per_point')
    count = evaluation.get('n_neighbours')
    if not isinstance(points, list) or type(count) is not int or count < 1:
        return None
    neighbours = [p for p in points if isinstance(p, dict) and p.get('offset') != 0]
    if len(neighbours) != count or any(p.get('status') != 'VALID' or not _number(p.get('pnl')) for p in neighbours):
        return None
    values = sorted(p['pnl'] for p in neighbours)
    def quantile(q):
        index = (len(values) - 1) * q
        low = int(index)
        return values[low] + (values[min(low + 1, len(values) - 1)] - values[low]) * (index - low)
    return {'profitable_fraction': sum(v > 0 for v in values) / count,
            'median_pnl': quantile(0.5), 'p25_pnl': quantile(0.25)}


def oat_verdict(evaluation, threshold, declaration=None):
    if not _number(threshold) or not 0 <= threshold <= 1 or not isinstance(evaluation, dict):
        return Verdict.INCONCLUSIVE
    baseline = evaluation.get('baseline')
    if not isinstance(baseline, dict) or baseline.get('status') != 'VALID':
        return Verdict.INCONCLUSIVE
    pnl, trades = baseline.get('pnl'), baseline.get('trades')
    if not _number(pnl) or type(trades) is not int or trades < 0:
        return Verdict.INCONCLUSIVE
    if evaluation.get('n_invalid') != 0:
        return Verdict.INCONCLUSIVE
    if trades < OAT_MIN_TRADES:
        return Verdict.FAIL if declaration and declaration.get('criterion') == 'distribution-v1' else Verdict.INCONCLUSIVE
    if pnl <= 0:
        return Verdict.FAIL
    if declaration and declaration.get('criterion', 'retention-v1') == 'distribution-v1':
        fraction = declaration.get('min_profitable_fraction', 0.8)
        retention = declaration.get('min_median_retention', 0.5)
        if not _number(fraction) or not 0 <= fraction <= 1 or not _number(retention) or not 0 <= retention <= 1:
            return Verdict.INCONCLUSIVE
        measured = _distribution(evaluation)
        if measured is None:
            return Verdict.INCONCLUSIVE
        return Verdict.PASS if (measured['profitable_fraction'] >= fraction and
                                measured['median_pnl'] >= retention * pnl and measured['p25_pnl'] > 0) else Verdict.FAIL
    if declaration and declaration.get('criterion', 'retention-v1') != 'retention-v1':
        return Verdict.INCONCLUSIVE
    neighbours, fraction = evaluation.get('n_neighbours'), evaluation.get('robust_fraction')
    if type(neighbours) is not int or neighbours < 1 or not _number(fraction) or not 0 <= fraction <= 1:
        return Verdict.INCONCLUSIVE
    return Verdict.PASS if fraction >= threshold else Verdict.FAIL


_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _file_sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def replay_identity(is_from, is_to, project_root=None):
    """JD-A-005: identity of what a point Replay depends on besides its YAML.

    Digest of the Replay engine source (backend_nautilus/**/*.py without tests, plus
    scripts/run_backtest_nautilus.py; CRLF-normalized) and of the IS data manifest
    (names, sizes and contents of the per-day parquet files and the funding table). A change in
    the engine or in the IS data changes the identity, so stale points are never reused
    and stored evidence produced by another engine/data revision is refused."""
    root = Path(project_root) if project_root is not None else _PROJECT_ROOT
    digest = hashlib.sha256()
    # Every engine input file, not only *.py: e.g. the MMR table under
    # backend_nautilus/backtest/data sets liquidation prices and therefore PnL.
    sources = sorted(p for p in (root / 'backend_nautilus').rglob('*')
                     if p.is_file() and 'tests' not in p.parts and '__pycache__' not in p.parts)
    sources.append(root / 'scripts' / 'run_backtest_nautilus.py')
    for path in sources:
        digest.update(path.relative_to(root).as_posix().encode('utf-8') + b'\0')
        digest.update(path.read_bytes().replace(b'\r\n', b'\n') + b'\0')
    data = root / 'data' / 'btcusdt'
    # In-window days: content hash. Earlier days (warmup/seed history a Replay may
    # read): name, size and mtime, so a rewrite is detected without hashing years of
    # data. Later days cannot influence an IS Replay and are ignored.
    for sub in ('aggTrades', 'oi_history', 'klines_1m', 'liquidations', 'net_positions'):
        for path in sorted((data / sub).glob('*.parquet')):
            if path.stem > is_to:
                continue
            stat = path.stat()
            if path.stem >= is_from:
                tag = f'{sub}/{path.name}:{stat.st_size}:{_file_sha256(path)}'
            else:
                tag = f'{sub}/{path.name}:{stat.st_size}:{stat.st_mtime_ns}'
            digest.update(tag.encode('utf-8') + b'\0')
    funding = data / 'funding_rate' / 'funding_rates.json'
    if funding.exists():
        digest.update(b'funding:' + _file_sha256(funding).encode('ascii'))
    return digest.hexdigest()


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


def oat_summary(evaluation, threshold, verdict, declaration=None, *, receipts=()):
    from backend_nautilus.campaign.maker_replay import maker_metrics

    if not isinstance(receipts, (list, tuple)) or any(not isinstance(item, dict) for item in receipts):
        raise ValueError('invalid OAT point receipts')
    diagnostics = {item.get('point_id'): maker_metrics(item) for item in receipts}
    points = []
    for point in evaluation.get('per_point', ()) if isinstance(evaluation, dict) else ():
        points.append({**{key: point.get(key) for key in
                         ('point_id', 'parameter', 'value', 'offset', 'trades', 'pnl', 'robust', 'status')},
                       **diagnostics.get(point.get('point_id'), {})})
    result = {'verdict': verdict.value, 'threshold': threshold,
            'robust_fraction': evaluation.get('robust_fraction') if isinstance(evaluation, dict) else None,
            'n_neighbours': evaluation.get('n_neighbours') if isinstance(evaluation, dict) else None,
            'n_robust': evaluation.get('n_robust') if isinstance(evaluation, dict) else None,
            'n_invalid': evaluation.get('n_invalid') if isinstance(evaluation, dict) else None,
            'points': points}
    if declaration and declaration.get('criterion') == 'distribution-v1':
        result.update(criterion='distribution-v1',
                      min_profitable_fraction=declaration.get('min_profitable_fraction', 0.8),
                      min_median_retention=declaration.get('min_median_retention', 0.5))
        result.update(_distribution(evaluation) or {})
    elif declaration and declaration.get('criterion') == 'retention-v1':
        result['criterion'] = 'retention-v1'
    return result


def verify_oat_artifact(oat_path, yaml_bytes, declaration, threshold, load_strategy, is_window=None,
                        robustness_sha256=None, expected_replay_identity=None):
    """Re-derive the OAT verdict from bound evidence; never trust the stored verdict.

    Returns ``(verdict, summary, reason)``. Any binding, hash or shape problem is
    INCONCLUSIVE (nonterminal): the evidence cannot be trusted, which says nothing
    about the strategy.
    """
    from backend_nautilus.campaign.maker_replay import MAKER_FIELDS, maker_metrics

    def fail(reason):
        return Verdict.INCONCLUSIVE, None, reason

    try:
        artifact = json.loads(Path(oat_path).read_bytes())
    except (OSError, ValueError) as exc:
        return fail(f'oat artifact unreadable: {exc}')
    if not isinstance(artifact, dict) or artifact.get('status') != 'complete':
        status = artifact.get('status') if isinstance(artifact, dict) else None
        return fail(f'oat artifact not complete: status={status!r}')
    if expected_replay_identity is not None and artifact.get('replay_identity') != expected_replay_identity:
        return fail('oat points were replayed with another engine or IS data revision')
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
    metrics_by_point = {}
    for point in stored:
        try:
            data = (Path(point.get('result_dir')) / 'metrics.json').read_bytes()
        except (OSError, TypeError):
            return fail(f'oat point {point["point_id"]} metrics unreadable')
        if hashlib.sha256(data).hexdigest() != point.get('metrics_sha256'):
            return fail(f'oat point {point["point_id"]} metrics hash mismatch')
        try:
            metrics = json.loads(data)
        except ValueError:
            return fail(f'oat point {point["point_id"]} metrics malformed')
        if not isinstance(metrics, dict):
            return fail(f'oat point {point["point_id"]} metrics malformed')
        if is_window is not None and (metrics.get('date_from'), metrics.get('date_to')) != tuple(is_window):
            return fail(f'oat point {point["point_id"]} is not on the frozen IS window')
        if {key: point[key] for key in MAKER_FIELDS if key in point} != maker_metrics(metrics):
            return fail(f'oat point {point["point_id"]} maker metrics mismatch')
        metrics_by_point[point['point_id']] = metrics
    try:
        evaluation = evaluate_oat_metrics(plan, metrics_by_point, min_trades=OAT_MIN_TRADES, retention=OAT_RETENTION)
    except (KeyError, TypeError, ValueError) as exc:
        return fail(f'oat evaluation failed: {exc}')
    if artifact.get('evaluation') != json.loads(json.dumps(evaluation)):
        return fail('stored oat evaluation differs from the re-derived evaluation')
    if artifact.get('declaration') != (declaration if 'criterion' in declaration else None):
        return fail('oat artifact declaration differs from approved declaration')
    verdict = oat_verdict(evaluation, threshold, declaration)
    if artifact.get('verdict') != verdict.value:
        return fail('stored oat verdict differs from the re-derived verdict')
    return verdict, oat_summary(evaluation, threshold, verdict, declaration, receipts=stored), None
