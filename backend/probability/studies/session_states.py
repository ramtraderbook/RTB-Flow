"""Registration for the opt-in session live states study."""
from collections import Counter, defaultdict

from backend.probability.events.session_states import OUTCOMES
from backend.probability.stats.aggregation import aggregate_boolean_cells
from backend.probability.studies.registry import register_study
from backend.probability.types import StudyDefinition

register_study(StudyDefinition(
    id='H', family='H', version='1.0.0',
    description='Session live states and remaining-day outcomes.',
    required_features=('prior_day_vp', 'ohlcv_1m'),
    strata=('state', 'block', 'year'),
    no_lookahead_rules=('finalized prior UTC day', 'outcomes strictly after sample'),
))


def aggregate_samples(samples, min_n):
    if min_n < 1:
        raise ValueError('min_n must be positive')
    groups = defaultdict(list)
    for key, block, year, outcomes in samples:
        groups[(key, block)].append((year, outcomes))
    result = {}
    for (key, block), rows in sorted(groups.items()):
        records = [({}, outcomes, {}, {}) for _, outcomes in rows]
        stats = aggregate_boolean_cells(records, outcome_keys=OUTCOMES, min_n=min_n)
        outcomes = {}
        for cell in stats:
            o = cell.outcomes
            outcomes[cell.filters['outcome_key']] = {
                'n': cell.n, 'n_success': o.n_success, 'p_hat': o.p_hat,
                'ci_low': o.ci_low, 'ci_high': o.ci_high, 'status': cell.status}
        result.setdefault(key, {})[block] = {'n': len(rows),
            'years': dict(sorted(Counter(year for year, _ in rows).items())), 'outcomes': outcomes}
    return result
