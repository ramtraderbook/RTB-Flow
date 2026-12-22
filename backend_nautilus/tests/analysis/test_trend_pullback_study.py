"""Behavioral tests for the standalone BTC trend-pullback research study."""
from __future__ import annotations

import csv
from datetime import date, timedelta
import math
from pathlib import Path
import subprocess
import sys

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / 'scripts' / 'research' / 'trend_pullback_study.py'
MS = 60_000
DAY = date(2026, 1, 2)


def base_day():
    return np.tile([100., 101., 99., 100., 10.], (1440, 1))


def flat_taker(value=5.0):
    return np.full(1440, value, dtype=float)


def save_day(root, day, bars, taker_buy=None, taker_string=None):
    path = root / 'btcusdt' / 'klines_1m' / f'{day}.parquet'
    path.parent.mkdir(parents=True, exist_ok=True)
    ordinal = day.toordinal() - date(1970, 1, 1).toordinal()
    stamp = (ordinal * 1440 + np.arange(len(bars))) * MS
    data = dict(
        open_time=stamp,
        close_time=stamp + MS - 1,
        open=bars[:, 0],
        high=bars[:, 1],
        low=bars[:, 2],
        close=bars[:, 3],
        volume=bars[:, 4],
        quote_volume=bars[:, 4] * bars[:, 3],
    )
    if taker_buy is not None:
        data['taker_buy_volume'] = np.asarray(taker_buy, dtype=float)
    elif taker_string is not None:
        data['taker_buy_volume'] = pa.array([taker_string] * len(bars), type=pa.string())
    pq.write_table(pa.table(data), path)


def set_exit_open(bars, minute, price):
    bars[minute] = [price, max(price, 100.0) + 1.0,
                    min(price, 100.0) - 1.0, 100.0, 10.0]


def long_trigger_day(exit_opens=None, taker_trigger=6.0, taker_present=True):
    bars = base_day()
    taker = flat_taker()
    bars[55:60] = [100., 106., 99., 105., 10.]
    taker[55:60] = taker_trigger
    for minute, price in (exit_opens or {}).items():
        set_exit_open(bars, minute, price)
    return bars, (taker if taker_present else None)


def short_trigger_day(taker_trigger=4.0):
    bars = base_day()
    taker = flat_taker()
    bars[55:60] = [100., 101., 94., 95., 10.]
    taker[55:60] = taker_trigger
    return bars, taker


def two_long_day():
    bars = base_day()
    taker = flat_taker()
    bars[55:60] = [100., 106., 99., 105., 10.]
    taker[55:60] = 6.0
    bars[119] = [100., 101., 99., 101., 10.]
    bars[175:180] = [105., 113., 104., 112., 10.]
    return bars, taker


def overlap_day():
    bars = base_day()
    taker = flat_taker()
    bars[55:60] = [100., 106., 99., 105., 10.]
    taker[55:60] = 6.0
    bars[74] = [100., 105., 99., 105., 10.]
    bars[75:80] = [105., 108., 104., 107., 10.]
    taker[75:80] = 8.0
    return bars, taker


def trend_up_warmup():
    """Warmup with UP 1h trend at the end of the day and controlled 15m bars."""
    bars = base_day()
    bars[1140:] = [110., 110., 110., 110., 10.]
    return bars


def trend_up_exact_15m_warmup():
    bars = trend_up_warmup()
    # 20:45..22:00 (five 15m bars ending 21:00..22:00) narrow range TR=2;
    # the last eight 15m bars before DAY are flat 110 (TR=0, geometry 0).
    bars[1245:1319] = [110., 111., 109., 110., 10.]
    return bars


def trend_up_huge_atr_warmup():
    bars = trend_up_warmup()
    bars[1250] = [110., 200., 1., 110., 10.]
    return bars


def exact_15m_day():
    bars = base_day()
    bars[0:10] = [110., 111., 110., 110., 10.]
    bars[10:15] = [110., 112., 110., 112., 10.]
    bars[15:] = [110., 110., 110., 110., 10.]
    return bars, flat_taker()


def future_poison_15m_day():
    bars = base_day()
    bars[0:10] = [110., 111., 110., 110., 10.]
    bars[10:15] = [110., 112., 110., 112., 10.]
    bars[15:30] = [110., 130., 90., 110., 10.]
    bars[30:] = [110., 110., 110., 110., 10.]
    return bars, flat_taker()


def study_rows(root, windows, *, resamples=32, seed=7):
    from backend_nautilus.analysis.compression_study.source import CompressionMarketSource
    from backend_nautilus.analysis.trend_pullback.engine import Config, Window, run_study
    config = Config(tuple(Window(name, first, last) for name, first, last in windows),
                    bootstrap_resamples=resamples, seed=seed)
    return run_study(CompressionMarketSource(root), config).rows


def find_row(rows, **keys):
    matches = [row for row in rows
               if all(str(row[key]) == str(value) for key, value in keys.items())]
    assert len(matches) == 1, matches
    return matches[0]


def read_csv(path):
    with path.open(encoding='utf-8', newline='') as fh:
        return list(csv.DictReader(fh))


def run_cli(data, out, windows, *, extra=(), timeout=120):
    args = [sys.executable, '-B', str(SCRIPT), '--data-dir', str(data), '--out', str(out),
            '--min-free-ram-gb', '0', *extra]
    for label, first, last in windows:
        args += ['--window', f'{label}:{first}:{last}']
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def test_ema_seed_warmup_reset_and_strict_trend():
    from backend_nautilus.analysis.trend_pullback.engine import TrendState

    state = TrendState(60)
    # Warmup: 20 closes = 100 seed SMA; then four rising closes. 24 bars are
    # needed for current EMA and the EMA value four completed bars earlier.
    for i in range(20):
        state.feed(i * 60, True, 100.0)
    assert state.ema20 == pytest.approx(100.0)
    assert state.trend() == 0
    for i, close in enumerate([110., 120., 130., 140.], start=20):
        state.feed(i * 60, True, close)
        if i < 23:
            assert state.trend() == 0
    assert state.trend() == 1
    assert state.ema20 > 100.0

    # Exact close equal to EMA does not establish a trend.
    flat = TrendState(60)
    for i in range(24):
        flat.feed(i * 60, True, 100.0)
    assert flat.trend() == 0

    # Mirrored DOWN requires close < EMA and EMA < EMA four bars earlier.
    down = TrendState(60)
    for i in range(20):
        down.feed(i * 60, True, 100.0)
    for i, close in enumerate([90., 80., 70., 60.], start=20):
        down.feed(i * 60, True, close)
    assert down.trend() == -1

    # An incomplete bar resets all EMA history; 23 fresh bars are insufficient.
    down.feed(24 * 60, False, math.nan)
    assert down.ema20 is None and down.trend() == 0
    for i in range(24):
        down.feed((25 + i) * 60, True, 120.0)
        if i < 23:
            assert down.trend() == 0
    assert down.ema20 == pytest.approx(120.0) and down.trend() == 0

    # A gap resets the history; contiguous UTC midnight does not.
    gap = TrendState(60)
    for i in range(20):
        gap.feed(i * 60, True, 100.0)
    for i, close in enumerate([110., 120., 130., 140.], start=20):
        gap.feed(i * 60, True, close)
    assert gap.trend() == 1
    gap.feed(24 * 60, True, 140.0)  # contiguous across midnight boundary
    assert gap.trend() == 1
    gap.feed(26 * 60, True, 140.0)  # skipped bar -> reset/start fresh
    assert gap.trend() == 0
    for i in range(1, 24):
        gap.feed((26 + i) * 60, True, 140.0)
        if i < 23:
            assert gap.trend() == 0


def test_atr_warmup_true_range_and_reset():
    from backend_nautilus.analysis.trend_pullback.engine import PullbackState

    state = PullbackState(15)
    # 14 contiguous bars with known true ranges: first bar TR=high-low=4,
    # subsequent bars gap from prior close.
    bars = [
        (102., 98., 100.), (105., 101., 104.), (103., 100., 101.),
        (104., 101., 103.), (104., 101., 103.), (104., 101., 103.),
        (104., 101., 103.), (104., 101., 103.), (104., 101., 103.),
        (104., 101., 103.), (104., 101., 103.), (104., 101., 103.),
        (104., 101., 103.), (104., 101., 103.),
    ]
    for i, (high, low, close) in enumerate(bars[:-1]):
        state.feed(i * 15, True, high, low, close)
    assert state.atr14 is None
    state.feed(13 * 15, True, *bars[-1])
    expected_trs = [4., max(3., abs(105. - 100.), abs(101. - 100.))]
    prev_close = 104.
    for high, low, close in bars[2:]:
        expected_trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
        prev_close = close
    assert state.atr14 == pytest.approx(sum(expected_trs[-14:]) / 14)

    # Incomplete bar resets ATR and pullback history.
    state.feed(14 * 15, False, math.nan, math.nan, math.nan)
    assert state.atr14 is None
    for i in range(13):
        state.feed((15 + i) * 15, True, 101., 99., 100.)
    assert state.atr14 is None
    state.feed(28 * 15, True, 101., 99., 100.)
    assert state.atr14 == pytest.approx(2.0)


def test_pullback_geometry_both_sides_inclusive_boundary_and_latest_peak():
    from backend_nautilus.analysis.trend_pullback.engine import PullbackState

    def build(last_bars):
        state = PullbackState(15)
        # Six flat-range bars seed ATR up to the 14-bar window.
        for i in range(6):
            state.feed(i * 15, True, 101., 99., 100.)
        for j, (high, low, close) in enumerate(last_bars, start=6):
            state.feed(j * 15, True, high, low, close)
        return state

    # Last 8 bars: peak high 104 then low 98 later. ATR14 small enough that
    # geometry 6 >= ATR. Both mirrored sides and strict EMA close comparison.
    up_bars = [
        (102., 100., 101.), (104., 102., 103.), (103., 101., 102.),
        (102., 98., 99.), (101., 99., 100.), (101., 99., 100.),
        (101., 99., 100.), (101., 99., 100.),
    ]
    up = build(up_bars)
    assert up.atr14 is not None and up.atr14 < 6.0
    assert up.pullback(1, 99.5) is True
    assert up.pullback(1, 100.0) is False  # last close 100 > ema strict fails
    assert up.pullback(-1, 100.5) is True

    # Exact equality geometry == 1.0 * ATR14 is active on both sides.
    flat = build([(101., 99., 100.)] * 8)
    assert flat.atr14 == pytest.approx(2.0)
    assert flat.pullback(1, 99.9) is True
    assert flat.pullback(-1, 100.1) is True
    assert flat.pullback(-1, 100.0) is False  # DOWN close < ema strict fails

    # Peak in the latest bar is included with its own low: high 110 low 105
    # gives geometry 5 >= ATR while excluding the peak bar would leave nothing.
    latest = build([(101., 99., 100.)] * 7 + [(110., 105., 106.)])
    assert latest.atr14 is not None and latest.atr14 < 5.0
    assert latest.pullback(1, 105.5) is True

    # Latest tie on the peak is used (mirror for trough).
    ties = build([(108., 99., 100.), (101., 99., 100.), (101., 99., 100.),
                  (101., 99., 100.), (101., 99., 100.), (101., 99., 100.),
                  (101., 99., 100.), (108., 99., 100.)])
    assert ties.pullback(1, 99.5) is True


def test_trigger_strict_equality_and_incomplete_reset():
    from backend_nautilus.analysis.trend_pullback.engine import TriggerState

    state = TriggerState(5)
    for i in range(3):
        assert state.feed(i * 5, True, 101., 99., 100.) == 0
    # Equality with prior max high / min low does not trigger.
    assert state.feed(3 * 5, True, 102., 99., 101.) == 0
    assert state.feed(4 * 5, True, 101., 98., 99.) == 0
    # Strict above / below triggers on a fresh three-bar history.
    state.reset()
    for i in range(3):
        assert state.feed(i * 5, True, 101., 99., 100.) == 0
    assert state.feed(3 * 5, True, 105., 99., 101.0001) == 1
    state.reset()
    for i in range(3):
        assert state.feed(i * 5, True, 101., 99., 100.) == 0
    assert state.feed(3 * 5, True, 101., 95., 98.9999) == -1
    # Incomplete bar resets the three-bar history.
    state.reset()
    for i in range(3):
        assert state.feed(i * 5, True, 101., 99., 100.) == 0
    assert state.feed(3 * 5, False, math.nan, math.nan, math.nan) == 0
    for i in range(3):
        assert state.feed((4 + i) * 5, True, 101., 99., 100.) == 0
    assert state.feed(7 * 5, True, 103., 99., 102.) == 1


def test_flow_boundary_exact_decimal_unknown_and_mirror():
    from backend_nautilus.analysis.trend_pullback.engine import flow_status

    volume = np.array([0.10] * 5)
    assert flow_status(1, volume, np.array([0.06] * 5))[0] == 'pass'
    assert flow_status(-1, volume, np.array([0.04] * 5))[0] == 'pass'
    assert flow_status(-1, volume, np.array([0.06] * 5))[0] == 'reject'
    assert flow_status(1, volume, np.array([0.04] * 5))[0] == 'reject'
    assert flow_status(1, volume, np.array([0.0599, 0.06, 0.06, 0.06, 0.06]))[0] == 'reject'
    assert flow_status(-1, volume, np.array([0.0401, 0.04, 0.04, 0.04, 0.04]))[0] == 'reject'
    assert flow_status(1, volume, np.array([0.06] * 5))[0] == 'pass'
    assert flow_status(1, np.array([10., 10.]), np.array([6., 6.]))[0] == 'pass'
    assert flow_status(1, np.array([10., 10.]), np.array([5., np.nan]))[0] == 'unknown'
    assert flow_status(1, np.array([0., 0.]), np.array([0., 0.]))[0] == 'unknown'
    assert flow_status(1, np.array([10., 10.]), np.array([11., 0.]))[0] == 'unknown'


def test_outcome_next_open_fixed_horizons_gap_and_split_fail_closed():
    from backend_nautilus.analysis.trend_pullback.engine import resolve_outcome

    day_ord = DAY.toordinal()
    window_end = (day_ord + 1) * 1440
    bars = base_day()
    bars[:, 0] = 100.0
    bars[95, 0] = 110.0  # entry at 80 => exit at 95 = +1000 bps
    entry = day_ord * 1440 + 80
    assert resolve_outcome(1, entry, 15, bars, None, day_ord, window_end) == (
        'scored', pytest.approx(1000.))
    assert resolve_outcome(-1, entry, 30, bars, None, day_ord, window_end) == (
        'scored', pytest.approx(0.))
    # Missing exact next open fails closed; no forward search.
    missing_entry = bars.copy()
    missing_entry[80, 0] = math.nan
    assert resolve_outcome(1, entry, 15, missing_entry, None, day_ord,
                           window_end)[0] == 'entry_unavailable'
    missing_exit = bars.copy()
    missing_exit[95, 0] = math.nan
    missing_exit[96, 0] = 120.0
    assert resolve_outcome(1, entry, 15, missing_exit, None, day_ord,
                           window_end)[0] == 'path_unavailable'
    missing_path = bars.copy()
    missing_path[90, 0] = math.nan
    assert resolve_outcome(1, entry, 15, missing_path, None, day_ord,
                           window_end)[0] == 'path_unavailable'
    # Crossing the split/window end fails closed for H=120.
    late_entry = day_ord * 1440 + 1430
    window_end_short = day_ord * 1440 + 1440
    assert resolve_outcome(1, late_entry, 120, bars, None, day_ord,
                           window_end_short)[0] == 'split_censored'
    # Contiguous midnight crossing inside one window is scored.
    next_bars = base_day()
    next_bars[:, 0] = 100.0
    next_bars[20, 0] = 110.0
    status, gross = resolve_outcome(1, late_entry, 30, bars, next_bars, day_ord,
                                    window_end_short + 1440)
    assert (status, gross) == ('scored', pytest.approx(1000.))


def test_boundary_availability_1h_exact_at_T_and_after_T_not_used(tmp_path):
    warm = DAY - timedelta(days=1)
    exact = tmp_path / 'exact_1h'
    save_day(exact, warm, base_day(), flat_taker())
    bars, taker = long_trigger_day()
    save_day(exact, DAY, bars, taker)
    row = find_row(study_rows(exact, [('design', DAY, DAY)]),
                   window='design', side='LONG', horizon_minutes=15, group='A')
    assert int(row['admitted']) == 1 and int(row['raw_a_events']) == 1

    # Trigger at T=55; the 1h bar closing exactly at T=60 would create an UP
    # trend if it leaked backwards, but it closes after T=55 and is not used.
    future = tmp_path / 'future_1h'
    save_day(future, warm, base_day(), flat_taker())
    bars = base_day()
    bars[50:55] = [100., 120., 99., 105., 10.]  # trigger closes at T=55
    bars[55:60] = [100., 112., 99., 110., 10.]  # 1h close at T=60 is 110
    save_day(future, DAY, bars, flat_taker())
    row = find_row(study_rows(future, [('design', DAY, DAY)]),
                   window='design', side='LONG', horizon_minutes=15, group='A')
    assert int(row['admitted']) == 0 and int(row['raw_a_events']) == 0


def test_boundary_availability_15m_exact_at_T_and_after_T_not_used(tmp_path):
    warm = DAY - timedelta(days=1)
    exact = tmp_path / 'exact_15m'
    save_day(exact, warm, trend_up_exact_15m_warmup(), flat_taker())
    bars, taker = exact_15m_day()
    save_day(exact, DAY, bars, taker)
    row_a = find_row(study_rows(exact, [('design', DAY, DAY)]),
                     window='design', side='LONG', horizon_minutes=15, group='A')
    row_b = find_row(study_rows(exact, [('design', DAY, DAY)]),
                     window='design', side='LONG', horizon_minutes=15, group='B')
    assert int(row_a['admitted']) == 1
    assert int(row_b['admitted']) == 1

    # Huge 15m range earlier in the trailing 14-bar ATR window makes the
    # completed-at-T bar fail geometry; the future 15m bar closing at T=30
    # would pass if it leaked backwards.
    future = tmp_path / 'future_15m'
    save_day(future, warm, trend_up_huge_atr_warmup(), flat_taker())
    bars, taker = future_poison_15m_day()
    save_day(future, DAY, bars, taker)
    rows = study_rows(future, [('design', DAY, DAY)])
    row_a = find_row(rows, window='design', side='LONG', horizon_minutes=15, group='A')
    row_b = find_row(rows, window='design', side='LONG', horizon_minutes=15, group='B')
    row_not_b = find_row(rows, window='design', side='LONG',
                         horizon_minutes=15, group='A_not_B')
    assert int(row_a['admitted']) == 1
    assert int(row_b['admitted']) == 0
    assert int(row_not_b['admitted']) == 1


def test_nested_common_cohort_counts_flow_and_contrasts(tmp_path):
    warm = DAY - timedelta(days=1)
    save_day(tmp_path, warm, base_day(), flat_taker())
    save_day(tmp_path, DAY, *two_long_day())
    rows = study_rows(tmp_path, [('design', DAY, DAY)])
    for horizon in (15, 30, 60, 120):
        a = find_row(rows, window='design', side='LONG', horizon_minutes=horizon, group='A')
        b = find_row(rows, window='design', side='LONG', horizon_minutes=horizon, group='B')
        c = find_row(rows, window='design', side='LONG', horizon_minutes=horizon, group='C')
        not_b = find_row(rows, window='design', side='LONG', horizon_minutes=horizon,
                         group='A_not_B')
        reject = find_row(rows, window='design', side='LONG', horizon_minutes=horizon,
                          group='B_flow_reject')
        unknown = find_row(rows, window='design', side='LONG', horizon_minutes=horizon,
                           group='B_flow_unknown')
        assert int(a['admitted']) == 2 and int(a['scored']) == 2
        assert int(a['raw_a_events']) == 2
        assert int(a['common_overlap_rejected']) == 0
        assert int(b['admitted']) == 2
        assert int(c['admitted']) == 1
        assert int(not_b['admitted']) == 0
        assert int(reject['admitted']) == 1
        assert int(unknown['admitted']) == 0
        assert int(a['flow_pass']) == 1 and int(a['flow_reject']) == 1
        assert int(a['flow_unknown']) == 0
        assert int(c['flow_pass']) == 1
        assert int(reject['flow_reject']) == 1
        assert int(a['a_admitted']) == 2 and int(a['b_admitted']) == 2
        assert int(a['c_admitted']) == 1
        assert float(a['b_retention_of_a']) == pytest.approx(1.0)
        assert float(a['c_retention_of_b']) == pytest.approx(0.5)
        assert int(a['active_days']) == 1
        assert a['count_floor'] == 60 and a['days_floor'] == 120
        assert float(a['diagnostic_cost_bps']) == pytest.approx(13.0)
        assert float(a['margin_after_cost_bps']) == pytest.approx(
            float(a['gross_mean_bps']) - 13.0)


def test_subset_layers_never_readmit_under_common_admission(tmp_path):
    warm = DAY - timedelta(days=1)
    save_day(tmp_path, warm, base_day(), flat_taker())
    save_day(tmp_path, DAY, *overlap_day())
    rows = study_rows(tmp_path, [('design', DAY, DAY)])
    h15_a = find_row(rows, window='design', side='LONG', horizon_minutes=15, group='A')
    h15_b = find_row(rows, window='design', side='LONG', horizon_minutes=15, group='B')
    h15_c = find_row(rows, window='design', side='LONG', horizon_minutes=15, group='C')
    assert int(h15_a['admitted']) == 2 and int(h15_a['common_overlap_rejected']) == 0
    assert int(h15_b['admitted']) == 2 and int(h15_c['admitted']) == 2
    for horizon in (30, 60, 120):
        a = find_row(rows, window='design', side='LONG', horizon_minutes=horizon, group='A')
        b = find_row(rows, window='design', side='LONG', horizon_minutes=horizon, group='B')
        c = find_row(rows, window='design', side='LONG', horizon_minutes=horizon, group='C')
        assert int(a['raw_a_events']) == 2
        assert int(a['common_overlap_rejected']) == 1
        assert int(a['admitted']) == 1
        assert int(b['admitted']) == 1
        assert int(c['admitted']) == 1


def test_unknown_flow_separate_and_a_not_b_contrast(tmp_path):
    warm = DAY - timedelta(days=1)
    unknown = tmp_path / 'unknown'
    save_day(unknown, warm, base_day(), flat_taker())
    bars, _ = long_trigger_day()
    save_day(unknown, DAY, bars, None)  # absent taker column -> unknown
    rows = study_rows(unknown, [('design', DAY, DAY)])
    a = find_row(rows, window='design', side='LONG', horizon_minutes=15, group='A')
    b = find_row(rows, window='design', side='LONG', horizon_minutes=15, group='B')
    c = find_row(rows, window='design', side='LONG', horizon_minutes=15, group='C')
    rej = find_row(rows, window='design', side='LONG', horizon_minutes=15,
                   group='B_flow_reject')
    unk = find_row(rows, window='design', side='LONG', horizon_minutes=15,
                   group='B_flow_unknown')
    assert int(a['admitted']) == 1 and int(a['flow_unknown']) == 1
    assert int(a['flow_pass']) == 0 and int(a['flow_reject']) == 0
    assert int(b['admitted']) == 1 and int(c['admitted']) == 0
    assert int(rej['admitted']) == 0 and int(unk['admitted']) == 1

    # Inflate ATR14 from a warmup bar inside the trailing 14 but outside the
    # last 8 completed 15m bars: trend+trigger A exists but pullback is false.
    not_b = tmp_path / 'not_b'
    wbars = base_day()
    wbars[1305] = [100., 200., 1., 100., 10.]  # prev day 21:45-22:00 bar
    save_day(not_b, warm, wbars, flat_taker())
    save_day(not_b, DAY, *long_trigger_day())
    rows = study_rows(not_b, [('design', DAY, DAY)])
    a = find_row(rows, window='design', side='LONG', horizon_minutes=15, group='A')
    b = find_row(rows, window='design', side='LONG', horizon_minutes=15, group='B')
    nb = find_row(rows, window='design', side='LONG', horizon_minutes=15,
                  group='A_not_B')
    assert int(a['admitted']) == 1 and int(b['admitted']) == 0
    assert int(nb['admitted']) == 1


def test_mirror_short_side_and_all_four_fixed_horizons(tmp_path):
    warm = DAY - timedelta(days=1)
    save_day(tmp_path, warm, base_day(), flat_taker())
    bars, taker = short_trigger_day()
    for minute, price in ((75, 90.), (90, 100.), (120, 90.), (180, 110.)):
        set_exit_open(bars, minute, price)
    save_day(tmp_path, DAY, bars, taker)
    rows = study_rows(tmp_path, [('design', DAY, DAY)])
    expected = {15: 1000., 30: 0., 60: 1000., 120: -1000.}
    for horizon, gross in expected.items():
        a = find_row(rows, window='design', side='SHORT', horizon_minutes=horizon, group='A')
        b = find_row(rows, window='design', side='SHORT', horizon_minutes=horizon, group='B')
        c = find_row(rows, window='design', side='SHORT', horizon_minutes=horizon, group='C')
        assert int(a['admitted']) == 1 and int(a['scored']) == 1
        assert int(b['admitted']) == 1 and int(c['admitted']) == 1
        assert float(a['gross_mean_bps']) == pytest.approx(gross)


def test_cli_next_open_entry_and_path_entry_missing_censor(tmp_path):
    warm = DAY - timedelta(days=1)
    data = tmp_path / 'input'
    save_day(data, warm, base_day(), flat_taker())
    save_day(data, DAY, *long_trigger_day(exit_opens={75: 110., 90: 100., 120: 120., 180: 90.}))
    rows = study_rows(data, [('design', DAY, DAY)])
    expected = {15: 1000., 30: 0., 60: 2000., 120: -1000.}
    for horizon, gross in expected.items():
        a = find_row(rows, window='design', side='LONG', horizon_minutes=horizon, group='A')
        assert int(a['scored']) == 1
        assert float(a['gross_mean_bps']) == pytest.approx(gross)
        assert float(a['margin_after_cost_bps']) == pytest.approx(gross - 13.0)
        ci_low = float(a['gross_day_ci_low_bps'])
        ci_high = float(a['gross_day_ci_high_bps'])
        assert ci_low <= gross + 1e-9 and gross <= ci_high + 1e-9
        assert ci_low == pytest.approx(gross) and ci_high == pytest.approx(gross)

    # Missing exact next-1m open -> entry_unavailable, never forward searched.
    missing = tmp_path / 'missing_entry'
    save_day(missing, warm, base_day(), flat_taker())
    bars, taker = long_trigger_day()
    bars[60] = [math.nan] * 5
    save_day(missing, DAY, bars, taker)
    row = find_row(study_rows(missing, [('design', DAY, DAY)]),
                   window='design', side='LONG', horizon_minutes=15, group='A')
    assert int(row['entry_unavailable']) == 1 and int(row['scored']) == 0

    # Gap in the exact hold path -> path_unavailable.
    gap = tmp_path / 'gap_path'
    save_day(gap, warm, base_day(), flat_taker())
    bars, taker = long_trigger_day()
    bars[70] = [math.nan] * 5
    bars[75] = [math.nan] * 5
    bars[76] = [110., 111., 109., 110., 10.]
    save_day(gap, DAY, bars, taker)
    row = find_row(study_rows(gap, [('design', DAY, DAY)]),
                   window='design', side='LONG', horizon_minutes=15, group='A')
    assert int(row['path_unavailable']) == 1 and int(row['scored']) == 0


def test_three_window_independence_later_poison_leaves_design_eval_rows(tmp_path):
    data = tmp_path / 'input'
    for offset in range(0, 5):
        day = DAY + timedelta(days=offset)
        save_day(data, day, base_day(), flat_taker())
    design = DAY
    evaluation = DAY + timedelta(days=2)
    later = DAY + timedelta(days=4)
    save_day(data, design - timedelta(days=1), base_day(), flat_taker())
    save_day(data, evaluation - timedelta(days=1), base_day(), flat_taker())
    save_day(data, later - timedelta(days=1), base_day(), flat_taker())
    save_day(data, design, *long_trigger_day(exit_opens={75: 110.}))
    save_day(data, evaluation, *long_trigger_day(exit_opens={75: 110.}))
    save_day(data, later, *long_trigger_day(exit_opens={75: 110.}))
    windows = [('design', design, design), ('eval', evaluation, evaluation),
               ('later', later, later)]
    first = study_rows(data, windows)
    poisoned_bars = base_day() * 50.
    poisoned_bars[79] = [100., 500., 1., 400., 999.]
    save_day(data, later, poisoned_bars, flat_taker())
    second = study_rows(data, windows)
    assert [row for row in first if row['window'] == 'design'] == [
        row for row in second if row['window'] == 'design']
    assert [row for row in first if row['window'] == 'eval'] == [
        row for row in second if row['window'] == 'eval']
    # Floors are label-based: design 60/120, eval and later 30/90.
    for label, count, days in (('design', 60, 120), ('eval', 30, 90), ('later', 30, 90)):
        row = find_row(first, window=label, side='LONG', horizon_minutes=15, group='A')
        assert row['count_floor'] == count and row['days_floor'] == days
        assert row['floors_met'] is False


def test_cli_help_invalid_args_no_output_and_resource_abort(tmp_path):
    help_result = subprocess.run([sys.executable, '-B', str(SCRIPT), '--help'],
                                 capture_output=True, text=True, timeout=60)
    assert help_result.returncode == 0 and help_result.stderr == ''
    assert 'trend_pullback_study.py' in help_result.stdout
    assert '--window' in help_result.stdout
    assert 'Exit codes: 0 reports written, 2 invalid inputs or IO error, 3 memory abort.' in help_result.stdout

    data = tmp_path / 'input'
    out = tmp_path / 'out'
    invalid_cases = [
        [('design', DAY + timedelta(days=1), DAY + timedelta(days=1)),
         ('eval', DAY, DAY)],
        [('design', DAY, DAY + timedelta(days=1)),
         ('eval', DAY + timedelta(days=1), DAY + timedelta(days=2))],
        [('design', DAY, DAY), ('design', DAY + timedelta(days=1), DAY + timedelta(days=1))],
        [('design', DAY, DAY), ('bad label', DAY + timedelta(days=1), DAY + timedelta(days=1))],
        [('design', '2026-1-2', '2026-1-3')],
    ]
    for windows in invalid_cases:
        result = run_cli(data, out, windows)
        assert (result.returncode, result.stdout) == (2, ''), (windows, result.stderr)
        assert result.stderr.startswith('trend_pullback_study: error: ')
        assert not out.exists()

    abort = subprocess.run(
        [sys.executable, '-B', str(SCRIPT), '--data-dir', str(data), '--out', str(out),
         '--window', f'design:{DAY}:{DAY}', '--min-free-ram-gb', '1000000'],
        capture_output=True, text=True, timeout=60)
    assert (abort.returncode, abort.stdout) == (3, '')
    assert abort.stderr.startswith('trend_pullback_study: available system RAM ')
    assert abort.stderr.endswith('scan aborted\n')
    assert not out.exists()


def test_staging_resource_abort_publishes_nothing(tmp_path, monkeypatch, capsys):
    from backend_nautilus.analysis.edge_scan import safety
    from backend_nautilus.analysis.trend_pullback.cli import cli_main

    data = tmp_path / 'input'
    save_day(data, DAY - timedelta(days=1), base_day(), flat_taker())
    save_day(data, DAY, *long_trigger_day())
    save_day(data, DAY + timedelta(days=1), base_day(), flat_taker())

    def staged():
        return any(tmp_path.glob('.trend-pullback-*/report/results.csv'))

    monkeypatch.setattr(safety, 'available_ram_bytes', lambda: 0 if staged() else 2**31)
    out = tmp_path / 'out'
    code = cli_main([
        '--data-dir', str(data), '--out', str(out),
        '--window', f'design:{DAY}:{DAY}',
        '--window', f'eval:{DAY + timedelta(days=1)}:{DAY + timedelta(days=1)}',
        '--min-free-ram-gb', '1',
    ])
    assert code == 3
    captured = capsys.readouterr()
    assert captured.out == ''
    assert captured.err.startswith('trend_pullback_study: available system RAM ')
    assert captured.err.endswith('scan aborted\n')
    assert list(tmp_path.iterdir()) == [data]


def test_cli_deterministic_artifacts_three_windows_and_columns(tmp_path):
    data = tmp_path / 'input'
    for offset in range(0, 5):
        save_day(data, DAY + timedelta(days=offset), base_day(), flat_taker())
    for offset in (0, 2, 4):
        day = DAY + timedelta(days=offset)
        save_day(data, day - timedelta(days=1), base_day(), flat_taker())
        save_day(data, day, *long_trigger_day(exit_opens={75: 110.}))
    windows = [('design', DAY, DAY), ('eval', DAY + timedelta(days=2), DAY + timedelta(days=2)),
               ('later', DAY + timedelta(days=4), DAY + timedelta(days=4))]
    outputs = []
    for name in ('a', 'b'):
        out = tmp_path / name
        result = run_cli(data, out, windows)
        assert (result.returncode, result.stderr) == (0, ''), result.stderr
        outputs.append(out)
    for fname in ('results.csv', 'SUMMARY.md'):
        assert (outputs[0] / fname).read_bytes() == (outputs[1] / fname).read_bytes()
    rows = read_csv(outputs[0] / 'results.csv')
    assert len(rows) == 3 * 2 * 4 * 6
    assert [row['window'] for row in rows[:48]] == ['design'] * 48
    assert [row['window'] for row in rows[48:96]] == ['eval'] * 48
    assert [row['window'] for row in rows[96:]] == ['later'] * 48
    row = find_row(rows, window='design', side='LONG', horizon_minutes=15, group='A')
    assert float(row['gross_mean_bps']) == pytest.approx(1000.0)
    assert float(row['margin_after_cost_bps']) == pytest.approx(987.0)
    assert row['diagnostic_cost_bps'] == '13'
    summary = (outputs[0] / 'SUMMARY.md').read_text(encoding='utf-8')
    assert 'Trend Pullback Study' in summary
    assert 'design' in summary and 'eval' in summary and 'later' in summary
    assert '2020-01-02' in summary and '2022-12-31' in summary
    assert '2023-01-01' in summary and '2025-10-31' in summary
    assert '2026-01-01' in summary and '2026-12-12' in summary
    assert 'coverage' in summary.lower() or 'Coverage' in summary


@pytest.mark.parametrize("option", ["--data-dir", "--extra-klines-dir"])
def test_cli_rejects_file_as_input_directory(tmp_path, option):
    data = tmp_path / "input"
    save_day(data, DAY, base_day(), flat_taker())
    sample = data / "btcusdt" / "klines_1m" / f"{DAY}.parquet"
    before = sample.read_bytes()
    out = tmp_path / "out"
    primary = sample if option == "--data-dir" else data
    extra = ("--extra-klines-dir", str(sample)) if option == "--extra-klines-dir" else ()
    result = run_cli(primary, out, [("design", DAY, DAY)], extra=extra)
    assert (result.returncode, result.stdout) == (2, "")
    assert result.stderr == (
        f"trend_pullback_study: error: {option} must be an existing directory: "
        f"{primary if option == '--data-dir' else sample}\n")
    assert not out.exists()
    assert sample.read_bytes() == before


@pytest.mark.parametrize("option", ["--data-dir", "--extra-klines-dir"])
def test_cli_rejects_nonexistent_input_directory(tmp_path, option):
    data = tmp_path / "input"
    save_day(data, DAY, base_day(), flat_taker())
    missing = tmp_path / "missing"
    out = tmp_path / "out"
    primary = missing if option == "--data-dir" else data
    extra = ("--extra-klines-dir", str(missing)) if option == "--extra-klines-dir" else ()
    result = run_cli(primary, out, [("design", DAY, DAY)], extra=extra)
    assert (result.returncode, result.stdout) == (2, "")
    assert result.stderr == (
        f"trend_pullback_study: error: {option} must be an existing directory: {missing}\n")
    assert not out.exists()


def test_common_admission_does_not_replace_first_a_with_later_b(tmp_path):
    warm = base_day()
    warm[1360] = [100., 200., 20., 100., 10.]
    bars = np.tile([110., 111., 109., 110., 10.], (1440, 1))
    bars[55:60] = [114., 115., 109., 114., 10.]
    bars[60:65] = [125., 130., 106., 125., 10.]
    bars[70:75] = [136., 140., 110., 136., 10.]
    save_day(tmp_path, DAY - timedelta(days=1), warm, flat_taker())
    save_day(tmp_path, DAY, bars, flat_taker(6.))
    rows = study_rows(tmp_path, [("design", DAY, DAY)])
    groups = ("A", "B", "C", "A_not_B")
    for horizon, expected in ((15, (2, 1, 1, 1)), (30, (1, 0, 0, 1))):
        assert tuple(
            find_row(rows, side="LONG", horizon_minutes=horizon, group=group)["admitted"]
            for group in groups
        ) == expected
