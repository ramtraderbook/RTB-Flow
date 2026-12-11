"""Provisional timeframe recommendations use only injected IS coverage."""
import pytest

from backend_nautilus.analysis.wfo.purged_folds import generate_folds

from backend_nautilus.campaign.wfo_tf_policy import resolve_wfo_policy


@pytest.mark.parametrize(('timeframe', 'days', 'folds', 'minimum_forward'), [
    ('5m', 60, 6, 3), ('15m', 96, 6, 5), ('1h', 155, 5, 10),
])
def test_exact_fit_uses_target(timeframe, days, folds, minimum_forward):
    result = resolve_wfo_policy(timeframe, usable_is_days=days)
    assert result['version'] == 'btc-wfo-tf-v1'
    assert result['n_folds'] == folds
    assert result['oos_days'] >= minimum_forward
    assert result['purge'] == result['embargo'] == 1
    assert result['fallback'] is False


@pytest.mark.parametrize(('timeframe', 'days', 'folds'), [
    ('5m', 59, 5), ('15m', 95, 5), ('1h', 154, 4),
])
def test_one_day_short_reduces_folds(timeframe, days, folds):
    assert resolve_wfo_policy(timeframe, usable_is_days=days)['n_folds'] == folds


def test_insufficient_coverage_falls_back():
    result = resolve_wfo_policy('5m', usable_is_days=9)
    assert (result['n_folds'], result['is_days'], result['oos_days'], result['purge'], result['embargo']) == (3, 10, 5, 1, 1)
    assert result['fallback'] is True
    assert result['reason']


def test_other_timeframe_is_explicit_fallback():
    assert resolve_wfo_policy('4h', usable_is_days=100)['fallback'] is True


def test_coverage_intersection_and_real_fold_generator():
    policy = resolve_wfo_policy('5m', is_from='2026-07-01', is_to='2026-10-31',
                                coverage_from='2026-07-25', coverage_to='2026-09-30')
    assert policy['usable_from'] == '2026-07-25'
    assert policy['usable_to'] == '2026-09-30'
    assert policy['usable_is_days'] == 68
    folds = generate_folds(policy['usable_from'], policy['usable_to'],
                           k_folds=policy['n_folds'], is_days=policy['is_days'],
                           oos_days=policy['oos_days'], purge_days=policy['purge'],
                           embargo_days=policy['embargo'])
    assert len(folds) == policy['n_folds']
    assert all(policy['usable_from'] <= f.is_from <= f.is_to < f.oos_from <= f.oos_to <= policy['usable_to'] for f in folds)
    assert policy['thresholds'] == {'pass_min_profitable_folds': 2, 'pass_median_decay_gt': -0.4,
                                    'warning_min_profitable_folds': 1, 'warning_median_decay_gt': -0.6,
                                    'dsr_warning_max': 0.6, 'dsr_hard_fail_max': 0.2,
                                    'accept_warning': False, 'max_fold_profit_share': None}


def test_coverage_nonoverlap_fails_closed():
    with pytest.raises(ValueError):
        resolve_wfo_policy('5m', is_from='2026-01-01', is_to='2026-01-31',
                           coverage_from='2026-02-01', coverage_to='2026-03-01')


@pytest.mark.parametrize('timeframe', [None, '', '5m/15m', ['5m', '15m']])
def test_ambiguous_timeframe_is_rejected(timeframe):
    with pytest.raises(ValueError):
        resolve_wfo_policy(timeframe, usable_is_days=100)
