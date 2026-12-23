"""Behavioral synthetic-only tests for the BTC positioning study."""
from __future__ import annotations

from datetime import date, timedelta
import json
import math
from pathlib import Path
import sys

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / 'scripts' / 'research' / 'positioning_study.py'
MS_MIN = 60_000
EPOCH_ORD = date(1970, 1, 1).toordinal()


def abs_min(day: date, hour: int = 0, minute: int = 0) -> int:
    return day.toordinal() * 1440 + hour * 60 + minute


def abs_ms(day: date, hour: int = 0, minute: int = 0) -> int:
    return (abs_min(day, hour, minute) - EPOCH_ORD * 1440) * MS_MIN


def grid_ms(day: date, hour: int) -> int:
    return abs_ms(day, hour)


# ------------------------------------------------------------------ signals/thresholds


def test_signals_both_sides_and_exact_thresholds():
    from backend_nautilus.analysis.positioning_study.engine import (
        p1_signal, p2_signal, p3_signal, p4_signal,
    )

    assert p1_signal(0.001, 0.001) == 1
    assert p1_signal(0.0010001, 0.001) == 0
    assert p1_signal(None, 0.001) == 0
    assert p1_signal(0.0, None) == 0

    assert p2_signal(10.0, -20.0, 10.0, -20.0) == 1
    assert p2_signal(10.01, -20.0, 10.0, -20.0) == 0
    assert p2_signal(10.0, -19.99, 10.0, -20.0) == 0
    assert p2_signal(None, -20.0, 10.0, -20.0) == 0

    # P3 both sides exactly at the threshold.
    assert p3_signal(80.0, 80.0, 80.0, 80.0, 20.0) == 1
    assert p3_signal(80.0, 20.0, 80.0, 80.0, 20.0) == -1
    assert p3_signal(79.999, 80.0, 80.0, 80.0, 20.0) == 0
    assert p3_signal(80.0, 50.0, 80.0, 80.0, 20.0) == 0
    assert p3_signal(None, 80.0, 80.0, 80.0, 20.0) == 0

    assert p4_signal(1.0, 1.0, 0.0) == 1
    assert p4_signal(0.0, 1.0, 0.0) == -1
    assert p4_signal(0.5, 1.0, 0.0) == 0
    # Degenerate identical thresholds both fire -> fail closed flat.
    assert p4_signal(1.0, 1.0, 1.0) == 0
    assert p4_signal(None, 1.0, 0.0) == 0


def test_causal_threshold_window_excludes_current_and_requires_80pct():
    from backend_nautilus.analysis.positioning_study.engine import (
        threshold_from_history,
    )

    now = abs_min(date(2021, 3, 1))
    history = [
        (now - 180 * 1440, 1.0),  # inclusive lower edge
        (now - 1440, 2.0),
        (now - 2 * 1440, 3.0),
        (now - 3 * 1440, 4.0),
        (now - 4 * 1440, 5.0),
        (now - 5 * 1440, 6.0),
        (now - 6 * 1440, 7.0),
        (now - 7 * 1440, 8.0),
        # Poison: current/future values must be excluded from the trailing window.
        (now, 1_000_000.0),
        (now + 1, 2_000_000.0),
        # Stale beyond 180 days must be excluded.
        (now - 180 * 1440 - 1, -1_000_000.0),
    ]
    out = threshold_from_history(history, now, expected=10, levels=(10, 90))
    assert out is not None
    # 8 valid samples == ceil(0.8 * 10) exactly is enough.
    assert out[10] == pytest.approx(float(np.percentile(
        [1, 2, 3, 4, 5, 6, 7, 8], 10)))
    assert out[90] == pytest.approx(float(np.percentile(
        [1, 2, 3, 4, 5, 6, 7, 8], 90)))

    too_few = threshold_from_history(history[:-2], now, expected=11,
                                     levels=(10,))
    # 8 < ceil(0.8*11)=9
    assert too_few is None
    # Missing/non-finite values are not valid samples.
    with_none = history[:5] + [(now - 10 * 1440, None),
                               (now - 11 * 1440, math.nan)]
    assert threshold_from_history(with_none, now, expected=7,
                                  levels=(50,)) is None


def test_metrics_snapshot_staleness_and_zero_missing():
    from backend_nautilus.analysis.positioning_study.engine import (
        lookup_snapshot, snapshot_field,
    )

    day = date(2021, 3, 1)
    t = abs_min(day, 4, 0)
    stamps = np.array([
        abs_ms(day, 2, 59),  # exactly T-61min: stale
        abs_ms(day, 3, 0),   # T-60min: oldest allowed
        abs_ms(day, 3, 50),  # T-10min: latest allowed
        abs_ms(day, 3, 50) + 300_000,  # T-5min: too fresh
    ], dtype=np.int64)
    idx = lookup_snapshot(stamps, t)
    assert idx == 2
    assert lookup_snapshot(stamps[:1], t) is None
    assert lookup_snapshot(stamps[1:2], t) == 0

    # Boundary exactness: T-60 included, T-60-1ms excluded; T-10 included, +1ms excluded.
    exact = np.array([abs_ms(day, 3, 0) - 1, abs_ms(day, 3, 0),
                      abs_ms(day, 3, 50), abs_ms(day, 3, 50) + 1],
                     dtype=np.int64)
    assert lookup_snapshot(exact, t) == 2
    assert lookup_snapshot(exact[:2], t) == 1
    assert lookup_snapshot(exact[:1], t) is None

    for bad in (0.0, math.nan, math.inf, -1.0):
        cols = {'sum_open_interest': np.array([0.0, 0.0, bad, 1.0],
                                              dtype=np.float64)}
        assert snapshot_field(stamps, cols, t, 'sum_open_interest') is None
    cols = {'sum_open_interest': np.array([0.0, np.nan, 123.0, -1.0],
                                          dtype=np.float64)}
    assert snapshot_field(stamps, cols, t, 'sum_open_interest') == pytest.approx(
        123.0)


def test_imbalance_and_p5_missing_window():
    from backend_nautilus.analysis.positioning_study.engine import (
        compute_imbalance,
    )

    vols = np.array([10.0, 30.0])
    takers = np.array([4.0, 21.0])
    # (2*25 - 40)/40 = 0.25
    assert compute_imbalance(vols, takers) == pytest.approx(0.25)
    # Any missing/invalid minute makes the feature missing.
    assert compute_imbalance(np.array([10.0, np.nan]), takers) is None
    assert compute_imbalance(np.array([0.0, 0.0]), np.array([0.0, 0.0])) is None
    assert compute_imbalance(np.array([10.0]), np.array([11.0])) is None
    assert compute_imbalance(np.array([10.0]), np.array([-1.0])) is None


# ------------------------------------------------------------------ funding


def test_funding_feature_and_trade_sign_boundaries_unknown():
    from backend_nautilus.analysis.positioning_study.engine import (
        funding_feature_at, funding_for_trade, funding_rate_sum,
    )

    d = date(2021, 3, 1)
    rates = {
        grid_ms(d - timedelta(days=1), 16): 0.001,
        grid_ms(d, 0): 0.002,
        grid_ms(d, 8): -0.003,
        grid_ms(d, 16): 0.004,
    }
    # At T=08:00, settlements stamped < 07:59 are prev 16:00, 00:00, prev 08:00.
    t = abs_min(d, 8)
    f = funding_feature_at(t, rates)
    # last three: prev day 08 missing, so feature is missing unless all three exist.
    assert f is None
    rates[grid_ms(d - timedelta(days=1), 8)] = 0.0005
    f = funding_feature_at(t, rates)
    assert f == pytest.approx((0.0005 + 0.001 + 0.002) / 3.0)
    # Current T settlement is excluded by the T-1min cutoff.
    rates_at_8_with_current = dict(rates)
    rates_at_8_with_current[grid_ms(d, 8)] = 99.0
    assert funding_feature_at(t, rates_at_8_with_current) == pytest.approx(f)

    # Trade funding: entry < ts <= exit. Long pays positive rates.
    entry = abs_min(d, 0, 5)
    known, rate_sum = funding_rate_sum(entry, abs_min(d, 12), rates)
    assert known is True and rate_sum == pytest.approx(-0.003)  # only 08:00
    known, bps = funding_for_trade(entry, abs_min(d, 12), rates, side=1)
    assert known is True and bps == pytest.approx(-30.0)
    known, bps_short = funding_for_trade(entry, abs_min(d, 12), rates, side=-1)
    assert known is True and bps_short == pytest.approx(30.0)
    # Entry exactly at settlement excludes it; exit exactly at settlement includes it.
    known, bps = funding_for_trade(abs_min(d, 8), abs_min(d, 8), rates, side=1)
    assert known is True and bps == pytest.approx(0.0)
    known, bps = funding_for_trade(abs_min(d, 8), abs_min(d, 16), rates, side=1)
    assert known is True and bps == pytest.approx(40.0)
    # Missing settlement in interval -> unknown.
    sparse = {grid_ms(d, 8): -0.003}
    known, bps = funding_for_trade(entry, abs_min(d, 12), sparse, side=1)
    assert known is True
    known, bps = funding_for_trade(abs_min(d, 0), abs_min(d, 16),
                                   {grid_ms(d, 8): 0.001}, side=1)
    assert known is False and bps is None


# ------------------------------------------------------------------ admission/null/bootstrap


def test_admission_one_position_both_sides_and_censored_consumes():
    from backend_nautilus.analysis.positioning_study.engine import (
        admit_trades,
    )

    d = date(2021, 3, 1)
    # 4h slots; H=24h => admitted entries must be >= previous entry + 1440.
    slots = [abs_min(d, h) for h in (0, 4, 8, 12, 16, 20)] + [
        abs_min(d + timedelta(days=1), h) for h in (0, 4, 8)]
    sides = [1, -1, 0, 1, 0, 0, -1, 0, 1]
    n = len(slots)
    status = np.ones(n, dtype=np.int8)
    status[3] = 4  # split censored at slot 3 (12:00) -- still consumes admission
    gross_long = np.full(n, 100.0)
    funding_known = np.ones(n, dtype=bool)
    funding_rate = np.full(n, 10.0)
    trades = admit_trades(
        'P3', sides, slots, 1440, status, gross_long, funding_known,
        funding_rate, cost_bps=13.0)
    # Slot 0 admitted (entry00:05, next 24h+00:05). Slot 1..5 rejected.
    # Slot 6 (day+1 00:00) entry day+1 00:05 >= day+1 00:05 => admitted.
    # Slot 8 (day+1 08:00) rejected (< day+2 00:05).
    assert [t['slot'] for t in trades] == [0, 6]
    assert trades[0]['side'] == 1
    assert trades[0]['net_bps'] == pytest.approx(100.0 - 13.0 - 10.0)
    assert trades[1]['side'] == -1
    # short gross = -100; short funding = -10 => net = -100 -13 - (-10) = -103
    assert trades[1]['net_bps'] == pytest.approx(-103.0)

    # Censored admitted trade consumes admission even though net is None.
    status2 = status.copy()
    status2[0] = 4
    sides2 = [1, 0, 0, 0, 0, 0, -1, 0, 0]
    trades2 = admit_trades(
        'P3', sides2, slots, 1440, status2, gross_long, funding_known,
        funding_rate, cost_bps=13.0)
    assert [t['slot'] for t in trades2] == [0, 6]
    assert trades2[0]['status'] == 'split_censored'
    assert trades2[0]['net_bps'] is None
    assert trades2[1]['net_bps'] is not None


def test_planted_signal_plants_and_noise_rejects_discovery_gates():
    from backend_nautilus.analysis.positioning_study.engine import (
        evaluate_discovery_idea_gates, summarize_trades,
    )

    base_day = date(2021, 3, 1)
    traded = []
    for i in range(120):
        entry = abs_min(base_day + timedelta(days=i))
        traded.append({
            'entry_abs': entry, 'side': 1 if i % 2 == 0 else -1,
            'gross_bps': 40.0, 'funding_bps': 2.0,
            'net_bps': 25.0, 'net_11bps': 27.0, 'net_20bps': 18.0,
        })
    stats = summarize_trades(traded, draws=128, seed=7)
    assert stats['scored_trades'] == 120
    assert stats['net_mean_bps'] == pytest.approx(25.0)
    assert stats['long_trades'] == 60 and stats['short_trades'] == 60
    gates = evaluate_discovery_idea_gates(
        'P3', stats, timing_p=0.01, positive_neighbours=4)
    assert gates['survivor'] is True
    assert all(g['status'] == 'PASS' for g in gates['gates'].values())

    noise = []
    for i in range(120):
        entry = abs_min(base_day + timedelta(days=i))
        val = 5.0 if i % 2 == 0 else -7.0
        noise.append({
            'entry_abs': entry, 'side': 1,
            'gross_bps': val + 13.0, 'funding_bps': 0.0,
            'net_bps': val, 'net_11bps': val + 2.0,
            'net_20bps': val - 7.0,
        })
    nstats = summarize_trades(noise, draws=128, seed=7)
    ngates = evaluate_discovery_idea_gates(
        'P3', nstats, timing_p=0.50, positive_neighbours=2)
    assert ngates['survivor'] is False
    assert ngates['gates']['b']['status'] == 'FAIL'


def test_timing_null_offsets_at_least_10_days_and_planted_positive():
    from backend_nautilus.analysis.positioning_study.engine import (
        sample_null_offsets, timing_null_for_idea,
    )

    offsets = sample_null_offsets(n_slots=120, slots_per_day=3, draws=200,
                                  seed=11, min_days=10)
    assert offsets.shape == (200,)
    assert all(min(int(o), 120 - int(o)) >= 30 for o in offsets)

    # 90 days * 3 slots/day: entries at 480-minute spacing.
    # Planted signal exactly on the first five positive days; any circular
    # shift of at least 10 days lands on negative outcomes.
    n_days = 90
    slots_per_day = 3
    n_slots = n_days * slots_per_day
    start = date(2021, 3, 1)
    slot_times = []
    for day_i in range(n_days):
        d = start + timedelta(days=day_i)
        for h in (0, 8, 16):
            slot_times.append(abs_min(d, h))
    gross_long = np.full(n_slots, -100.0, dtype=np.float64)
    sides = np.zeros(n_slots, dtype=np.int8)
    for day_i in range(5):
        for k in range(slots_per_day):
            i = day_i * slots_per_day + k
            gross_long[i] = 100.0
            sides[i] = 1
    status = np.ones(n_slots, dtype=np.int8)
    funding_known = np.ones(n_slots, dtype=bool)
    funding_rate = np.zeros(n_slots, dtype=np.float64)
    result = timing_null_for_idea(
        sides, slot_times, 1440, status, gross_long, funding_known,
        funding_rate, cost_bps=13.0, draws=512, seed=5,
        slots_per_day=slots_per_day, min_days=10)
    assert result['p_value'] is not None
    assert result['p_value'] <= 0.10
    assert result['observed_bps'] is not None
    assert result['mde_bps'] is not None and result['mde_bps'] >= 0


def test_month_block_bootstrap_deterministic_and_p_share():
    from backend_nautilus.analysis.positioning_study.engine import (
        bootstrap_month_blocks,
    )

    records = []
    for i in range(60):
        month = (2021 + i // 12, 1 + i % 12)
        records.append((month, 10.0 + i * 0.1))
    a = bootstrap_month_blocks(records, draws=256, seed=9)
    b = bootstrap_month_blocks(records, draws=256, seed=9)
    c = bootstrap_month_blocks(records, draws=256, seed=10)
    assert a == b
    assert a['p_share_le_zero'] == pytest.approx(0.0)
    assert a['ci_low'] > 0 and a['ci_high'] >= a['ci_low']
    assert c != a
    neg = bootstrap_month_blocks([(m, -v) for m, v in records],
                                 draws=256, seed=9)
    assert neg['p_share_le_zero'] == pytest.approx(1.0)
    empty = bootstrap_month_blocks([], draws=16, seed=1)
    assert empty['ci_low'] is None and empty['p_share_le_zero'] is None


# ------------------------------------------------------------------ P6 pure behavior


def test_p6_state_machine_and_vol_scaling_hand_example():
    from backend_nautilus.analysis.positioning_study.engine import (
        P6State, p6_vol_scale,
    )

    state = P6State(lookbacks=(2,))
    states = []
    for close in [10.0, 12.0, 11.0, 9.0, 11.0, 13.0]:
        snap = state.feed_close(close)
        states.append(snap)
    assert [s['long'][2] for s in states] == [
        False, True, False, False, True, True]
    assert states[1]['stop'][2] == pytest.approx(11.0)
    assert states[2]['stop'][2] is None
    assert states[4]['stop'][2] == pytest.approx(10.0)
    assert states[5]['stop'][2] == pytest.approx(12.0)
    # ensemble mean for one lookback equals its binary state.
    assert states[-1]['ensemble_full'] == pytest.approx(1.0)

    # Vol scaling hand example: 91 closes -> 90 simple returns, high vol >25%.
    closes = [100.0]
    for i in range(90):
        closes.append(closes[-1] * (1.02 if i % 2 == 0 else 0.98))
    returns = np.diff(closes) / np.asarray(closes[:-1])
    ann = float(np.std(returns, ddof=1) * math.sqrt(365.0))
    assert ann > 0.25
    ann_obs, scale = p6_vol_scale(closes)
    assert ann_obs == pytest.approx(ann)
    assert scale == pytest.approx(min(1.0, 0.25 / ann))
    # High vol scales below 1; low vol caps at 1.
    assert p6_vol_scale(closes)[1] < 1.0
    calm = [100.0 + (0.01 if i % 2 else 0.0) for i in range(91)]
    assert p6_vol_scale(calm)[1] <= 1.0
    # Missing or zero vol fails closed to scale 0.
    flat = [100.0] * 91
    assert p6_vol_scale(flat)[1] == 0.0
    assert p6_vol_scale([100.0] * 10)[1] == 0.0

    # Missing close resets state/history.
    snap = state.feed_close(None)
    assert snap['long'][2] is False and snap['exposure'] == 0.0
    assert state.feed_close(12.0)['long'][2] is False  # needs 2 closes again


def test_p6_turnover_funding_and_timing_excess_hand_example():
    from backend_nautilus.analysis.positioning_study.engine import (
        p6_net_returns, p6_performance_stats, p6_timing_excess,
    )

    exposures = [0.5, 1.0, 0.0]
    gross = [0.02, -0.01, 0.03]
    funding = [0.0001, 0.0, -0.0002]
    net = p6_net_returns(exposures, gross, funding, cost_bps=6.5)
    assert net[0] == pytest.approx(0.5 * 0.02 - 0.00065 * 0.5 - 0.5 * 0.0001)
    assert net[1] == pytest.approx(1.0 * -0.01 - 0.00065 * 0.5)
    assert net[2] == pytest.approx(0.0 - 0.00065 * 1.0)
    mean_excess, excess = p6_timing_excess(
        net, exposures, gross, funding)
    buyhold = [gross[i] - funding[i] for i in range(3)]
    mean_exp = np.mean(exposures)
    expected = [net[i] - mean_exp * buyhold[i] for i in range(3)]
    assert excess == pytest.approx(expected)
    assert mean_excess == pytest.approx(float(np.mean(expected)))

    stats = p6_performance_stats(net, exposures)
    assert stats['days'] == 3
    assert stats['net_mean_return'] == pytest.approx(float(np.mean(net)))
    expected_ann = float(np.prod([1.0 + r for r in net]) ** (365.0 / 3.0) - 1.0)
    assert stats['annualized_return'] == pytest.approx(expected_ann)
    expected_sharpe = (float(np.mean(net))
                       / float(np.std(net, ddof=1)) * math.sqrt(365.0))
    assert stats['sharpe'] == pytest.approx(expected_sharpe)
    assert stats['time_in_market'] == pytest.approx(2.0 / 3.0)
    assert stats['turnover'] == pytest.approx(0.5 + 0.5 + 1.0)


def test_p6_neighbour_variants_and_rebalance_threshold():
    from backend_nautilus.analysis.positioning_study.engine import (
        P6State, apply_rebalance_threshold,
    )

    state = P6State()
    # 360 strictly rising closes: every lookback is long; vol scale computed.
    for i in range(1, 361):
        close = 100.0 + i
        if i == 90:
            # add small noise so vol is finite positive near the end
            close = 150.0
        snap = state.feed_close(close)
    assert snap['ensemble_full'] == pytest.approx(1.0)
    assert snap['ensemble_le90'] == pytest.approx(1.0)
    assert snap['ensemble_ge30'] == pytest.approx(1.0)
    assert snap['exposure_vol_off'] == pytest.approx(1.0)
    assert snap['exposure'] == pytest.approx(snap['scale'])

    out = apply_rebalance_threshold([0.05, 0.15, 0.24, 0.10, 0.20], 0.10)
    # 0 -> 0.05 unchanged; |0.15-0|=0.15 rebalance; |0.24-0.15|=0.09 hold;
    # |0.10-0.15|=0.05 hold; |0.20-0.15|=0.05 hold.
    assert out == pytest.approx([0.0, 0.15, 0.15, 0.15, 0.15])


# ------------------------------------------------------------------ gates / Holm


def test_holm_and_confirmation_gate_boundaries():
    from backend_nautilus.analysis.positioning_study.engine import (
        evaluate_confirmation_gates, holm_reject,
    )

    # Standard step-down Holm: sorted .01,.02,.03,.04; m=4 thresholds
    # .0125,.0167,.025,.05 -> rejects first .01, then .02 > .0167 stops all.
    assert holm_reject([0.01, 0.02, 0.03, 0.04], 0.05) == [
        True, False, False, False]
    assert holm_reject([0.001, 0.005, 0.02, 0.04], 0.05) == [
        True, True, True, True]
    # Equality boundary <= at rank 1 of m=4 (alpha/4) and m=1 (alpha).
    assert holm_reject([0.0125, 0.02, 0.03, 0.04], 0.05) == [
        True, False, False, False]
    assert holm_reject([0.012500001, 0.02, 0.03, 0.04], 0.05) == [
        False, False, False, False]
    assert holm_reject([0.05], 0.05) == [True]
    assert holm_reject([0.050000001], 0.05) == [False]

    def rec(**kw):
        base = {
            'stats': {
                'scored_trades': 60, 'net_mean_bps': 1.0,
                'remove_top5_mean_bps': 0.5,
                'annualized_return': 0.2,
                'remove_best1_annualized_return': 0.1,
                'timing_excess_mean_bps': 2.0,
            },
            'timing_p': 0.01, 'bootstrap_p': 0.01,
            'positive_neighbours': 3,
        }
        base.update(kw)
        return base

    ok = evaluate_confirmation_gates({'P1': rec()}, alpha=0.05)
    assert ok['ideas']['P1']['verdict'] == 'CONFIRMED'
    assert all(g['status'] == 'PASS'
               for g in ok['ideas']['P1']['gates'].values())

    # Boundaries: 59 trades fails a; zero mean fails b; neighbour 2 fails e.
    for key, change in [
        ('a', {'stats': {**rec()['stats'], 'scored_trades': 59}}),
        ('b', {'stats': {**rec()['stats'], 'net_mean_bps': 0.0}}),
        ('d', {'stats': {**rec()['stats'], 'remove_top5_mean_bps': 0.0}}),
        ('e', {'positive_neighbours': 2}),
    ]:
        bad = evaluate_confirmation_gates({key.upper() if False else 'P1': rec(**change)})
        assert bad['ideas']['P1']['verdict'] == 'NOT CONFIRMED'
        assert bad['ideas']['P1']['gates'][key]['status'] == 'FAIL'

    # Holm family includes both p-values for each survivor: with 2 survivors
    # 4 p-values, .02 fails (sorted .02,.02,.02,.02 threshold .0125).
    two = evaluate_confirmation_gates(
        {'P1': rec(timing_p=0.02, bootstrap_p=0.02),
         'P2': rec(timing_p=0.02, bootstrap_p=0.02)}, alpha=0.05)
    assert two['ideas']['P1']['gates']['c']['status'] == 'FAIL'
    assert two['ideas']['P2']['gates']['c']['status'] == 'FAIL'

    # P6 boundaries: 700 days inclusive; annualized and timing excess both >0;
    # remove best 1% annualized >0.
    p6ok = evaluate_confirmation_gates({'P6': rec(stats={
        **rec()['stats'], 'scored_trades': 700,
    })})
    assert p6ok['ideas']['P6']['verdict'] == 'CONFIRMED'
    p6bad = evaluate_confirmation_gates({'P6': rec(stats={
        **rec()['stats'], 'scored_trades': 699,
    })})
    assert p6bad['ideas']['P6']['gates']['a']['status'] == 'FAIL'


def test_discovery_gate_boundaries_and_p4_insufficient_label():
    from backend_nautilus.analysis.positioning_study.engine import (
        evaluate_discovery_idea_gates,
    )

    stats = {
        'scored_trades': 80, 'net_mean_bps': 0.0001,
        'annualized_return': 0.1, 'timing_excess_mean_bps': 0.1,
    }
    ok = evaluate_discovery_idea_gates(
        'P1', stats, timing_p=0.10, positive_neighbours=3)
    assert ok['survivor'] is True

    for key, kw in [
        ('a', {'stats': {**stats, 'scored_trades': 79}}),
        ('b', {'stats': {**stats, 'net_mean_bps': 0.0}}),
        ('c', {'timing_p': 0.1000001}),
        ('d', {'positive_neighbours': 2}),
    ]:
        base = {'stats': stats, 'timing_p': 0.05, 'positive_neighbours': 4}
        base.update(kw)
        res = evaluate_discovery_idea_gates('P1', **base)
        assert res['survivor'] is False
        assert res['gates'][key]['status'] == 'FAIL'

    # P4 only gate (a) failing is labelled INSUFFICIENT DATA, not survivor.
    p4 = evaluate_discovery_idea_gates(
        'P4', {**stats, 'scored_trades': 0}, timing_p=0.01,
        positive_neighbours=4)
    assert p4['survivor'] is False
    assert p4['label'] == 'INSUFFICIENT DATA'

    p6 = evaluate_discovery_idea_gates(
        'P6', {'scored_trades': 700, 'annualized_return': 0.01,
               'timing_excess_mean_bps': 0.01},
        timing_p=0.10, positive_neighbours=3)
    assert p6['survivor'] is True


# ------------------------------------------------------------------ CLI / stage boundary / determinism


def _write_minimal_metrics(path: Path, rows=()):
    data = {
        'ts': np.array([r[0] for r in rows], dtype=np.int64),
        'sum_open_interest': np.array([r[1] for r in rows], dtype=np.float64),
        'sum_open_interest_value': np.array([r[2] for r in rows], dtype=np.float64),
        'count_toptrader_long_short_ratio': np.array([r[3] for r in rows], dtype=np.float64),
        'sum_toptrader_long_short_ratio': np.array([r[4] for r in rows], dtype=np.float64),
        'count_long_short_ratio': np.array([r[5] for r in rows], dtype=np.float64),
        'sum_taker_long_short_vol_ratio': np.array([r[6] for r in rows], dtype=np.float64),
    }
    pq.write_table(pa.table(data), path)
    return path


def _write_minimal_hourly(path: Path, rows=()):
    ts = np.array([r[0] for r in rows], dtype=np.int64)
    n = len(ts)
    data = {
        'open_time': ts,
        'open': np.array([r[1] for r in rows], dtype=np.float64) if rows else np.empty(0),
        'high': np.array([r[1] for r in rows], dtype=np.float64) if rows else np.empty(0),
        'low': np.array([r[1] for r in rows], dtype=np.float64) if rows else np.empty(0),
        'close': np.array([r[1] for r in rows], dtype=np.float64) if rows else np.empty(0),
        'volume': np.array([r[2] for r in rows], dtype=np.float64) if rows else np.empty(0),
        'close_time': ts + 3_599_999 if n else np.empty(0, dtype=np.int64),
        'quote_volume': np.array([r[2] for r in rows], dtype=np.float64) if rows else np.empty(0),
        'trades': np.zeros(n, dtype=np.int64),
        'taker_buy_volume': np.array([r[3] for r in rows], dtype=np.float64) if rows else np.empty(0),
        'taker_buy_quote_volume': np.array([r[3] for r in rows], dtype=np.float64) if rows else np.empty(0),
    }
    pq.write_table(pa.table(data), path)
    return path


def _make_minimal_fixture(tmp_path: Path, *, poison_2024: bool = False):
    data = tmp_path / 'data'
    (data / 'btcusdt' / 'klines_1m').mkdir(parents=True, exist_ok=True)
    extra = tmp_path / 'extra'
    extra.mkdir(exist_ok=True)
    spot_pre = tmp_path / 'spot_pre'
    spot_pre.mkdir(exist_ok=True)
    # Minimal but schema-valid files; no real historical outcomes involved.
    _write_minimal_metrics(tmp_path / 'metrics.parquet')
    _write_minimal_hourly(tmp_path / 'premium.parquet')
    _write_minimal_hourly(tmp_path / 'spot1h.parquet')
    (tmp_path / 'funding.json').write_text(json.dumps({
        'schema_version': 1,
        'rows': [[grid_ms(date(2021, 3, 1), 0), 0.0001]],
    }), encoding='utf-8')
    if poison_2024:
        # Poisoned post-cutoff rows/files: discovery must never see them.
        _write_minimal_metrics(tmp_path / 'metrics.parquet', [
            (abs_ms(date(2024, 1, 2), 0, 0), 999_999.0, 999_999.0,
             999.0, 999.0, 999.0, 999.0),
        ])
        _write_minimal_hourly(tmp_path / 'spot1h.parquet', [
            (abs_ms(date(2024, 1, 2), 0, 0), 99_999.0, 10.0, 4.0),
        ])
        _write_minimal_hourly(tmp_path / 'premium.parquet', [
            (abs_ms(date(2024, 1, 2), 0, 0), 99_999.0, 10.0, 4.0),
        ])
        (tmp_path / 'funding.json').write_text(json.dumps({
            'schema_version': 1,
            'rows': [
                [grid_ms(date(2021, 3, 1), 0), 0.0001],
                [grid_ms(date(2024, 1, 2), 0), 0.0099],
            ],
        }), encoding='utf-8')
    return {
        'data': data, 'extra': extra, 'spot_pre': spot_pre,
        'metrics': tmp_path / 'metrics.parquet',
        'funding': tmp_path / 'funding.json',
        'premium': tmp_path / 'premium.parquet',
        'spot1h': tmp_path / 'spot1h.parquet',
    }


def _run_cli(args, cwd=ROOT):
    import subprocess
    cmd = [sys.executable, '-B', str(SCRIPT), *map(str, args)]
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True,
                          text=True, timeout=120)


def _discovery_args(fx, out):
    return [
        '--stage', 'discovery',
        '--data-dir', fx['data'],
        '--extra-klines-dir', fx['extra'],
        '--metrics-file', fx['metrics'],
        '--funding-file', fx['funding'],
        '--premium-file', fx['premium'],
        '--spot-1h-file', fx['spot1h'],
        '--spot-prehistory-dir', fx['spot_pre'],
        '--output', out,
        '--bootstrap-draws', '32',
        '--timing-null-draws', '32',
    ]


def test_discovery_stage_boundary_poison_and_determinism(tmp_path):
    fx = _make_minimal_fixture(tmp_path, poison_2024=False)
    out1 = tmp_path / 'out1'
    res1 = _run_cli(_discovery_args(fx, out1))
    assert res1.returncode == 0, res1.stderr
    assert res1.stdout.strip()
    out2 = tmp_path / 'out2'
    res2 = _run_cli(_discovery_args(fx, out2))
    assert res2.returncode == 0, res2.stderr
    expected = ['SUMMARY.md', 'gates.json', 'trades.csv', 'per_year.csv',
                'neighbours.csv', 'null.csv', 'coverage.csv']
    for name in expected:
        assert (out1 / name).read_bytes() == (out2 / name).read_bytes()

    # Poison every 2024 input; discovery bytes must remain identical.
    fx_poison = _make_minimal_fixture(tmp_path, poison_2024=True)
    out3 = tmp_path / 'out3'
    res3 = _run_cli(_discovery_args(fx_poison, out3))
    assert res3.returncode == 0, res3.stderr
    for name in expected:
        assert (out1 / name).read_bytes() == (out3 / name).read_bytes()


def test_confirmation_refusal_paths_and_cli_bad_inputs(tmp_path):
    fx = _make_minimal_fixture(tmp_path)
    out = tmp_path / 'disc'
    res = _run_cli(_discovery_args(fx, out))
    assert res.returncode == 0, res.stderr
    gates = json.loads((out / 'gates.json').read_text(encoding='utf-8'))
    assert gates['survivors'] == []

    conf_out = tmp_path / 'conf'
    conf_args = [
        '--stage', 'confirmation', '--discovery-dir', out,
        '--data-dir', fx['data'], '--extra-klines-dir', fx['extra'],
        '--metrics-file', fx['metrics'], '--funding-file', fx['funding'],
        '--premium-file', fx['premium'], '--spot-1h-file', fx['spot1h'],
        '--spot-prehistory-dir', fx['spot_pre'], '--output', conf_out,
        '--bootstrap-draws', '32', '--timing-null-draws', '32',
    ]
    refused = _run_cli(conf_args)
    assert refused.returncode == 2
    assert refused.stdout == ''
    assert not conf_out.exists()

    # Simulate a survivor but with mismatched fingerprints.
    gates['survivors'] = ['P1']
    gates.setdefault('ideas', {})['P1'] = {
        'name': 'funding_neg_long', 'survivor': True}
    gates.setdefault('fingerprints', {})['input_sha256'] = '0' * 64
    (out / 'gates.json').write_text(json.dumps(gates), encoding='utf-8')
    mismatch = _run_cli(conf_args)
    assert mismatch.returncode == 2 and mismatch.stdout == ''
    assert not conf_out.exists()

    # Missing --discovery-dir in confirmation is exit 2 with empty stdout.
    no_disc = list(conf_args)
    i = no_disc.index('--discovery-dir')
    del no_disc[i:i + 2]
    bad = _run_cli(no_disc)
    assert bad.returncode == 2 and bad.stdout == ''
    assert not conf_out.exists()

    # Bad stage / missing input file -> exit 2 empty stdout no output.
    bad_out = tmp_path / 'bad_out'
    args = _discovery_args(fx, bad_out)
    args[args.index('--metrics-file') + 1] = tmp_path / 'missing.parquet'
    missing = _run_cli(args)
    assert missing.returncode == 2 and missing.stdout == ''
    assert not bad_out.exists()

def test_report_outputs_include_cost_sensitivity_columns_and_prices(tmp_path):
    from backend_nautilus.analysis.positioning_study.models import (
        Config, StudyResult,
    )
    from backend_nautilus.analysis.positioning_study.report import write_outputs

    result = StudyResult(
        stage='discovery', config=Config(),
        gates_payload={'stage': 'discovery', 'ideas': {}},
        summary='# Summary\n',
        trades_rows=[{
            'stage': 'discovery', 'row_kind': 'trade', 'idea': 'P1',
            'side': 1, 'status': 'scored', 'entry_price': 101.5,
            'exit_price': 110.25, 'gross_bps': 862.0, 'net_bps': 800.0,
        }],
        per_year_rows=[{
            'stage': 'discovery', 'idea': 'P1', 'name': 'funding_neg_long',
            'year': 2021, 'scored_trades': 10, 'net_mean_bps': 5.0,
            'net_11bps_mean_bps': 7.0, 'net_20bps_mean_bps': -2.0,
        }],
        neighbours_rows=[], null_rows=[], coverage_rows=[],
    )
    out = tmp_path / 'report'
    write_outputs(result, out)
    for name in ('trades.csv', 'per_year.csv'):
        assert (out / name).is_file()
    trades_lines = (out / 'trades.csv').read_text(encoding='utf-8').splitlines()
    header = trades_lines[0].split(',')
    row = trades_lines[1].split(',')
    assert row[header.index('entry_price')] == '101.5'
    assert row[header.index('exit_price')] == '110.25'
    year_lines = (out / 'per_year.csv').read_text(encoding='utf-8').splitlines()
    yheader = year_lines[0].split(',')
    yrow = year_lines[1].split(',')
    assert 'net_11bps_mean_bps' in yheader
    assert 'net_20bps_mean_bps' in yheader
    assert yrow[yheader.index('net_11bps_mean_bps')] == '7'
    assert yrow[yheader.index('net_20bps_mean_bps')] == '-2'


def test_outcome_table_and_admitted_trade_carry_entry_exit_prices():
    from backend_nautilus.analysis.positioning_study.engine import (
        STATUS_SCORED, _OutcomeTable, admit_trades, _finalize_outcome,
        _trade_row,
    )

    table = _OutcomeTable.create(2)
    table.status[0] = STATUS_SCORED
    entry_abs = abs_min(date(2021, 3, 1), 0, 5)
    exit_abs = entry_abs + 720
    table.gross_long[0] = 1000.0
    table.funding_known[0] = True
    table.funding_rate_bps[0] = 0.0
    # Supply prices through the same outcome table fields the engine will use.
    table.entry_price[0] = 101.5
    table.exit_price[0] = 112.0
    slots = [abs_min(date(2021, 3, 1), 0)]
    trades = admit_trades(
        'P1', [1], slots, 720, table.status, table.gross_long,
        table.funding_known, table.funding_rate_bps, cost_bps=13.0,
        entry_prices=table.entry_price, exit_prices=table.exit_price)
    assert trades[0]['entry_price'] == pytest.approx(101.5)
    assert trades[0]['exit_price'] == pytest.approx(112.0)
    row = _trade_row(trades[0], 'discovery', 'P1')
    assert row['entry_price'] == pytest.approx(101.5)
    assert row['exit_price'] == pytest.approx(112.0)


def test_confirmation_refuses_survivor_list_mismatch_with_stored_gates(tmp_path):
    fx = _make_minimal_fixture(tmp_path)
    out = tmp_path / 'disc'
    res = _run_cli(_discovery_args(fx, out))
    assert res.returncode == 0, res.stderr
    gates_path = out / 'gates.json'
    original = json.loads(gates_path.read_text(encoding='utf-8'))
    assert original['survivors'] == []

    conf_out = tmp_path / 'conf'
    conf_args = [
        '--stage', 'confirmation', '--discovery-dir', out,
        '--data-dir', fx['data'], '--extra-klines-dir', fx['extra'],
        '--metrics-file', fx['metrics'], '--funding-file', fx['funding'],
        '--premium-file', fx['premium'], '--spot-1h-file', fx['spot1h'],
        '--spot-prehistory-dir', fx['spot_pre'], '--output', conf_out,
        '--bootstrap-draws', '32', '--timing-null-draws', '32',
    ]
    # Claimed survivor P1 while its stored gates are FAIL: refuse before run.
    tampered = json.loads(json.dumps(original))
    tampered['survivors'] = ['P1']
    gates_path.write_text(json.dumps(tampered), encoding='utf-8')
    refused = _run_cli(conf_args)
    assert refused.returncode == 2 and refused.stdout == ''
    assert not conf_out.exists()

    # Flip P1 stored gates to all PASS but hide it from the survivor list.
    tampered = json.loads(json.dumps(original))
    for gate in tampered['ideas']['P1']['gates'].values():
        gate['status'] = 'PASS'
    tampered['ideas']['P1']['survivor'] = True
    tampered['survivors'] = []
    gates_path.write_text(json.dumps(tampered), encoding='utf-8')
    hidden = _run_cli(conf_args)
    assert hidden.returncode == 2 and hidden.stdout == ''
    assert not conf_out.exists()
