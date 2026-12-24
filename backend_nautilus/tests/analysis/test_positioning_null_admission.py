"""Synthetic regression test: S8 12h hold timing null on the 8h decision grid."""
from __future__ import annotations

from datetime import date
import math

import numpy as np
import pytest


def test_timing_null_12h_hold_8h_grid_matches_brute_force_roll():
    from backend_nautilus.analysis.positioning_study.engine import (
        STATUS_SCORED, STATUS_SPLIT_CENSORED, admit_trades,
        sample_null_offsets, timing_null_for_idea,
    )

    n = 120
    step = 480
    hold = 720
    slots_per_day = 3
    start_abs = date(2021, 3, 1).toordinal() * 1440
    slot_abs = np.array([start_abs + i * step for i in range(n)],
                        dtype=np.int64)
    status = np.full(n, STATUS_SCORED, dtype=np.int8)
    status[-2:] = STATUS_SPLIT_CENSORED

    rng = np.random.default_rng(7)
    sides = rng.integers(-1, 2, size=n).astype(np.int8)
    gross_long_bps = rng.normal(0.0, 100.0, size=n).astype(np.float64)
    funding_rate_bps = rng.normal(0.0, 8.0, size=n).astype(np.float64)
    funding_known = rng.random(n) > 0.1

    def mean_for(side_array):
        trades = admit_trades(
            'P1', side_array, slot_abs, hold, status, gross_long_bps,
            funding_known, funding_rate_bps, cost_bps=13.0)
        values = [float(t['net_bps']) for t in trades
                  if t['status'] == 'scored' and t['net_bps'] is not None]
        return float(np.mean(values)) if values else math.nan

    observed = mean_for(sides)
    offsets = sample_null_offsets(n, slots_per_day, 400, 11)
    draw_means = np.array(
        [mean_for(np.roll(sides, int(offset))) for offset in offsets],
        dtype=np.float64)
    finite = draw_means[np.isfinite(draw_means)]
    expected_null_mean = float(finite.mean())
    expected_null_std = float(finite.std(ddof=1))
    expected_p = float(
        (1.0 + int(np.sum(finite >= observed))) / (finite.size + 1.0))

    result = timing_null_for_idea(
        sides, slot_abs, hold, status, gross_long_bps, funding_known,
        funding_rate_bps, cost_bps=13.0, draws=400, seed=11,
        slots_per_day=slots_per_day)

    assert result['valid_draws'] == finite.size
    assert result['observed_bps'] == pytest.approx(observed, rel=1e-12)
    assert result['null_mean_bps'] == pytest.approx(
        expected_null_mean, rel=1e-12)
    assert result['null_std_bps'] == pytest.approx(
        expected_null_std, rel=1e-12)
    assert result['p_value'] == pytest.approx(expected_p, rel=1e-12)
