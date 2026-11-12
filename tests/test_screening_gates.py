from datetime import date, datetime, timedelta, timezone

import pytest

from backend.generator.screening_gates import ScreeningGateConfig, evaluate_screening


START = date(2024, 1, 1)


ECONOMIC = ScreeningGateConfig(economic_floor_enabled=True)


def verdict(days, count, timestamps=None, pf=1.5, dd=10.0, config=None):
    return evaluate_screening(count, timestamps, pf, dd, START, START + timedelta(days=days - 1), config or ECONOMIC)


@pytest.mark.parametrize('days,minimum', [(10, 5), (30, 5), (300, 45)])
def test_minimum_boundary(days, minimum):
    assert verdict(days, minimum).verdict == 'candidate'
    result = verdict(days, minimum - 1)
    assert (result.verdict, result.failed_tier, result.rule, result.observed, result.required, result.window_days) == ('rejected', 'activity', 'min_trades', minimum - 1, minimum, days)


def test_single_trade_rejected():
    assert verdict(10, 1).rule == 'min_trades'


@pytest.mark.parametrize('days', [10, 300])
def test_maximum_boundary(days):
    assert verdict(days, 30 * days).verdict == 'candidate'
    result = verdict(days, 30 * days + 1)
    assert (result.rule, result.observed, result.required) == ('max_trades', 30 * days + 1, 30 * days)


@pytest.mark.parametrize('days,count,offsets', [(10, 5, [0, 1, 2]), (300, 45, [0, 30, 60]), (1, 5, [0])])
def test_coverage_boundary(days, count, offsets):
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    times = [base + timedelta(days=i) for i in offsets]
    assert verdict(days, count, times).verdict == 'candidate'
    result = verdict(days, count, times[:-1])
    assert (result.failed_tier, result.rule, result.observed, result.required) == ('activity', 'active_buckets', len(offsets) - 1, len(offsets))


def test_unavailable_coverage_and_low_sample():
    result = verdict(10, 19, None, pf=0, dd=100)
    assert result.verdict == 'candidate'
    assert result.coverage_unavailable and result.low_sample


def test_economic_boundaries():
    assert verdict(10, 20, pf=0.85, dd=40).verdict == 'candidate'
    result = verdict(10, 20, pf=0.849, dd=40)
    assert (result.failed_tier, result.rule, result.observed, result.required) == ('economic', 'min_profit_factor', 0.849, 0.85)
    result = verdict(10, 20, pf=0.85, dd=40.01)
    assert (result.failed_tier, result.rule, result.observed, result.required) == ('economic', 'max_drawdown_pct', 40.01, 40.0)


def test_custom_config():
    config = ScreeningGateConfig(economic_floor_enabled=True, min_trades_floor=2, min_trades_per_day=0, max_trades_per_day=2, economic_min_sample=2, min_profit_factor_floor=1.2, max_drawdown_pct_ceiling=20, min_active_bucket_pct=0.5)
    assert verdict(1, 2, pf=1.2, dd=20, config=config).verdict == 'candidate'
    assert verdict(1, 1, config=config).required == 2
    assert verdict(1, 3, config=config).rule == 'max_trades'


def test_infinite_profit_factor_is_not_rejected():
    assert verdict(10, 20, pf=float('inf'), dd=5).verdict == 'candidate'


def test_nan_profit_factor_is_rejected():
    result = verdict(10, 20, pf=float('nan'), dd=5)
    assert (result.failed_tier, result.rule) == ('economic', 'min_profit_factor')


def test_economic_floor_is_off_by_default():
    result = verdict(10, 50, pf=0.1, dd=95, config=ScreeningGateConfig())
    assert result.verdict == 'candidate'
    assert result.low_sample is False


def test_operator_minimum_replaces_the_window_relative_minimum():
    config = ScreeningGateConfig(min_trades_override=10)
    assert verdict(300, 10, config=config).verdict == 'candidate'
    result = verdict(300, 9, config=config)
    assert (result.rule, result.observed, result.required) == ('min_trades', 9, 10)
    assert verdict(10, 9, config=config).rule == 'min_trades'


def test_zero_override_means_auto():
    config = ScreeningGateConfig(min_trades_override=0)
    assert verdict(300, 44, config=config).required == 45
