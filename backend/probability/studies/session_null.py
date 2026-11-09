"""Registration and aggregation for the opt-in session null baseline study (I)."""
from collections import Counter, defaultdict
from math import erfc, fsum, sqrt

from backend.probability.events.session_states import OUTCOMES
from backend.probability.studies.registry import register_study
from backend.probability.types import StudyDefinition

SIGNIFICANCE_Q = 0.05
STAT_KEYS = ('n_success', 'p_hat', 'expected', 'p_null', 'edge', 'variance', 'z', 'q', 'verdict',
             'years_same_sign', 'years_opposite_sign')

register_study(StudyDefinition(
    id='I', family='I', version='1.0.0',
    description='Level-blind bootstrap null baseline for the session live states outcomes.',
    required_features=('prior_day_vp', 'ohlcv_1m'),
    strata=('state', 'block', 'year'),
    no_lookahead_rules=('finalized prior UTC day', 'bar pool from earlier complete days only',
                        'outcomes strictly after sample'),
))


def variance_of(ps, k):
    """Poisson-binomial variance plus Monte Carlo noise; p clipped to [0.5/K, 1 − 0.5/K]."""
    low, high = 0.5 / k, 1 - 0.5 / k
    spread = fsum(min(max(p, low), high) * (1 - min(max(p, low), high)) for p in ps)
    return spread * (1 + 1 / k)


def benjamini_hochberg(p_values):
    """Adjusted q-values in input order."""
    order = sorted(range(len(p_values)), key=lambda i: p_values[i])
    m = len(p_values)
    q = [0.0] * m
    running = 1.0
    for rank in range(m, 0, -1):
        i = order[rank - 1]
        running = min(running, p_values[i] * m / rank)
        q[i] = min(running, 1.0)
    return q


def verdict_of(q, edge):
    if q <= SIGNIFICANCE_Q and edge > 0:
        return 'above_chance'
    if q <= SIGNIFICANCE_Q and edge < 0:
        return 'below_chance'
    return 'like_chance'


def _sign(x):
    return (x > 0) - (x < 0)


def aggregate_null(rows, min_n, k):
    """rows: (key, block, year, observed targets, null shares). Returns (cells, tested, significant)."""
    if min_n < 1 or k < 1:
        raise ValueError('min_n and k must be positive')
    groups = defaultdict(list)
    for key, block, year, observed, shares in rows:
        groups[(key, block)].append((year, observed, shares))
    cells, tested = {}, []
    for (key, block), items in sorted(groups.items()):
        n = len(items)
        outcomes = {}
        for outcome in OUTCOMES:
            if n < min_n:
                outcomes[outcome] = {'status': 'INSUFFICIENT_DATA', 'n': n, **{s: None for s in STAT_KEYS}}
                continue
            successes = sum(1 for _, observed, _ in items if observed[outcome])
            ps = [shares[outcome] for _, _, shares in items]
            expected = fsum(ps)
            variance = variance_of(ps, k)
            p_hat, p_null = successes / n, expected / n
            edge = p_hat - p_null
            z = (successes - expected) / sqrt(variance)
            years = defaultdict(lambda: [0, 0.0])
            for year, observed, shares in items:
                years[year][0] += observed[outcome]
                years[year][1] += shares[outcome]
            signs = [_sign(s - e) for s, e in years.values()]
            overall = _sign(edge)
            outcomes[outcome] = {'status': 'OK', 'n': n, 'n_success': successes, 'p_hat': p_hat,
                                 'expected': expected, 'p_null': p_null, 'edge': edge, 'variance': variance,
                                 'z': z, 'q': None, 'verdict': None,
                                 'years_same_sign': sum(1 for s in signs if overall and s == overall),
                                 'years_opposite_sign': sum(1 for s in signs if overall and s == -overall)}
            tested.append(outcomes[outcome])
        cells.setdefault(key, {})[block] = {
            'n': n, 'years': dict(sorted(Counter(year for year, _, _ in items).items())), 'outcomes': outcomes}
    for cell, q in zip(tested, benjamini_hochberg([erfc(abs(c['z']) / sqrt(2)) for c in tested])):
        cell['q'] = q
        cell['verdict'] = verdict_of(q, cell['edge'])
    significant = sum(1 for c in tested if c['verdict'] != 'like_chance')
    return cells, len(tested), significant
