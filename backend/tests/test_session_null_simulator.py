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


def test_day_remainder_variants_follow_one_real_day_or_its_mirror():
    from backend.probability.events import session_null
    bars = np.zeros((40, 288, 3))
    for d in range(40):
        bars[d, :, 0] = 0.001 * (d + 1)
        bars[d, :, 1] = 0.0015 * (d + 1)
        bars[d, :, 2] = -0.0005 * (d + 1)
    seen = []
    original = session_null.evaluate_paths
    session_null.evaluate_paths = lambda closes, highs, lows, levels: seen.append((closes, highs, lows)) or {}
    try:
        simulate_null(bars, pool_dates=dates(40), day='2025-03-02', block='3', state='inside|inside|inside',
                      slot=280, start=100., levels=(90., 100., 110.), variant='M3', k=50)
    finally:
        session_null.evaluate_paths = original
    closes, highs, lows = seen[0]
    steps = np.log(closes / 100.)
    for path in range(50):
        moves = np.diff(np.concatenate(([0.], steps[path])))
        assert np.allclose(moves, moves[0])
        rate = abs(moves[0]) / 0.001
        assert np.isclose(rate, round(rate)) and 1 <= round(rate) <= 40
        if moves[0] < 0:
            opens = np.concatenate(([100.], closes[path, :-1]))
            assert np.allclose(np.log(highs[path] / opens), 0.0005 * round(rate))
    assert (steps[:, 0] < 0).any() and (steps[:, 0] > 0).any()


def test_m4_scales_the_day_remainder_by_recent_volatility():
    args = dict(day='2025-03-02', block='0', state='inside|inside|inside', slot=100, start=100.,
                levels=(99.9, 100., 100.1), k=100)
    vols = [0.01] * 40
    calm = simulate_null(pool(40), pool_dates=dates(40), variant='M4', recent_vol=0.000001, pool_vols=vols, **args)
    wild = simulate_null(pool(40), pool_dates=dates(40), variant='M4', recent_vol=0.01, pool_vols=vols, **args)
    assert calm['reach_inside'] == 1.0 and wild['reach_above'] + wild['reach_below'] > calm['reach_above'] + calm['reach_below']
