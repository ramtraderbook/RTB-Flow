"""Pure, provisional fixed-WFO recommendation; never changes gate thresholds."""
from backend_nautilus.campaign.optimization_policy import _civil_day
from backend_nautilus.analysis.wfo.report import DSR_HARD_FAIL_MAX

_VERSION = 'btc-wfo-tf-v1'
# (target folds, conservative days per fold, minimum forward days).
_TARGETS = {'5m': (6, 10, 3), '15m': (6, 16, 5), '1h': (5, 31, 10)}


def validate_pinned_policy(policy, recommendation):
    """Reject unverifiable pins and overrides that change gate or coverage inputs."""
    if not isinstance(policy, dict) or not isinstance(recommendation, dict):
        raise ValueError('pinned WFO policy requires a fresh recommendation')
    clean = {key: value for key, value in policy.items() if key != 'override_reason'}
    if clean.get('version') != _VERSION:
        raise ValueError('unknown WFO policy version')
    if set(clean) != set(recommendation):
        raise ValueError('pinned WFO policy fields do not match recommendation')
    reason = policy.get('override_reason')
    if clean != recommendation and (not isinstance(reason, str) or not reason.strip()):
        raise ValueError('WFO policy override requires a reason')
    for key in ('version', 'timeframe', 'mode', 'thresholds', 'usable_from', 'usable_to',
                'usable_is_days', 'cribado_engine_selection', 'cribado_code_hash', 'coverage_gaps', 'warmup'):
        if key in recommendation and clean[key] != recommendation[key]:
            raise ValueError(f'WFO policy cannot override {key}')
    for key in ('n_folds', 'is_days', 'oos_days', 'purge', 'embargo'):
        if type(clean[key]) is not int or clean[key] < (0 if key in ('purge', 'embargo') else 1):
            raise ValueError(f'invalid WFO policy {key}')
    if (clean['purge'] != 1 or clean['embargo'] != 1 or clean['is_days'] <= clean['purge']
            or not clean['usable_from'] or not clean['usable_to']
            or clean['is_days'] + clean['embargo'] + clean['n_folds'] * clean['oos_days'] > clean['usable_is_days']):
        raise ValueError('WFO policy does not fit validated coverage')
    return clean


def resolve_wfo_policy(timeframe, *, usable_is_days=None, is_from=None, is_to=None,
                       coverage_from=None, coverage_to=None):
    """Resolve from an injected contiguous coverage interval or its day count."""
    if timeframe not in ('5m', '15m', '1h', '4h', '1D'):
        raise ValueError('timeframe must be one unambiguous timeframe')
    bounds = (is_from, is_to, coverage_from, coverage_to)
    usable_from = usable_to = None
    if any(value is not None for value in bounds):
        if usable_is_days is not None or any(_civil_day(value) is None for value in bounds):
            raise ValueError('supply four valid bounds or a day count')
        if is_from > is_to or coverage_from > coverage_to:
            raise ValueError('inverted coverage or IS window')
        usable_from, usable_to = max(is_from, coverage_from), min(is_to, coverage_to)
        if usable_from > usable_to:
            raise ValueError('coverage does not overlap IS window')
        usable_is_days = _civil_day(usable_to) - _civil_day(usable_from) + 1
    if type(usable_is_days) is not int or usable_is_days < 0:
        raise ValueError('usable_is_days must be a nonnegative integer')
    target = _TARGETS.get(timeframe)
    folds = min(target[0], usable_is_days // target[1]) if target else 0
    fallback = folds == 0
    if fallback:
        n_folds, is_days, oos_days = 3, 10, 5
        reason = 'unsupported timeframe' if target is None else 'insufficient validated IS coverage'
    else:
        n_folds = folds
        oos_days = (usable_is_days - 1) // (n_folds + 2)
        is_days = 2 * oos_days
        if oos_days < target[2]:
            raise ValueError('invalid provisional geometry')
        reason = 'scaled to continuous validated IS coverage'
    return {'version': _VERSION, 'timeframe': timeframe, 'mode': 'rolling',
            'n_folds': n_folds, 'is_days': is_days, 'oos_days': oos_days,
            'purge': 1, 'embargo': 1,
            'thresholds': {'pass_min_profitable_folds': 2, 'pass_median_decay_gt': -0.4,
                           'warning_min_profitable_folds': 1, 'warning_median_decay_gt': -0.6,
                           'dsr_warning_max': 0.6, 'dsr_hard_fail_max': DSR_HARD_FAIL_MAX,
                           'accept_warning': False, 'max_fold_profit_share': None},
            'usable_from': usable_from, 'usable_to': usable_to, 'usable_is_days': usable_is_days,
            'fallback': fallback, 'reason': reason}
