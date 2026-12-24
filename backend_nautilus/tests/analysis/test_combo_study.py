"""Synthetic-only behavioral tests for the BTC four-signal combo study.

No real historical outcome is computed or inspected here.
"""
from __future__ import annotations

import csv
from datetime import date, timedelta
import json
import math
from pathlib import Path
import subprocess
import sys

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / 'scripts' / 'research' / 'combo_study.py'
MS_MIN = 60_000
MS_HOUR = 3_600_000
MS_DAY = 86_400_000
EPOCH_ORD = date(1970, 1, 1).toordinal()


def abs_min(day: date, hour: int = 0, minute: int = 0) -> int:
    return day.toordinal() * 1440 + hour * 60 + minute


def abs_ms(day: date, hour: int = 0, minute: int = 0) -> int:
    return (abs_min(day, hour, minute) - EPOCH_ORD * 1440) * MS_MIN


def ms_to_abs(ms: int) -> int:
    return ms // MS_MIN + EPOCH_ORD * 1440


def utc_ms(day: date, hour: int = 0, minute: int = 0) -> int:
    from datetime import datetime, timezone
    dt = datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


# ------------------------------------------------------------------ helpers


def _empty_schedule(component: str, n_days: int):
    from backend_nautilus.analysis.combo_study.portfolio import (
        COMPONENT_SPECS, ComponentSchedule,
    )
    m = COMPONENT_SPECS[component].slots_per_day
    return ComponentSchedule(
        component=component,
        sides=np.zeros((n_days, m), dtype=np.int8),
        status=np.zeros((n_days, m), dtype=np.int8),
        funding_known=np.zeros((n_days, m), dtype=bool),
    )


def _schedules(n_days: int):
    return {c: _empty_schedule(c, n_days) for c in ('C1', 'C2', 'C3', 'C4')}


def _set_trade(sched, component: str, day_index: int, slot: int,
               side: int, *, status: int = 1, funding_known: bool = True):
    item = sched[component]
    item.sides[day_index, slot] = side
    item.status[day_index, slot] = status
    item.funding_known[day_index, slot] = funding_known


def _flat_prices(n_days: int, price: float = 100.0, *, include_last_end=True):
    """Boundary price grid shape (n_days, 8), default flat and consistent."""
    rows = n_days + (1 if include_last_end else 0)
    starts = np.full(rows, float(price))
    out = np.empty((n_days, 8), dtype=np.float64)
    for d in range(n_days):
        out[d, :7] = starts[d]
        out[d, 7] = starts[d + 1]
    return out


def _rates(n_days: int, rate: float = 0.0):
    return np.full((n_days, 3), float(rate), dtype=np.float64)


BASE_DAY = date(2021, 3, 1)


# ------------------------------------------------------------------ signals


def test_component_signal_rules_thresholds_and_missing_are_zero():
    from backend_nautilus.analysis.combo_study.signals import (
        SignalInputs, evaluate_component_signal,
    )
    from backend_nautilus.analysis.external_study.inputs import HourlyCloseRows
    from backend_nautilus.analysis.positioning_study.inputs import MetricSeries

    day = date(2021, 6, 1)
    T = abs_min(day, 0)

    # C1: long only on strict close > previous 20-day high.
    prior = [(100.0, 101.0, 99.0, 100.0)] * 20
    high_bar = (100.0, 102.0, 99.0, 103.0)
    d = evaluate_component_signal(
        'C1', T, SignalInputs(prior_daily_bars=prior,
                              decision_daily_bar=high_bar))
    assert d.feature == pytest.approx(103.0)
    assert d.thresholds == {'high_20': 101.0, 'low_20': 99.0}
    assert d.side == 1 and d.valid and d.reason == 'signal_long'
    # Equality is not a breakout; down-break never shorts C1.
    eq = evaluate_component_signal(
        'C1', T, SignalInputs(prior_daily_bars=prior,
                              decision_daily_bar=(100.0, 101.0, 99.0, 101.0)))
    assert eq.side == 0 and eq.valid
    down = evaluate_component_signal(
        'C1', T, SignalInputs(prior_daily_bars=prior,
                              decision_daily_bar=(100.0, 101.0, 99.0, 98.0)))
    assert down.side == 0
    # Missing/short history -> zero with explicit validity reason.
    short = evaluate_component_signal(
        'C1', T, SignalInputs(prior_daily_bars=prior[:19],
                              decision_daily_bar=high_bar))
    assert short.side == 0 and not short.valid
    assert short.reason == 'state_not_ready'
    missing = evaluate_component_signal(
        'C1', T, SignalInputs(prior_daily_bars=prior,
                              decision_daily_bar=None))
    assert missing.side == 0 and not missing.valid
    # Not a decision slot for C1.
    off = evaluate_component_signal(
        'C1', T + 60, SignalInputs(prior_daily_bars=prior,
                                   decision_daily_bar=high_bar))
    assert off.side == 0 and off.reason == 'not_decision_slot'

    # C2: funding feature uses last 3 settlements strictly < T-1min.
    T2 = abs_min(day, 8)
    rates = {
        abs_ms(day - timedelta(days=1), 8): 0.001,
        abs_ms(day - timedelta(days=1), 16): 0.001,
        abs_ms(day, 0): 0.001,
        abs_ms(day, 8): 0.999,  # at T excluded by T-1min cutoff
    }
    # history has 432 finite samples (> = 80% of 540) all 0.002.
    hist = [(T2 - 480 * (i + 1), 0.002) for i in range(432)]
    d = evaluate_component_signal(
        'C2', T2, SignalInputs(funding_rates=rates, history=hist))
    assert d.feature == pytest.approx(0.001)
    assert d.thresholds == {'p10': pytest.approx(0.002)}
    assert d.side == 1 and d.valid
    # Missing one of the three settlements -> missing feature = 0.
    del rates[abs_ms(day - timedelta(days=1), 16)]
    miss = evaluate_component_signal(
        'C2', T2, SignalInputs(funding_rates=rates, history=hist))
    assert miss.side == 0 and not miss.valid
    assert miss.reason == 'feature_missing'
    # Too few finite history samples -> threshold unavailable = 0.
    few = evaluate_component_signal(
        'C2', T2, SignalInputs(
            funding_rates={abs_ms(day - timedelta(days=1), 8): 0.001,
                           abs_ms(day - timedelta(days=1), 16): 0.001,
                           abs_ms(day, 0): 0.001},
            history=hist[:431]))
    assert few.side == 0 and not few.valid
    assert few.reason == 'threshold_unavailable'
    # Off-schedule hour.
    assert evaluate_component_signal(
        'C2', abs_min(day, 4), SignalInputs(funding_rates={}, history=hist)
    ).side == 0

    # C3: P4 log ratio d; both sides at inclusive thresholds.
    T3 = abs_min(day, 4)
    ts = np.array([abs_ms(day, 3, 50), abs_ms(day, 3, 51)], dtype=np.int64)
    cols = {
        'sum_toptrader_long_short_ratio': np.array([math.e, 1.0]),
        'count_long_short_ratio': np.array([1.0, 1.0]),
    }
    metrics = MetricSeries(ts, cols)
    hist3 = [(T3 - 240 * (i + 1), 0.0) for i in range(864)]
    d = evaluate_component_signal(
        'C3', T3, SignalInputs(metrics=metrics, history=hist3))
    assert d.feature == pytest.approx(1.0)
    assert d.side == 1 and d.valid
    # degenerate equal thresholds both fire -> 0.
    same_hist = [(T3 - 240 * (i + 1), 1.0) for i in range(864)]
    deg = evaluate_component_signal(
        'C3', T3, SignalInputs(metrics=metrics, history=same_hist))
    assert deg.side == 0 and deg.valid
    # missing metrics -> 0 reason feature_missing.
    miss3 = evaluate_component_signal(
        'C3', T3, SignalInputs(metrics=None, history=hist3))
    assert miss3.side == 0 and not miss3.valid
    assert miss3.reason == 'feature_missing'

    # C4: Q1 coinbase premium; thresholds p10/p90, missing feature = 0.
    T4 = abs_min(day, 4)
    T4_ms = abs_ms(day, 4)
    spot = {}
    coin = {}
    for h in range(1, 169):
        stamp = T4_ms - h * MS_HOUR
        spot[stamp] = 100.0
        coin[stamp] = 100.0 * (1.0 + (0.001 if h <= 24 else 0.0005))
    d = evaluate_component_signal(
        'C4', T4, SignalInputs(
            coinbase=HourlyCloseRows(coin), spot=HourlyCloseRows(spot),
            history=[(T4 - 240 * (i + 1), 0.0) for i in range(864)]))
    assert d.feature is not None and d.feature > 0
    assert d.side in (0, 1, -1) and d.valid
    assert d.thresholds is not None
    assert set(d.thresholds) == {'p10', 'p90'}
    miss4 = evaluate_component_signal(
        'C4', T4, SignalInputs(
            coinbase=HourlyCloseRows({}), spot=HourlyCloseRows(spot),
            history=[(T4 - 240 * (i + 1), 0.0) for i in range(864)]))
    assert miss4.side == 0 and not miss4.valid
    assert miss4.reason == 'feature_missing'


def test_c1_matches_swing_horizon_donchian_state_rule():
    from backend_nautilus.analysis.combo_study.signals import (
        SignalInputs, evaluate_component_signal,
    )
    from backend_nautilus.analysis.swing_horizon.engine import TFState

    state = TFState(1440)
    bars = []
    for i in range(25):
        close = 100.0 + (i % 7) * 0.5
        if i == 22:
            close = 120.0  # strict breakout
            high, low = 119.0, 100.0
        else:
            high, low = close + 0.5, close - 0.5
        bars.append((100.0, high, low, close))
        signals, eligible = state.feed(i * 1440, True, 100.0, high, low, close)
        if i >= 20 and eligible:
            expected = signals.get('donchian_1d_lb20', 0)
            # The rule is LONG-only in the combo; short mirror becomes 0.
            expected = 1 if expected == 1 else 0
            prior = bars[max(0, i - 20):i]
            got = evaluate_component_signal(
                'C1', (i + 1) * 1440,
                SignalInputs(prior_daily_bars=prior,
                             decision_daily_bar=bars[i]))
            assert got.side == expected


def test_signals_causal_future_poison_does_not_change_decision():
    from backend_nautilus.analysis.combo_study.signals import (
        SignalInputs, evaluate_component_signal,
    )
    from backend_nautilus.analysis.external_study.inputs import HourlyCloseRows
    from backend_nautilus.analysis.positioning_study.inputs import MetricSeries

    day = date(2021, 6, 1)
    T2 = abs_min(day, 8)
    base_rates = {
        abs_ms(day - timedelta(days=1), 8): 0.001,
        abs_ms(day - timedelta(days=1), 16): 0.001,
        abs_ms(day, 0): 0.001,
    }
    hist = [(T2 - 480 * (i + 1), 0.002) for i in range(540)]
    base = evaluate_component_signal(
        'C2', T2, SignalInputs(funding_rates=base_rates, history=hist))
    future_rates = dict(base_rates)
    future_rates[abs_ms(day, 8)] = -0.5
    future_rates[abs_ms(day, 16)] = 0.5
    poisoned = evaluate_component_signal(
        'C2', T2, SignalInputs(funding_rates=future_rates, history=hist))
    assert poisoned.side == base.side and poisoned.feature == base.feature

    T3 = abs_min(day, 4)
    ts = np.array([abs_ms(day, 3, 50)], dtype=np.int64)
    cols = {'sum_toptrader_long_short_ratio': np.array([2.0]),
            'count_long_short_ratio': np.array([1.0])}
    base3 = evaluate_component_signal(
        'C3', T3, SignalInputs(
            metrics=MetricSeries(ts, cols),
            history=[(T3 - 240 * (i + 1), 0.0) for i in range(864)]))
    # Poison row after T (and before T-10min boundary) must be ignored.
    poison_ts = np.array([abs_ms(day, 3, 50), abs_ms(day, 4, 0),
                          abs_ms(day, 5, 0)], dtype=np.int64)
    poison_cols = {
        'sum_toptrader_long_short_ratio': np.array([2.0, 999.0, -999.0]),
        'count_long_short_ratio': np.array([1.0, 1.0, 0.001]),
    }
    got3 = evaluate_component_signal(
        'C3', T3, SignalInputs(
            metrics=MetricSeries(poison_ts, poison_cols),
            history=[(T3 - 240 * (i + 1), 0.0) for i in range(864)]))
    assert got3.side == base3.side and got3.feature == base3.feature

    T4 = abs_min(day, 4)
    T4_ms = abs_ms(day, 4)
    spot = {T4_ms - h * MS_HOUR: 100.0 for h in range(1, 169)}
    coin = {T4_ms - h * MS_HOUR: 100.0 * (1.0 + 0.001)
            for h in range(1, 169)}
    hist4 = [(T4 - 240 * (i + 1), 0.0) for i in range(864)]
    base4 = evaluate_component_signal(
        'C4', T4, SignalInputs(
            coinbase=HourlyCloseRows(coin), spot=HourlyCloseRows(spot),
            history=hist4))
    poison_coin = dict(coin)
    poison_spot = dict(spot)
    poison_coin[T4_ms] = 999999.0
    poison_coin[T4_ms + MS_HOUR] = 999999.0
    poison_spot[T4_ms] = 1.0
    poison_spot[T4_ms + MS_HOUR] = 1.0
    got4 = evaluate_component_signal(
        'C4', T4, SignalInputs(
            coinbase=HourlyCloseRows(poison_coin),
            spot=HourlyCloseRows(poison_spot), history=hist4))
    assert got4.side == base4.side and got4.feature == base4.feature


# ------------------------------------------------------------------ portfolio


def test_netting_opposite_sides_cancel_with_zero_cost():
    from backend_nautilus.analysis.combo_study.portfolio import simulate_schedule

    n = 2
    sched = _schedules(n)
    _set_trade(sched, 'C3', 0, 0, 1)
    _set_trade(sched, 'C4', 0, 0, -1)
    bp = _flat_prices(n, 100.0)
    rates = _rates(n, 0.001)
    res = simulate_schedule(
        sched, [0], first_day=BASE_DAY, boundary_prices=bp,
        settlement_rates=rates, cost_bps=6.5, return_daily=True)
    rows = res['daily_rows']
    assert len(rows) == n
    assert all(row['cost_bps'] == pytest.approx(0.0) for row in rows)
    assert all(row['net_bps'] == pytest.approx(0.0) for row in rows)
    assert all(row['exposure'] == pytest.approx(0.0) for row in rows)
    # Each entry/exit had raw abs 0.25+0.25 netted to zero: 0.5*6.5 per day.
    assert res['netting_savings_bps'][0] == pytest.approx(6.5)


def test_always_divide_by_four_and_cost_scales_with_exposure():
    from backend_nautilus.analysis.combo_study.portfolio import simulate_schedule

    n = 2
    sched = _schedules(n)
    _set_trade(sched, 'C2', 0, 0, 1)  # 00:05 day0 -> 00:05 day1
    bp = _flat_prices(n, 100.0)
    # Day 0 ends at 110; entry at 00:05 price stays 100 until next day.
    bp[0, 7] = 110.0
    bp[1, 0] = 110.0
    bp[1, 1:] = 110.0
    rates = _rates(n, 0.0)
    res = simulate_schedule(
        sched, [0], first_day=BASE_DAY, boundary_prices=bp,
        settlement_rates=rates, cost_bps=6.5, return_daily=True)
    rows = res['daily_rows']
    # Exposure is 1/4, not 1; gross from 100 to 110 is 0.25*10% = 250 bps.
    assert rows[0]['gross_bps'] == pytest.approx(250.0)
    assert rows[0]['exposure'] == pytest.approx(0.25 * (1435.0 / 1440.0))
    # Entry and exit each cost 6.5 * 0.25 = 1.625 bps.
    assert rows[0]['cost_bps'] == pytest.approx(1.625)
    assert rows[1]['cost_bps'] == pytest.approx(1.625)
    assert rows[0]['net_bps'] == pytest.approx(250.0 - 1.625)
    assert rows[1]['net_bps'] == pytest.approx(-1.625)


def test_cost_and_funding_on_netted_exposure():
    from backend_nautilus.analysis.combo_study.portfolio import simulate_schedule

    n = 2
    sched = _schedules(n)
    _set_trade(sched, 'C3', 0, 0, 1)
    _set_trade(sched, 'C4', 0, 0, 1)
    bp = _flat_prices(n, 100.0)
    rates = _rates(n, 0.0005)
    res = simulate_schedule(
        sched, [0], first_day=BASE_DAY, boundary_prices=bp,
        settlement_rates=rates, cost_bps=6.5, return_daily=True)
    rows = res['daily_rows']
    # Net exposure 0.5 on entry and exit; first 5 minutes are flat.
    assert rows[0]['exposure'] == pytest.approx(0.5 * (1435.0 / 1440.0))
    assert rows[0]['cost_bps'] == pytest.approx(6.5 * 0.5)
    assert rows[1]['cost_bps'] == pytest.approx(6.5 * 0.5)
    # Day1 settlements: 00/08/16; exit at day1 00:05, so only 00:00 counts,
    # while day0 still held across 08:00 and 16:00.
    assert rows[0]['funding_bps'] == pytest.approx(5.0)
    assert rows[1]['funding_bps'] == pytest.approx(2.5)
    # No directional cancellation: netting savings zero.
    assert res['netting_savings_bps'][0] == pytest.approx(0.0)


def test_daily_marking_across_midnight_hand_computed():
    from backend_nautilus.analysis.combo_study.portfolio import simulate_schedule

    n = 2
    sched = _schedules(n)
    # C4 slot 5 = 20:00 UTC, entry day0 20:05, exit day1 20:05.
    _set_trade(sched, 'C4', 0, 5, 1)
    bp = np.empty((n, 8), dtype=np.float64)
    bp[0] = [100.0, 100.0, 100.0, 100.0, 100.0, 100.0, 110.0, 120.0]
    bp[1] = [120.0, 120.0, 120.0, 120.0, 120.0, 120.0, 132.0, 132.0]
    rates = _rates(n, 0.0)
    rates[1, 1] = 0.001  # 08:00 settlement day1 while held
    res = simulate_schedule(
        sched, [0], first_day=BASE_DAY, boundary_prices=bp,
        settlement_rates=rates, cost_bps=6.5, return_daily=True)
    rows = res['daily_rows']
    day0_gross = 0.25 * (120.0 / 110.0 - 1.0) * 10_000.0
    day1_gross = 0.25 * (132.0 / 120.0 - 1.0) * 10_000.0
    assert rows[0]['gross_bps'] == pytest.approx(day0_gross)
    assert rows[1]['gross_bps'] == pytest.approx(day1_gross)
    # Costs: entry on day0, exit on day1, each 6.5 * 0.25.
    assert rows[0]['cost_bps'] == pytest.approx(1.625)
    assert rows[1]['cost_bps'] == pytest.approx(1.625)
    # Day1 08:00 settlement while 0.25 held: 0.25*0.001*10000 = 2.5 bps paid.
    assert rows[0]['funding_bps'] == pytest.approx(0.0)
    assert rows[1]['funding_bps'] == pytest.approx(2.5)
    assert rows[0]['net_bps'] == pytest.approx(day0_gross - 1.625)
    assert rows[1]['net_bps'] == pytest.approx(day1_gross - 1.625 - 2.5)
    # Daily sum omits cross-term by design; it is not the trade simple return.
    assert (rows[0]['gross_bps'] + rows[1]['gross_bps']) != pytest.approx(
        0.25 * (132.0 / 110.0 - 1.0) * 10_000.0)


def test_component_standalone_sum_minus_netting_savings_equals_portfolio():
    from backend_nautilus.analysis.combo_study.portfolio import simulate_schedule

    n = 4
    rng = np.random.default_rng(7)
    bp = np.empty((n, 8), dtype=np.float64)
    start = 100.0
    for d in range(n):
        draws = start * (1.0 + rng.normal(0.0, 0.002, size=6))
        bp[d, 0] = start
        bp[d, 1:7] = draws
        start = float(draws[-1] * (1.0 + rng.normal(0.0, 0.001)))
        bp[d, 7] = start
    rates = rng.normal(0.0001, 0.0002, size=(n, 3))

    sched = _schedules(n)
    # Overlapping opposite and same-side trades across components.
    _set_trade(sched, 'C1', 0, 0, 1)
    _set_trade(sched, 'C1', 2, 0, 1)
    _set_trade(sched, 'C2', 0, 0, 1)
    _set_trade(sched, 'C2', 1, 0, -1)
    _set_trade(sched, 'C3', 0, 1, 1)
    _set_trade(sched, 'C3', 2, 2, -1)
    _set_trade(sched, 'C4', 0, 1, -1)
    _set_trade(sched, 'C4', 1, 3, 1)

    def run(active):
        return simulate_schedule(
            sched, [0], first_day=BASE_DAY, boundary_prices=bp,
            settlement_rates=rates, cost_bps=6.5,
            active_components=active, return_daily=True)

    port = run(None)
    port_total = sum(r['net_bps'] for r in port['daily_rows'])
    standalone_total = 0.0
    standalone_cost = 0.0
    gross_sum = funding_sum = 0.0
    for comp in ('C1', 'C2', 'C3', 'C4'):
        one = run((comp,))
        rows = one['daily_rows']
        standalone_total += sum(r['net_bps'] for r in rows)
        standalone_cost += sum(r['cost_bps'] for r in rows)
        gross_sum += sum(r['gross_bps'] for r in rows)
        funding_sum += sum(r['funding_bps'] for r in rows)
    port_cost = sum(r['cost_bps'] for r in port['daily_rows'])
    port_gross = sum(r['gross_bps'] for r in port['daily_rows'])
    port_funding = sum(r['funding_bps'] for r in port['daily_rows'])
    savings = port['netting_savings_bps'][0]
    assert savings == pytest.approx(standalone_cost - port_cost)
    assert port_gross == pytest.approx(gross_sum)
    assert port_funding == pytest.approx(funding_sum)
    # Standalone P&L pays un-netted costs; portfolio = standalone + savings.
    assert standalone_total + savings == pytest.approx(port_total)
    # Equivalently, signed netting cost difference (negative saving) is
    # subtracted: sum standalone - (-savings) = portfolio.
    assert standalone_total - (-savings) == pytest.approx(port_total)


def test_netting_savings_identity_holds_when_a_component_rolls_over():
    from backend_nautilus.analysis.combo_study.portfolio import simulate_schedule
    n = 4
    sched = _schedules(n)
    for day in (0, 1):
        sched['C2'].sides[day, 0] = 1
        sched['C2'].status[day, 0] = 1
        sched['C2'].funding_known[day, 0] = True
    kw = dict(first_day=date(2021, 3, 1), boundary_prices=_flat_prices(n),
              settlement_rates=_rates(n), return_daily=True)
    port = simulate_schedule(sched, [0], **kw)
    alone = [simulate_schedule(sched, [0], active_components=(c,), **kw)
             for c in ('C1', 'C2', 'C3', 'C4')]
    port_net = sum(r['net_bps'] for r in port['daily_rows'])
    assert port_net == pytest.approx(-3.25)
    alone_net = sum(r['net_bps'] for a in alone for r in a['daily_rows'])
    assert alone_net + port['netting_savings_bps'][0] == pytest.approx(port_net)


def test_c1_entry_offset_is_t_plus_five_and_hold_720():
    from backend_nautilus.analysis.combo_study.portfolio import (
        COMPONENT_SPECS, trade_entry_exit_abs,
    )
    T = abs_min(BASE_DAY, 0)
    assert COMPONENT_SPECS['C1'].hold_minutes == 720
    entry, exit_ = trade_entry_exit_abs('C1', T)
    assert entry == T + 5
    assert exit_ == entry + 720
    for comp, hold in (('C2', 1440), ('C3', 1440), ('C4', 1440)):
        e, x = trade_entry_exit_abs(comp, T)
        assert e == T + 5 and x == e + hold


def test_joint_shift_keeps_cross_component_alignment():
    from backend_nautilus.analysis.combo_study.portfolio import simulate_schedule

    n = 30
    sched = _schedules(n)
    # Opposite aligned positions on the same day/slot cancel exactly after
    # any common whole-day circular shift; net cost stays zero.
    _set_trade(sched, 'C3', 4, 0, 1)
    _set_trade(sched, 'C4', 4, 0, -1)
    # Outcomes exist on every target day; shifting moves the signal only.
    for comp in ('C3', 'C4'):
        sched[comp].status[:] = 1
        sched[comp].funding_known[:] = True
    bp = _flat_prices(n, 100.0)
    rates = _rates(n, 0.0)
    res = simulate_schedule(
        sched, np.array([0, 7, 12, 20]), first_day=BASE_DAY,
        boundary_prices=bp, settlement_rates=rates, cost_bps=6.5)
    # Every offset has zero net return and only netting savings.
    assert np.allclose(res['offset_totals_bps'], 0.0)
    assert np.allclose(res['netting_savings_bps'], 6.5)
    # Common offset k gives the same result as rolling every component's
    # schedule by k and using offset 0.
    rolled = {}
    for comp, item in sched.items():
        rolled[comp] = type(item)(
            component=comp,
            sides=np.roll(item.sides, 7, axis=0),
            status=item.status,
            funding_known=item.funding_known,
        )
    shifted = simulate_schedule(
        sched, np.array([7]), first_day=BASE_DAY, boundary_prices=bp,
        settlement_rates=rates, cost_bps=6.5)
    manual = simulate_schedule(
        rolled, np.array([0]), first_day=BASE_DAY, boundary_prices=bp,
        settlement_rates=rates, cost_bps=6.5)
    assert np.allclose(shifted['offset_totals_bps'],
                       manual['offset_totals_bps'])
    assert shifted['offset_means_bps'][0] == pytest.approx(
        manual['offset_means_bps'][0])


# ------------------------------------------------------------------ gates/power


def _base_gate_inputs():
    return {
        'full_annualized_bps': 100.0,
        'subperiod_annualized_bps': 50.0,
        'quarter_removal': {
            'annualized_bps': 10.0, 'quarter': '2021Q1',
            'days': 10, 'net_share': 0.2,
        },
        'bootstrap_p': 0.04,
        'loo_annualized_bps': {c: 10.0 for c in ('C1', 'C2', 'C3', 'C4')},
        'portfolio_sharpe': 1.0,
        'component_sharpes': {c: 0.5 for c in ('C1', 'C2', 'C3', 'C4')},
    }


def test_every_discard_gate_on_both_sides_and_boundaries():
    from backend_nautilus.analysis.combo_study.stats import (
        evaluate_discard_gates,
    )

    good = evaluate_discard_gates(**_base_gate_inputs())
    assert good['label'] == 'NOT DISCARDED'
    assert good['discarded'] is False
    assert all(g['status'] == 'PASS' for g in good['gates'].values())

    failures = [
        ('a', {'full_annualized_bps': 0.0}),
        ('b', {'subperiod_annualized_bps': 0.0}),
        ('c', {'quarter_removal': {'annualized_bps': 0.0,
                                   'quarter': '2021Q1', 'days': 10,
                                   'net_share': 0.2}}),
        ('d', {'bootstrap_p': 0.0500001}),
        ('e', {'loo_annualized_bps': {'C1': 10.0, 'C2': 10.0,
                                      'C3': 0.0, 'C4': 10.0}}),
        ('f', {'portfolio_sharpe': 0.5}),
    ]
    for key, patch in failures:
        kw = _base_gate_inputs()
        kw.update(patch)
        res = evaluate_discard_gates(**kw)
        assert res['label'] == 'DISCARDED'
        assert res['discarded'] is True
        assert res['gates'][key]['status'] == 'FAIL', (key, res)
        for other, gate in res['gates'].items():
            if other != key:
                assert gate['status'] == 'PASS'

    # Exact inclusive pass boundaries: p == 0.05, Sharpe strictly higher.
    boundary = _base_gate_inputs()
    boundary['bootstrap_p'] = 0.05
    boundary['portfolio_sharpe'] = 0.5000001
    res = evaluate_discard_gates(**boundary)
    assert res['label'] == 'NOT DISCARDED'
    # Equal Sharpe is not higher -> fail.
    equal = _base_gate_inputs()
    equal['portfolio_sharpe'] = 0.5
    assert evaluate_discard_gates(**equal)['gates']['f']['status'] == 'FAIL'
    # Missing component Sharpes don't become a zero baseline candidate.
    no_sharpes = _base_gate_inputs()
    no_sharpes['component_sharpes'] = {c: None for c in ('C1', 'C2', 'C3', 'C4')}
    assert evaluate_discard_gates(**no_sharpes)['gates']['f']['status'] == 'FAIL'
    # Missing LOO value fails e.
    no_loo = _base_gate_inputs()
    no_loo['loo_annualized_bps']['C4'] = None
    assert evaluate_discard_gates(**no_loo)['gates']['e']['status'] == 'FAIL'


def test_live_rule_power_estimate_from_sharpe():
    from backend_nautilus.analysis.combo_study.stats import (
        power_live_rule,
    )
    assert power_live_rule(None) is None
    p0 = power_live_rule(0.0)
    p1 = power_live_rule(1.0)
    p2 = power_live_rule(2.0)
    assert 0.0 <= p0 < p1 < p2 <= 1.0


# ------------------------------------------------------------------ reconciliation/CLI


def test_reconciliation_mismatch_raises_and_tolerates_boundary_diff():
    from backend_nautilus.analysis.combo_study.reconcile import (
        reconcile_trades,
    )

    def expected(entry_abs, side, gross, funding, status='scored'):
        return {
            'entry_abs': entry_abs, 'side': side, 'status': status,
            'gross_bps': gross,
            'funding_known': funding is not None,
            'funding_bps': funding,
        }
    old_rows = [
        {'stage': 'discovery', 'idea': 'P1', 'row_kind': 'trade',
         'entry_abs': 1005, 'side': 1, 'status': 'scored',
         'gross_bps': 10.0, 'funding_known': 'True',
         'funding_bps': 2.0},
    ]
    exp = {
        'discovery': [expected(1005, 1, 10.0, 2.0)],
        'confirmation': [],
    }
    continuous = [expected(1005, 1, 10.0, 2.0)]
    out = reconcile_trades(
        component='C2', old_rows=old_rows, expected_by_stage=exp,
        continuous_trades=continuous)
    assert out['diffs'] == []
    # Gross mismatch is refused.
    bad = [dict(old_rows[0], gross_bps=11.0)]
    with pytest.raises(ValueError):
        reconcile_trades(
            component='C2', old_rows=bad, expected_by_stage=exp,
            continuous_trades=continuous)
    # Boundary-crossing status difference is tolerated and listed.
    cross_entry = abs_min(date(2023, 12, 31), 16, 5)
    old_cross = [{
        'stage': 'discovery', 'row_kind': 'trade', 'idea': 'P1',
        'entry_abs': cross_entry, 'side': 1, 'status': 'split_censored',
        'gross_bps': '', 'funding_known': 'False', 'funding_bps': '',
    }]
    exp_cross = {'discovery': [expected(cross_entry, 1, None, None,
                                        status='split_censored')],
                 'confirmation': []}
    cont_cross = [expected(cross_entry, 1, 15.0, 3.0)]
    tolerated = reconcile_trades(
        component='C2', old_rows=old_cross, expected_by_stage=exp_cross,
        continuous_trades=cont_cross)
    assert len(tolerated['diffs']) == 1
    assert tolerated['diffs'][0]['entry_abs'] == cross_entry


def test_reconciliation_refuses_continuous_difference_far_from_old_boundary():
    from backend_nautilus.analysis.combo_study.reconcile import reconcile_trades
    entry = abs_min(date(2021, 7, 25), 16, 5)
    row = {'stage': 'discovery', 'entry_abs': entry, 'side': 1,
           'status': 'scored', 'gross_bps': 10.0, 'funding_known': True,
           'funding_bps': 2.0}
    with pytest.raises(ValueError):
        reconcile_trades('C4', [row], {'discovery': [row], 'confirmation': []},
                         [dict(row, gross_bps=510.0)])


def _write_minimal_fixture(root: Path):
    data = root / 'data'
    (data / 'btcusdt' / 'klines_1m').mkdir(parents=True)
    extra = root / 'extra'
    extra.mkdir()
    spot_pre = root / 'spot_pre'
    spot_pre.mkdir()
    ext = root / 'external'
    ext.mkdir()
    # Empty valid-schema external files.
    pq.write_table(pa.table({
        'ts': pa.array([], type=pa.int64()),
        'low': pa.array([], type=pa.float64()),
        'high': pa.array([], type=pa.float64()),
        'open': pa.array([], type=pa.float64()),
        'close': pa.array([], type=pa.float64()),
        'volume': pa.array([], type=pa.float64()),
    }), ext / 'coinbase_btcusd_1h.parquet')
    pq.write_table(pa.table({
        'ts': pa.array([], type=pa.int64()),
        'open': pa.array([], type=pa.float64()),
        'high': pa.array([], type=pa.float64()),
        'low': pa.array([], type=pa.float64()),
        'close': pa.array([], type=pa.float64()),
    }), ext / 'deribit_dvol_1h.parquet')
    pq.write_table(pa.table({
        'ts': pa.array([], type=pa.int64()),
        'open': pa.array([], type=pa.float64()),
        'high': pa.array([], type=pa.float64()),
        'low': pa.array([], type=pa.float64()),
        'close': pa.array([], type=pa.float64()),
        'volume': pa.array([], type=pa.float64()),
        'symbol': pa.array([], type=pa.string()),
    }), ext / 'cm_btcusd_1h.parquet')
    pq.write_table(pa.table({
        'ts': pa.array([], type=pa.int64()),
        'usd_pegged': pa.array([], type=pa.float64()),
    }), ext / 'stablecoin_supply_1d.parquet')
    pq.write_table(pa.table({
        'ts': pa.array([], type=pa.int64()),
        'close': pa.array([], type=pa.float64()),
        'adjclose': pa.array([], type=pa.float64()),
    }), ext / 'qqq_1d.parquet')
    metrics = root / 'metrics.parquet'
    pq.write_table(pa.table({
        name: pa.array([], type=pa.int64() if name == 'ts' else pa.float64())
        for name in (
            'ts', 'sum_open_interest', 'sum_open_interest_value',
            'count_toptrader_long_short_ratio',
            'sum_toptrader_long_short_ratio', 'count_long_short_ratio',
            'sum_taker_long_short_vol_ratio')
    }), metrics)
    def empty_hourly(path):
        pq.write_table(pa.table({
            'open_time': pa.array([], type=pa.int64()),
            'open': pa.array([], type=pa.float64()),
            'high': pa.array([], type=pa.float64()),
            'low': pa.array([], type=pa.float64()),
            'close': pa.array([], type=pa.float64()),
            'volume': pa.array([], type=pa.float64()),
            'close_time': pa.array([], type=pa.int64()),
            'quote_volume': pa.array([], type=pa.float64()),
            'trades': pa.array([], type=pa.int64()),
            'taker_buy_volume': pa.array([], type=pa.float64()),
            'taker_buy_quote_volume': pa.array([], type=pa.float64()),
        }), path)
    premium = root / 'premium.parquet'
    spot1h = root / 'spot1h.parquet'
    empty_hourly(premium)
    empty_hourly(spot1h)
    funding = root / 'funding.json'
    funding.write_text(json.dumps({'schema_version': 1, 'rows': []}),
                       encoding='utf-8')
    return {
        'data': data, 'extra': extra, 'spot_pre': spot_pre,
        'metrics': metrics, 'funding': funding, 'premium': premium,
        'spot1h': spot1h, 'external': ext,
    }


def _cli_args(fx, out, extra=()):
    return [
        sys.executable, '-B', str(SCRIPT),
        '--data-dir', str(fx['data']),
        '--extra-klines-dir', str(fx['extra']),
        '--metrics-file', str(fx['metrics']),
        '--funding-file', str(fx['funding']),
        '--premium-file', str(fx['premium']),
        '--spot-1h-file', str(fx['spot1h']),
        '--spot-prehistory-dir', str(fx['spot_pre']),
        '--external-dir', str(fx['external']),
        '--output', str(out),
        '--bootstrap-draws', '16',
        '--timing-null-draws', '16',
        '--min-free-ram-gb', '0',
        *extra,
    ]


def test_summary_disclosure_gate_table_cells_p_resolution_and_sensitivities():
    from backend_nautilus.analysis.combo_study.models import (
        Config, StudyResult,
    )
    from backend_nautilus.analysis.combo_study.report import build_summary
    gates = {}
    for key in ('a', 'b', 'c', 'd', 'e', 'f'):
        gates[key] = {'status': 'FAIL', 'requirement': f'req {key}',
                      'observed': {}}
    gates['d'] = {'status': 'FAIL', 'requirement': 'month-block p',
                  'observed': {'bootstrap_p': 0.0}}
    payload = {
        'label': 'DISCARDED', 'discarded': True, 'gates': gates,
        'window': {'first': '2021-03-01', 'last': '2026-12-20',
                   'days': 2121},
        'stats': {'days': 2121}, 'subperiod_stats': {},
        'bootstrap': {'p_share_le_zero': 0.0, 'draws': 10000,
                      'seed': 12345, 'ci_low': None, 'ci_high': None},
        'timing_null': {
            'p_value': 1.0 / 10001, 'valid_draws': 10000, 'draws': 10000,
            'seed': 12346, 'observed_mean_bps': 1.0,
            'null_mean_bps': 0.0, 'null_std_bps': 1.0},
        'decomposition': {
            'standalone_net_sum_bps': 10348.03,
            'netting_savings_bps': 84.5,
            'rollover_savings_bps': 2938.0,
            'portfolio_net_bps': 10432.53,
            'identity_diff_bps': 0.0,
            'active_trades': 1000,
            'standalone_cost_total_bps': 1000.0,
            'portfolio_cost_total_bps': 915.5,
        },
        'netting_savings_bps': 84.5, 'rollover_savings_bps': 2938.0,
        'cost_sensitivity': {
            '6.5': {'cost_bps_per_unit': 6.5, 'label': 'primary',
                    'annualized_return_bps': 1.0, 'sharpe': 1.0,
                    'cost_total_bps': 1.0},
            '5.5': {}, '10': {}, '2': {},
            'no_free_rollover': {
                'label': '13 bps on every component trade '
                         '(no free rollover)',
                'annualized_return_bps': 1274.0, 'sharpe': 0.85,
                'cost_total_bps': 1.0, 'used_by_gates': False,
                'per_year_net_bps': {'2021': 1.0, '2025': -100.0,
                                     '2026': -35.0}},
        },
        'component_standalone': {}, 'leave_one_out': {},
        'component_correlation': {}, 'power_estimate': 0.16,
        'live_evidence_rule': {},
    }
    result = StudyResult(config=Config(), gates_payload=payload, summary='')
    text = build_summary(result)
    assert 'all four components were kept' in text
    assert '162 rule rows' in text
    assert 'failed their own confirmation' in text
    assert '< 1/10000' in text
    assert text.count('does not account for selection') >= 2
    assert '13 bps on every component trade (no free rollover)' in text
    assert 'not used by any gate' in text.lower()
    for line in text.splitlines():
        if line.startswith('| a |') or line.startswith('| d |'):
            assert len(line.strip().strip('|').split('|')) == 4
    assert 'standalone net + netting saving = portfolio net' in text


def test_cli_determinism_disclosure_artifacts_and_exit_2(tmp_path):
    # funding rows empty is allowed only if loader accepts; add one grid row so
    # the read-only funding loader has a non-empty rows array.
    fx = _write_minimal_fixture(tmp_path)
    fx['funding'].write_text(json.dumps({
        'schema_version': 1,
        'rows': [[utc_ms(date(2021, 3, 1), 0), 0.0]],
    }), encoding='utf-8')
    out1 = tmp_path / 'out1'
    res1 = subprocess.run(_cli_args(fx, out1), cwd=str(ROOT),
                          capture_output=True, text=True, timeout=300)
    assert res1.returncode == 0, res1.stderr
    names = ['SUMMARY.md', 'gates.json', 'daily.csv',
             'exposure_changes.csv', 'components.csv', 'per_year.csv',
             'null.csv']
    for name in names:
        assert (out1 / name).is_file(), name
    summary = (out1 / 'SUMMARY.md').read_text(encoding='utf-8')
    # S4 disclosure must come before the gate table.
    disc = summary.find('NOTHING here is out of sample')
    gate_table = summary.find('Gate table')
    assert disc != -1 and gate_table != -1 and disc < gate_table
    gates = json.loads((out1 / 'gates.json').read_text(encoding='utf-8'))
    assert gates['label'] == 'DISCARDED'
    assert 'power_estimate' in gates
    assert gates['selection_disclosure']['c1_picked_from_rule_rows'] == 162
    assert gates['decomposition']['identity_diff_bps'] == pytest.approx(0.0)
    no_free = gates['cost_sensitivity']['no_free_rollover']
    assert no_free['used_by_gates'] is False
    assert no_free['label'] == ('13 bps on every component trade '
                                '(no free rollover)')
    with (out1 / 'null.csv').open(encoding='utf-8', newline='') as handle:
        null_rows = list(csv.DictReader(handle))
    boot_row = next(r for r in null_rows
                    if r['method'] == 'month_block_bootstrap')
    timing_row = next(r for r in null_rows
                      if r['method'] == 'joint_timing_null_common_day_shift')
    assert 'draw_mean' in boot_row and 'draw_sd' in boot_row
    assert boot_row['null_mean'] == ''
    assert boot_row['draw_mean'] != ''
    assert timing_row['null_mean'] != ''

    out2 = tmp_path / 'out2'
    res2 = subprocess.run(_cli_args(fx, out2), cwd=str(ROOT),
                          capture_output=True, text=True, timeout=300)
    assert res2.returncode == 0, res2.stderr
    for name in names:
        assert (out1 / name).read_bytes() == (out2 / name).read_bytes()

    # Bad input -> exit 2, empty stdout, no output directory.
    bad_out = tmp_path / 'bad_out'
    bad_args = _cli_args(fx, bad_out)
    i = bad_args.index('--metrics-file')
    bad_args[i + 1] = str(tmp_path / 'missing.parquet')
    bad = subprocess.run(bad_args, cwd=str(ROOT), capture_output=True,
                         text=True, timeout=60)
    assert bad.returncode == 2 and bad.stdout == ''
    assert not bad_out.exists()
    # Existing output -> exit 2 empty stdout.
    exists = subprocess.run(_cli_args(fx, out1), cwd=str(ROOT),
                            capture_output=True, text=True, timeout=60)
    assert exists.returncode == 2 and exists.stdout == ''
