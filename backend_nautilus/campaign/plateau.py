"""Deterministic, selection-only plateau diagnostics for campaign optimization."""
from decimal import Decimal, localcontext
from fractions import Fraction
from statistics import median


def select_plateau(points, metrics_by_id, k, min_trades):
    from backend_nautilus.campaign.optimization_policy import _trades_pnl, prefilter, shortlist

    if not points or points[0]['point_id'] != 'p0000':
        raise ValueError('baseline required')
    width = len(points[0]['offsets'])
    coordinates = [tuple(p['offsets']) for p in points]
    if any(len(c) != width or any(type(x) is not int for x in c) for c in coordinates) or len(set(coordinates)) != len(points):
        raise ValueError('invalid grid offsets')
    if any(coordinates[0]):
        raise ValueError('invalid baseline offsets')
    axes = [sorted({c[i] for c in coordinates}) for i in range(width)]
    if any(axis != list(range(axis[0], axis[-1] + 1)) for axis in axes):
        raise ValueError('incomplete grid axis')
    size = 1
    for axis in axes:
        size *= len(axis)
    if size != len(points):
        raise ValueError('incomplete grid')
    steps = [max(abs(v) for v in axis) for axis in axes]
    values = {}
    for p in points:
        item = metrics_by_id.get(p['point_id'])
        value = _trades_pnl(item, cribado=True)
        if value is None:
            raise ValueError('invalid cribado result')
        values[p['point_id']] = (prefilter(item, min_trades), Fraction(str(value[1])))
    diagnostics = {}
    ranked = []
    for index, (point, coord) in enumerate(zip(points, coordinates)):
        nearby = [p for p, other in zip(points, coordinates) if all(abs(a-b) <= 1 for a, b in zip(coord, other))]
        n = sum(values[p['point_id']][0] for p in nearby)
        d = len(nearby)
        med = median([values[p['point_id']][1] for p in nearby])
        with localcontext() as context:
            context.prec = 1000
            decimal_median = Decimal(med.numerator) / Decimal(med.denominator)
            median_text = format(decimal_median, 'f').rstrip('0').rstrip('.') if decimal_median % 1 else format(decimal_median, 'f')
        score = Fraction(n, d)
        eligible = values[point['point_id']][0] and d > 1 and score >= Fraction(1, 2)
        diagnostics[point['point_id']] = {'support': {'numerator': n, 'denominator': d}, 'median': median_text, 'plateau': eligible}
        if eligible and index:
            ranked.append((index, score, med, values[point['point_id']][1]))
    ranked.sort(key=lambda x: (-x[1], -x[2], -x[3], x[0]))
    selected = [0]
    fallback = None
    if not ranked:
        fallback = 'no_plateau'
        kept = {p['point_id']: values[p['point_id']][1] for p in points if values[p['point_id']][0]}
        chosen = shortlist(points, kept, k)
        decision = ['p0000'] + [p['point_id'] for p in sorted(points[1:], key=lambda p: (-kept.get(p['point_id'], float('-inf')), points.index(p))) if p['point_id'] in chosen]
    else:
        for index, _, _, _ in ranked:
            if len(selected) >= k:
                break
            if all(max((Fraction(abs(a-b), 2 * step) if step else Fraction(0) for a,b,step in zip(coordinates[index], coordinates[other], steps)), default=Fraction(0)) >= Fraction(1, 4) for other in selected):
                selected.append(index)
        decision = [points[i]['point_id'] for i in selected]
        chosen = [p['point_id'] for i,p in enumerate(points) if i in selected]
    return {'version': 'cribado-plateau-v1', 'axes': [{'n_steps': step, 'offsets': axis} for step, axis in zip(steps, axes)], 'radius': 1, 'minimum_distance': '0.25', 'minimum_support': '0.5', 'shortlist': chosen, 'decision_order': decision, 'fallback': fallback, 'diversity_exhausted': bool(ranked and len(chosen) < k), 'diagnostics': diagnostics}
