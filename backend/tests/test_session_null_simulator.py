"""Deterministic, no-lookahead whole-bar null simulation."""
from datetime import date, timedelta

import numpy as np
import pytest

from backend.probability.events.session_null import simulate_null, placebo_levels, realized_volatility


def pool(n):
    bars = np.empty((n, 288, 3))
    bars[:, :, 0] = 0.001
    bars[:, :, 1] = 0.002
    bars[:, :, 2] = -0.002
    return bars


def dates(n):
    return [(date(2025, 3, 2) - timedelta(days=i + 1)).isoformat() for i in range(n)]


def test_pool_boundary_and_determinism():
    args = dict(day='2025-03-02', block='0', state='inside|inside|inside',
                slot=100, start=100., levels=(90., 100., 110.), variant='M1', k=200)
    assert simulate_null(pool(39), pool_dates=dates(39), **args) is None
    assert simulate_null(pool(40), pool_dates=dates(40), **args) == simulate_null(pool(40), pool_dates=dates(40), **args)


def test_future_day_rejected():
    args = dict(day='2025-03-02', block='0', state='inside|inside|inside',
                slot=100, start=100., levels=(90., 100., 110.), variant='M1', k=200)
    with pytest.raises(AssertionError):
        simulate_null(pool(40), pool_dates=['2025-03-02'] * 40, **args)


def test_realized_volatility_uses_last_144_log_returns():
    returns = np.linspace(-0.02, 0.03, 145)
    assert realized_volatility(returns) == pytest.approx(np.std(returns[-144:]))
    assert realized_volatility(returns[:143]) is None
    assert realized_volatility(np.full(144, np.nan)) is None


def test_placebo_is_seeded_common_shift():
    levels = (90., 100., 110.)
    a = placebo_levels(levels, '2025-03-02', 42)
    assert a == placebo_levels(levels, '2025-03-02', 42)
    shifts = [a[i] - levels[i] for i in range(3)]
    assert shifts[0] == pytest.approx(shifts[1]) == pytest.approx(shifts[2])
    assert 10 <= abs(shifts[0]) <= 40
