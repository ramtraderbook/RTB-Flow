"""Behavioral tests for the standalone BTC swing-horizon research study."""
from __future__ import annotations

import csv
from datetime import date, timedelta, datetime, timezone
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
SCRIPT = ROOT / 'scripts' / 'research' / 'swing_horizon_study.py'
MS = 60_000
DAY = date(2026, 1, 2)
WARM = DAY - timedelta(days=1)
WINDOWS = (
    ('design', date(2020, 1, 2), date(2022, 12, 31)),
    ('eval', date(2023, 1, 1), date(2025, 10, 31)),
    ('later', date(2026, 1, 1), date(2026, 12, 12)),
)


def flat_day(price=100.0, volume=10.0):
    return np.tile([price, price + 1.0, price - 1.0, price, volume], (1440, 1))


def flat_taker(value=5.0):
    return np.full(1440, value, dtype=float)


def save_day(root, day, bars, taker_buy=None):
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
    pq.write_table(pa.table(data), path)


def save_flat_days(root, last_day, days, close=100.0, taker=5.0):
    for offset in range(days, 0, -1):
        save_day(root, last_day - timedelta(days=offset),
                 flat_day(close), flat_taker(taker))


def set_4h_bar(bars, index, open_, high, low, close, volume=10.0):
    start = index * 240
    bars[start:start + 240] = [open_, high, low, close, volume]


def signal_4h_day():
    """One completed 4h bar (00-04) close 110 triggers tsmom LONG after flat warmup."""
    bars = flat_day()
    bars[239] = [100.0, 111.0, 99.0, 110.0, 10.0]
    bars[480] = [110.0, 111.0, 109.0, 110.0, 10.0]  # exit open at entry 04:00 + 4h
    return bars


def study_result(root, windows, *, funding_rates=None, resamples=16, seed=7):
    from backend_nautilus.analysis.compression_study.source import CompressionMarketSource
    from backend_nautilus.analysis.swing_horizon.engine import Config, Window, run_study
    config = Config(tuple(Window(name, first, last) for name, first, last in windows),
                    bootstrap_resamples=resamples, seed=seed)
    return run_study(CompressionMarketSource(root), config, funding_rates=funding_rates)


def study_rows(root, windows, **kwargs):
    return study_result(root, windows, **kwargs).rows


def find_row(rows, **keys):
    matches = [row for row in rows
               if all(str(row[key]) == str(value) for key, value in keys.items())]
    assert len(matches) == 1, (keys, len(matches))
    return matches[0]


def read_csv(path):
    with path.open(encoding='utf-8', newline='') as fh:
        return list(csv.DictReader(fh))


def run_cli(data, out, windows, *, extra=(), timeout=120):
    args = [sys.executable, '-B', str(SCRIPT), '--data-dir', str(data),
            '--out', str(out), '--min-free-ram-gb', '0',
            '--bootstrap-resamples', '16', *extra]
    for label, first, last in windows:
        args += ['--window', f'{label}:{first}:{last}']
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def test_tf_aggregation_warmup_and_first_eligible_decision(tmp_path):
    # No warmup files: 21 consecutive days grow 4h and 1D histories inside the window.
    root = tmp_path / 'cold'
    for offset in range(21):
        save_day(root, DAY + timedelta(days=offset), flat_day(), flat_taker())
    first = study_result(root, [('design', DAY, DAY + timedelta(days=20))])
    assert first.first_eligible['design'][240] == f'{DAY + timedelta(days=5)}T04:00:00Z'
    assert first.first_eligible['design'][1440] == f'{DAY + timedelta(days=21)}T00:00:00Z'

    # Five preceding UTC days supply exactly 30 completed 4h bars for eligibility
    # on the first window bar; only five 1D bars leave 1D ineligible.
    warm = tmp_path / 'warm'
    for offset in range(5, 0, -1):
        save_day(warm, DAY - timedelta(days=offset), flat_day(), flat_taker())
    save_day(warm, DAY, flat_day(), flat_taker())
    second = study_result(warm, [('design', DAY, DAY)])
    assert second.first_eligible['design'][240] == f'{DAY}T04:00:00Z'
    assert second.first_eligible['design'][1440] is None


def test_state_tsmom_donchian_strict_mirror_and_reset():
    from backend_nautilus.analysis.swing_horizon.engine import TFState

    def feed(state, idx, close, *, high=101.0, low=99.0, open_=100.0, complete=True):
        return state.feed(idx * state.tf, complete, open_, high, low, close)

    state = TFState(240)
    for i in range(6):
        assert feed(state, i, 100.0)[0] == {}
    signals, eligible = feed(state, 6, 101.0)
    assert signals == {'tsmom_4h_lb6': 1} and eligible is False
    signals, _ = feed(state, 7, 100.0)  # equality with close 6 bars back: no signal
    assert signals == {}
    signals, _ = feed(state, 8, 99.0)
    assert signals == {'tsmom_4h_lb6': -1}

    # 1D tsmom lb1 vs lb7 can disagree; both are separate mirrored rules.
    daily = TFState(1440)
    closes = [200.0] + [100.0] * 6
    for i, close in enumerate(closes):
        daily.feed(i * 1440, True, 100.0, 101.0, 99.0, close)
    signals, _ = daily.feed(7 * 1440, True, 100.0, 102.0, 99.0, 101.0)
    assert signals['tsmom_1d_lb1'] == 1
    assert signals['tsmom_1d_lb7'] == -1
    signals, _ = daily.feed(8 * 1440, True, 100.0, 101.0, 99.0, daily.bars[-1][3])
    assert 'tsmom_1d_lb1' not in signals

    # Strict Donchian equality does not trigger; mirrored sides do.
    for tf, prior, rule in (
        (1440, 20, 'donchian_1d_lb20'),
        (240, 30, 'donchian_4h_lb30'),
    ):
        st = TFState(tf)
        for i in range(prior):
            st.feed(i * tf, True, 100.0, 101.0, 99.0, 100.0)
        assert rule not in st.feed(prior * tf, True, 100.0, 101.0, 99.0, 101.0)[0]
        assert rule not in st.feed((prior + 1) * tf, True, 100.0, 101.0, 99.0, 99.0)[0]
        assert st.feed((prior + 2) * tf, True, 100.0, 102.0, 99.0, 101.1)[0][rule] == 1
        assert st.feed((prior + 3) * tf, True, 100.0, 101.0, 98.0, 98.9)[0][rule] == -1

    # Incomplete bar and a skipped bar reset history; contiguous midnight does not.
    st = TFState(240)
    for i in range(6):
        st.feed(i * 240, True, 100.0, 101.0, 99.0, 100.0)
    st.feed(6 * 240, True, 100.0, 101.0, 99.0, 101.0)
    assert len(st.bars) == 7
    assert st.feed(7 * 240, False, math.nan, math.nan, math.nan, math.nan) == ({}, False)
    assert len(st.bars) == 0
    for i in range(6):
        st.feed((8 + i) * 240, True, 100.0, 101.0, 99.0, 100.0)
    signals, _ = st.feed(14 * 240, True, 100.0, 101.0, 99.0, 100.0)
    assert signals == {}
    st.feed(16 * 240, True, 100.0, 101.0, 99.0, 101.0)  # skipped bar resets
    assert len(st.bars) == 1


def test_state_large_move_atr_causality_inclusive_both_tfs_mirror():
    from backend_nautilus.analysis.swing_horizon.engine import TFState

    for tf, name in ((240, '4h'), (1440, '1d')):
        st = TFState(tf)
        for i in range(14):
            st.feed(i * tf, True, 100.0, 101.0, 99.0, 100.0)
        assert st.trs and abs(sum(st.trs) / 14 - 2.0) < 1e-12
        # Decision bar owns a huge range, but its own TR is excluded from its ATR.
        # |close-open| = 4 == 2.0 * ATR(2.0) is inclusive; mirrored cont/rev sides.
        signals, _ = st.feed(14 * tf, True, 100.0, 300.0, 1.0, 104.0)
        assert signals[f'large_move_cont_{name}'] == 1
        assert signals[f'large_move_rev_{name}'] == -1
        # That huge TR now enters the next bar's trailing ATR, suppressing move 4.
        assert f'large_move_cont_{name}' not in st.feed(
            15 * tf, True, 100.0, 106.0, 99.0, 104.0)[0]
        # Mirror: down bar triggers cont SHORT and rev LONG.
        fresh = TFState(tf)
        for i in range(14):
            fresh.feed(i * tf, True, 100.0, 101.0, 99.0, 100.0)
        signals, _ = fresh.feed(14 * tf, True, 104.0, 105.0, 99.0, 100.0)
        assert signals[f'large_move_cont_{name}'] == -1
        assert signals[f'large_move_rev_{name}'] == 1
        # Just below inclusive boundary does not trigger; 13 prior bars are not enough.
        below = TFState(tf)
        for i in range(14):
            below.feed(i * tf, True, 100.0, 101.0, 99.0, 100.0)
        assert f'large_move_cont_{name}' not in below.feed(
            14 * tf, True, 100.0, 106.0, 99.0, 103.9999)[0]
        short = TFState(tf)
        for i in range(13):
            short.feed(i * tf, True, 100.0, 101.0, 99.0, 100.0)
        assert f'large_move_cont_{name}' not in short.feed(
            13 * tf, True, 100.0, 130.0, 99.0, 104.0)[0]


def test_flow_alignment_strict_positive_exact_zero_decimal_and_mirror():
    from backend_nautilus.analysis.swing_horizon.engine import flow_alignment

    volume = np.array([0.10] * 5)
    assert flow_alignment(1, volume, np.array([0.06] * 5))[0] == 'aligned'
    assert flow_alignment(-1, volume, np.array([0.04] * 5))[0] == 'aligned'
    assert flow_alignment(1, volume, np.array([0.04] * 5))[0] == 'reject'
    assert flow_alignment(-1, volume, np.array([0.06] * 5))[0] == 'reject'
    # Exact zero is reject (strict > 0), not aligned and not unknown.
    assert flow_alignment(1, volume, np.array([0.05] * 5))[0] == 'reject'
    assert flow_alignment(-1, volume, np.array([0.05] * 5))[0] == 'reject'
    # Exact Decimal boundary handles representations that sum to exact zero.
    assert flow_alignment(1, np.array([0.1, 0.2]), np.array([0.05, 0.1]))[0] == 'reject'
    assert flow_alignment(1, np.array([0.1, 0.2]), np.array([0.0500001, 0.1]))[0] == 'aligned'
    # Invalid/missing/zero aggression is unknown, never zero/reject.
    assert flow_alignment(1, np.array([10.0, 10.0]), np.array([5.0, np.nan]))[0] == 'unknown'
    assert flow_alignment(1, np.array([0.0, 0.0]), np.array([0.0, 0.0]))[0] == 'unknown'
    assert flow_alignment(1, np.array([10.0, 10.0]), np.array([11.0, 0.0]))[0] == 'unknown'


def test_funding_bps_sign_grid_boundaries_and_coverage_unknown():
    from backend_nautilus.analysis.swing_horizon.engine import (
        abs_minutes_to_ms, funding_bps_for_trade,
    )

    base = date(2026, 1, 2).toordinal() * 1440
    grid = 28_800_000
    entry = base + 4 * 60      # 04:00 UTC
    t8 = abs_minutes_to_ms(base + 8 * 60)
    t16 = abs_minutes_to_ms(base + 16 * 60)
    t24 = abs_minutes_to_ms(base + 24 * 60)
    assert t8 % grid == 0
    rates = {t8: 0.0001, t16: -0.00005, t24: 0.0002}

    # Long pays positive funding: entry 04:00, exit 08:00 includes settlement at 08:00.
    known, value = funding_bps_for_trade(1, entry, 240, rates)
    assert known is True and value == pytest.approx(-1.0)
    known, value = funding_bps_for_trade(-1, entry, 240, rates)
    assert known is True and value == pytest.approx(1.0)
    # Entry exactly on a settlement excludes it; exit exactly on one includes it.
    entry_8 = base + 8 * 60
    known, value = funding_bps_for_trade(1, entry_8, 480, rates)  # 08:00 -> 16:00
    assert known is True and value == pytest.approx(0.5)  # -(-0.00005)*10000
    # Two settlements; one missing makes the whole trade unknown.
    assert funding_bps_for_trade(1, entry, 720, {t8: 0.0001}) == (False, None)
    known, value = funding_bps_for_trade(1, entry, 720, rates)
    # t8 + t16 = 0.00005 -> long funding -0.5 bps
    assert known is True and value == pytest.approx(-0.5)
    # No settlement inside the hold window is known zero funding.
    assert funding_bps_for_trade(1, base + 1, 240, {}) == (True, 0.0)


def test_funding_diagnostic_columns_never_mix_into_gross(tmp_path):
    from backend_nautilus.analysis.swing_horizon.engine import abs_minutes_to_ms

    save_flat_days(tmp_path, DAY, 5)
    save_day(tmp_path, DAY, signal_4h_day(), flat_taker(6.0))
    base = DAY.toordinal() * 1440
    t8 = abs_minutes_to_ms(base + 480)
    without = find_row(study_rows(tmp_path, [('design', DAY, DAY)]),
                       window='design', rule='tsmom_4h_lb6', side='LONG',
                       horizon_minutes=240, group='base')
    with_funding = find_row(
        study_rows(tmp_path, [('design', DAY, DAY)], funding_rates={t8: 0.0001}),
        window='design', rule='tsmom_4h_lb6', side='LONG',
        horizon_minutes=240, group='base')
    assert with_funding['gross_mean_bps'] == pytest.approx(without['gross_mean_bps'])
    assert float(with_funding['gross_mean_bps']) == pytest.approx(1000.0)
    assert int(with_funding['funding_known']) == 1
    assert int(with_funding['funding_unknown']) == 0
    assert float(with_funding['funding_mean_bps']) == pytest.approx(-1.0)
    assert float(with_funding['margin_after_cost_and_funding_bps']) == pytest.approx(
        1000.0 - 13.0 - 1.0)
    assert without['funding_mean_bps'] is None

    unknown = find_row(
        study_rows(tmp_path, [('design', DAY, DAY)], funding_rates={}),
        window='design', rule='tsmom_4h_lb6', side='LONG',
        horizon_minutes=240, group='base')
    assert int(unknown['funding_known']) == 0
    assert int(unknown['funding_unknown']) == 1
    assert unknown['funding_mean_bps'] is None
    assert unknown['margin_after_cost_and_funding_bps'] is None
    assert unknown['gross_mean_bps'] == pytest.approx(without['gross_mean_bps'])


def test_admission_non_overlap_and_next_open_path_split_censor(tmp_path):
    save_flat_days(tmp_path, DAY, 5)
    bars = flat_day()
    set_4h_bar(bars, 0, 100.0, 111.0, 99.0, 110.0)
    set_4h_bar(bars, 1, 110.0, 121.0, 109.0, 120.0)
    set_4h_bar(bars, 2, 120.0, 121.0, 99.0, 100.0)
    set_4h_bar(bars, 3, 100.0, 101.0, 99.0, 100.0)
    set_4h_bar(bars, 4, 100.0, 101.0, 99.0, 100.0)
    set_4h_bar(bars, 5, 100.0, 101.0, 99.0, 100.0)
    # Two extra consecutive tsmom LONG bars inside day 0: closes at minute 239,
    # 479, 719 vs warmup close 100 -> entries 04:00, 08:00, 12:00.
    bars[239] = [100.0, 111.0, 99.0, 110.0, 10.0]
    bars[479] = [110.0, 121.0, 99.0, 120.0, 10.0]
    bars[719] = [120.0, 131.0, 99.0, 130.0, 10.0]
    for minute in (240, 480, 720, 960):
        bars[minute] = [100.0, 101.0, 99.0, 100.0, 10.0]
    save_day(tmp_path, DAY, bars, flat_taker(6.0))
    rows = study_rows(tmp_path, [('design', DAY, DAY)])
    expected = {240: (3, 0), 720: (1, 2), 1440: (1, 2)}
    for horizon, (admitted, overlap) in expected.items():
        row = find_row(rows, window='design', rule='tsmom_4h_lb6', side='LONG',
                       horizon_minutes=horizon, group='base')
        assert int(row['raw_events']) == 3
        assert int(row['admitted']) == admitted
        assert int(row['common_overlap_rejected']) == overlap
    h240 = find_row(rows, window='design', rule='tsmom_4h_lb6', side='LONG',
                    horizon_minutes=240, group='base')
    assert int(h240['scored']) == 3
    assert float(h240['gross_mean_bps']) == pytest.approx(0.0)
    h1440 = find_row(rows, window='design', rule='tsmom_4h_lb6', side='LONG',
                     horizon_minutes=1440, group='base')
    assert int(h1440['split_censored']) == 1 and int(h1440['scored']) == 0

    # Missing exact next open, path gap and window crossing fail closed.
    missing_entry = bars.copy()
    missing_entry[240, :] = math.nan
    save_day(tmp_path, DAY, missing_entry, flat_taker(6.0))
    row = find_row(study_rows(tmp_path, [('design', DAY, DAY)]),
                   window='design', rule='tsmom_4h_lb6', side='LONG',
                   horizon_minutes=240, group='base')
    assert int(row['entry_unavailable']) == 1 and int(row['scored']) == 0

    gap = bars.copy()
    gap[300, :] = math.nan  # path gap between entry 04:00 and exit 08:00
    save_day(tmp_path, DAY, gap, flat_taker(6.0))
    row = find_row(study_rows(tmp_path, [('design', DAY, DAY)]),
                   window='design', rule='tsmom_4h_lb6', side='LONG',
                   horizon_minutes=240, group='base')
    assert int(row['path_unavailable']) == 1 and int(row['scored']) == 0


def test_drift_baseline_admission_and_timing_value(tmp_path):
    save_flat_days(tmp_path, DAY, 5)
    bars = flat_day()
    bars[239] = [100.0, 111.0, 99.0, 110.0, 10.0]  # tsmom LONG signal at 04:00
    # Opens at successive 4h entry/exit boundaries: 04:00, 08:00, 12:00, 16:00, 20:00.
    for minute, price in ((240, 100.0), (480, 110.0), (720, 100.0),
                          (960, 90.0), (1200, 95.0)):
        bars[minute] = [price, max(price, 100.0) + 1.0,
                        min(price, 100.0) - 1.0, price, 10.0]
    save_day(tmp_path, DAY, bars, flat_taker(6.0))
    rows = study_rows(tmp_path, [('design', DAY, DAY)])
    base = find_row(rows, window='design', rule='tsmom_4h_lb6', side='LONG',
                    horizon_minutes=240, group='base')
    assert float(base['gross_mean_bps']) == pytest.approx(1000.0)  # entry 100 -> exit 110
    expected_baseline = (1000.0 + (100.0 / 110.0 - 1.0) * 10000.0 - 1000.0 +
                         (95.0 / 90.0 - 1.0) * 10000.0) / 4.0
    assert int(base['baseline_admitted']) == 6
    assert int(base['baseline_scored']) == 4
    assert float(base['baseline_gross_mean_bps']) == pytest.approx(expected_baseline)
    assert float(base['timing_value_bps']) == pytest.approx(
        1000.0 - expected_baseline)
    h720 = find_row(rows, window='design', rule='tsmom_4h_lb6', side='LONG',
                    horizon_minutes=720, group='base')
    assert int(h720['baseline_admitted']) == 2
    assert int(h720['baseline_scored']) == 1
    assert float(h720['baseline_gross_mean_bps']) == pytest.approx(-1000.0)
    h1440 = find_row(rows, window='design', rule='tsmom_4h_lb6', side='LONG',
                     horizon_minutes=1440, group='base')
    assert int(h1440['baseline_admitted']) == 1
    assert int(h1440['baseline_scored']) == 0
    assert h1440['baseline_gross_mean_bps'] is None


@pytest.mark.parametrize('side,closes,day_takers', [
    ('LONG', [99, 100, 101, 102, 102], [6.0, 5.0, None, 5.0]),
    ('SHORT', [105, 104, 103, 102, 102], [4.0, 5.0, None, 5.0]),
])
def test_nested_flow_partition_long_and_short_1d(tmp_path, side, closes, day_takers):
    root = tmp_path / side
    save_flat_days(root, DAY, 20, close=float(closes[0]))
    for offset in range(4):
        close_price = float(closes[offset + 1])
        value = day_takers[offset]
        if value is None:
            taker = flat_taker(6.0)
            taker[500] = np.nan  # one unknown flow minute makes the decision bar unknown
        else:
            taker = flat_taker(value)
        save_day(root, DAY + timedelta(days=offset),
                 flat_day(close_price), taker)
    rows = study_rows(root, [('design', DAY, DAY + timedelta(days=3))])
    for horizon in (240, 720, 1440):
        base = find_row(rows, window='design', rule='tsmom_1d_lb1', side=side,
                        horizon_minutes=horizon, group='base')
        aligned = find_row(rows, window='design', rule='tsmom_1d_lb1', side=side,
                           horizon_minutes=horizon, group='flow_aligned')
        reject = find_row(rows, window='design', rule='tsmom_1d_lb1', side=side,
                          horizon_minutes=horizon, group='flow_reject')
        unknown = find_row(rows, window='design', rule='tsmom_1d_lb1', side=side,
                           horizon_minutes=horizon, group='flow_unknown')
        assert int(base['admitted']) == 3
        assert int(base['flow_aligned']) == 1
        assert int(base['flow_reject']) == 1
        assert int(base['flow_unknown']) == 1
        assert int(base['admitted']) == (int(aligned['admitted']) +
                                         int(reject['admitted']) +
                                         int(unknown['admitted']))
        assert int(aligned['admitted']) == 1
        assert int(reject['admitted']) == 1
        assert int(unknown['admitted']) == 1
    opposite = 'SHORT' if side == 'LONG' else 'LONG'
    other = find_row(rows, window='design', rule='tsmom_1d_lb1', side=opposite,
                     horizon_minutes=240, group='base')
    assert int(other['admitted']) == 0


def test_later_window_poison_keeps_design_eval_rows_byte_identical(tmp_path):
    data = tmp_path / 'input'
    windows = [('design', DAY, DAY), ('eval', DAY + timedelta(days=2), DAY + timedelta(days=2)),
               ('later', DAY + timedelta(days=4), DAY + timedelta(days=4))]
    for delta in range(-5, 5):
        day = DAY + timedelta(days=delta)
        if delta in (0, 2, 4):
            save_day(data, day, signal_4h_day(), flat_taker(6.0))
        else:
            save_day(data, day, flat_day(), flat_taker())
    out_a = tmp_path / 'a'
    result = run_cli(data, out_a, windows)
    assert (result.returncode, result.stderr) == (0, ''), result.stderr
    csv_a = (out_a / 'results.csv').read_bytes()

    poisoned = flat_day()
    for i in range(6):
        set_4h_bar(poisoned, i, 500.0 + i, 5000.0, 1.0, 400.0 + i)
    save_day(data, windows[2][1], poisoned, flat_taker(9.0))
    out_b = tmp_path / 'b'
    result = run_cli(data, out_b, windows)
    assert (result.returncode, result.stderr) == (0, ''), result.stderr
    csv_b = (out_b / 'results.csv').read_bytes()
    assert csv_a != csv_b
    rows_a = csv_a.decode('utf-8').splitlines()
    rows_b = csv_b.decode('utf-8').splitlines()
    for label in ('design', 'eval'):
        prefix_a = [line for line in rows_a if line.startswith(f'{label},')]
        prefix_b = [line for line in rows_b if line.startswith(f'{label},')]
        assert prefix_a and prefix_a == prefix_b
    assert [line for line in rows_a if line.startswith('later,')] != [
        line for line in rows_b if line.startswith('later,')]


def test_cli_deterministic_artifacts_columns_summary_and_multiplicity(tmp_path):
    data = tmp_path / 'input'
    windows = [('design', DAY, DAY), ('eval', DAY + timedelta(days=2), DAY + timedelta(days=2)),
               ('later', DAY + timedelta(days=4), DAY + timedelta(days=4))]
    for delta in range(-5, 5):
        day = DAY + timedelta(days=delta)
        if delta in (0, 2, 4):
            save_day(data, day, signal_4h_day(), flat_taker(6.0))
        else:
            save_day(data, day, flat_day(), flat_taker())
    outputs = []
    for name in ('a', 'b'):
        out = tmp_path / name
        result = run_cli(data, out, windows)
        assert (result.returncode, result.stderr) == (0, ''), result.stderr
        assert result.stdout.splitlines()[0] == 'rows: 648'
        outputs.append(out)
    for fname in ('results.csv', 'SUMMARY.md'):
        assert (outputs[0] / fname).read_bytes() == (outputs[1] / fname).read_bytes()
    rows = read_csv(outputs[0] / 'results.csv')
    assert len(rows) == 3 * 9 * 2 * 3 * 4
    assert [row['window'] for row in rows[:216]] == ['design'] * 216
    assert [row['window'] for row in rows[216:432]] == ['eval'] * 216
    assert [row['window'] for row in rows[432:]] == ['later'] * 216
    row = find_row(rows, window='design', rule='tsmom_4h_lb6', side='LONG',
                   horizon_minutes=240, group='base')
    assert float(row['gross_mean_bps']) == pytest.approx(1000.0)
    assert float(row['margin_after_cost_bps']) == pytest.approx(987.0)
    assert row['diagnostic_cost_bps'] == '13'
    assert row['count_floor'] == '60' and row['floors_met'] == 'False'
    assert find_row(rows, window='later', rule='tsmom_4h_lb6', side='LONG',
                    horizon_minutes=240, group='base')['count_floor'] == '15'
    summary = (outputs[0] / 'SUMMARY.md').read_text(encoding='utf-8')
    assert 'Swing Horizon Study' in summary
    assert '54' in summary and '162' in summary and '648' in summary
    assert 'rule rows' in summary.lower()
    assert 'first eligible' in summary.lower()
    assert 'design' in summary and 'eval' in summary and 'later' in summary
    assert '2020-01-02' in summary and '2022-12-31' in summary
    assert '2023-01-01' in summary and '2025-10-31' in summary
    assert '2026-01-01' in summary and '2026-12-12' in summary
    help_result = subprocess.run([sys.executable, '-B', str(SCRIPT), '--help'],
                                 capture_output=True, text=True, timeout=60)
    assert help_result.returncode == 0 and help_result.stderr == ''
    assert 'swing_horizon_study.py' in help_result.stdout
    assert '--window' in help_result.stdout and '--funding-file' in help_result.stdout


def test_cli_invalid_windows_paths_no_output_and_memory_abort(tmp_path):
    data = tmp_path / 'input'
    save_day(data, DAY, flat_day(), flat_taker())
    sample = data / 'btcusdt' / 'klines_1m' / f'{DAY}.parquet'
    before = sample.read_bytes()
    out = tmp_path / 'out'
    invalid_windows = [
        [('design', DAY + timedelta(days=1), DAY + timedelta(days=1)),
         ('eval', DAY, DAY)],
        [('design', DAY, DAY + timedelta(days=1)),
         ('eval', DAY + timedelta(days=1), DAY + timedelta(days=2))],
        [('design', DAY, DAY), ('design', DAY + timedelta(days=1), DAY + timedelta(days=1))],
        [('design', DAY, DAY), ('bad label', DAY + timedelta(days=1), DAY + timedelta(days=1))],
        [('design', '2026-1-2', '2026-1-3')],
    ]
    for windows in invalid_windows:
        result = run_cli(data, out, windows)
        assert (result.returncode, result.stdout) == (2, ''), (windows, result.stderr)
        assert result.stderr.startswith('swing_horizon_study: error: ')
        assert not out.exists()

    missing = tmp_path / 'missing'
    bad_cases = [
        (sample, (), '--data-dir must be an existing directory'),
        (missing, (), '--data-dir must be an existing directory'),
        (data, ('--extra-klines-dir', str(sample)), '--extra-klines-dir must be an existing directory'),
        (data, ('--extra-klines-dir', str(missing)), '--extra-klines-dir must be an existing directory'),
        (data, ('--funding-file', str(missing)), '--funding-file must be an existing file'),
    ]
    for primary, extra, message in bad_cases:
        result = run_cli(primary, out, [('design', DAY, DAY)], extra=extra)
        assert (result.returncode, result.stdout) == (2, ''), (extra, result.stderr)
        assert result.stderr.startswith(f'swing_horizon_study: error: {message}')
        assert not out.exists()
    assert sample.read_bytes() == before

    bad_funding = tmp_path / 'funding.json'
    bad_funding.write_text('{"rows": [[1, 0.0001]]}', encoding='utf-8')
    result = run_cli(data, out, [('design', DAY, DAY)],
                     extra=('--funding-file', str(bad_funding)))
    assert (result.returncode, result.stdout) == (2, '')
    assert result.stderr.startswith('swing_horizon_study: error: ')
    assert not out.exists()

    abort = subprocess.run(
        [sys.executable, '-B', str(SCRIPT), '--data-dir', str(data), '--out', str(out),
         '--window', f'design:{DAY}:{DAY}', '--min-free-ram-gb', '1000000'],
        capture_output=True, text=True, timeout=60)
    assert (abort.returncode, abort.stdout) == (3, '')
    assert abort.stderr.startswith('swing_horizon_study: available system RAM ')
    assert abort.stderr.endswith('scan aborted\n')
    assert not out.exists()


def test_staging_resource_abort_publishes_nothing(tmp_path, monkeypatch, capsys):
    from backend_nautilus.analysis.edge_scan import safety
    from backend_nautilus.analysis.swing_horizon.cli import cli_main

    data = tmp_path / 'input'
    save_day(data, WARM, flat_day(), flat_taker())
    save_day(data, DAY, signal_4h_day(), flat_taker(6.0))

    def staged():
        return any(tmp_path.glob('.swing-horizon-*/report/results.csv'))

    monkeypatch.setattr(safety, 'available_ram_bytes', lambda: 0 if staged() else 2**31)
    out = tmp_path / 'out'
    code = cli_main([
        '--data-dir', str(data), '--out', str(out),
        '--window', f'design:{DAY}:{DAY}',
        '--min-free-ram-gb', '1',
    ])
    assert code == 3
    captured = capsys.readouterr()
    assert captured.out == ''
    assert captured.err.startswith('swing_horizon_study: available system RAM ')
    assert captured.err.endswith('scan aborted\n')
    assert list(tmp_path.iterdir()) == [data]


def test_cold_window_does_not_score_before_tf_warmup(tmp_path):  # S2
    start = date(2020, 1, 1)
    for i in range(4):
        save_day(tmp_path, start + timedelta(days=i), flat_day(100 + i), flat_taker())
    result = study_result(tmp_path, [('design', start, start + timedelta(days=3))])
    row = find_row(result.rows, window='design', rule='tsmom_1d_lb1',
                   side='LONG', horizon_minutes=240, group='base')
    assert result.first_eligible['design'][1440] is None
    assert (row['raw_events'], row['scored']) == (0, 0)


@pytest.mark.parametrize('row', [
    [1577836800000, 'NaN'],
    [1577836800000, 0.0001, 'extra'],
])
def test_bad_funding_rows_publish_no_report(tmp_path, row):  # S10-S11
    data = tmp_path / 'data'
    data.mkdir()
    funding = tmp_path / 'funding.json'
    funding.write_text(json.dumps({'rows': [row]}), encoding='utf-8')
    before = funding.read_bytes()
    out = tmp_path / 'report'
    result = run_cli(data, out, [('design', DAY, DAY)],
                     extra=('--funding-file', str(funding)))
    assert result.returncode == 2
    assert result.stdout == ''
    assert result.stderr.startswith('swing_horizon_study: error:')
    assert not out.exists()
    assert funding.read_bytes() == before


def test_daily_24h_hold_exact_exit_and_split(tmp_path):  # S6 (preserve guard)
    # Extend fixture with 20 prior daily bars so 1D longest-lookback warmup is
    # complete before DAY (B1 eligibility gate), keeping all assertions unchanged.
    save_flat_days(tmp_path, DAY, 20)
    entry, exit_day = DAY + timedelta(days=1), DAY + timedelta(days=2)
    for day, close, opening in [(WARM, 100, 100), (DAY, 110, 110),
                                (entry, 110, 100), (exit_day, 110, 125)]:
        bars = flat_day(close)
        bars[0, :4] = [opening, max(close, opening) + 1,
                      min(close, opening) - 1, close]
        save_day(tmp_path, day, bars, flat_taker())

    def row(last):
        return find_row(study_rows(tmp_path, [('design', DAY, last)]),
                        window='design', rule='tsmom_1d_lb1', side='LONG',
                        horizon_minutes=1440, group='base')

    scored, split = row(exit_day), row(entry)
    assert (scored['scored'], scored['gross_mean_bps']) == (1, 2500)
    assert (split['scored'], split['split_censored']) == (0, 1)
    bars[0, :] = float('nan')
    save_day(tmp_path, exit_day, bars, flat_taker())
    missing = row(exit_day)
    assert (missing['scored'], missing['path_unavailable']) == (0, 1)


def test_valid_funding_file_real_schema_passes(tmp_path):
    from backend_nautilus.analysis.swing_horizon.engine import abs_minutes_to_ms

    data = tmp_path / 'data'
    save_flat_days(data, DAY, 5)
    save_day(data, DAY, signal_4h_day(), flat_taker(6.0))
    base = DAY.toordinal() * 1440
    t8 = abs_minutes_to_ms(base + 480)
    funding = tmp_path / 'funding_rates.json'
    funding.write_text(json.dumps({
        'schema_version': '1.0',
        'symbol': 'BTCUSDT',
        'source_url': 'https://fapi.binance.com/fapi/v1/fundingRate',
        'retrieved_at_utc': '2026-12-14T00:56:26.408761+00:00',
        'rows': [[t8 - 28800000, 0.0001], [t8, 0.0001],
                 [t8 + 28800000, 0.0001]],
    }), encoding='utf-8')
    before = funding.read_bytes()
    out = tmp_path / 'report'
    result = run_cli(data, out, [('design', DAY, DAY)],
                     extra=('--funding-file', str(funding)))
    assert (result.returncode, result.stderr) == (0, ''), result.stderr
    assert funding.read_bytes() == before
    rows = read_csv(out / 'results.csv')
    row = find_row(rows, window='design', rule='tsmom_4h_lb6', side='LONG',
                   horizon_minutes=240, group='base')
    assert row['funding_known'] == '1' and row['funding_unknown'] == '0'
    assert float(row['funding_mean_bps']) == pytest.approx(-1.0)
    assert float(row['gross_mean_bps']) == pytest.approx(1000.0)


@pytest.mark.parametrize('rows', [
    [[1577836800000, '0.0001']],
    [[1577836800000, float('nan')]],
    [[1577836800000, float('inf')]],
    [[1577836800000, True]],
    [[True, 0.0001]],
    [[1577836800000.0, 0.0001]],
    [['1577836800000', 0.0001]],
    [[1577836800000]],
    [[1577836800000, 0.0001, 'extra']],
    [[1577836800000, 0.0001], [1577836800000, 0.0002]],
    [[1577836800001, 0.0001]],
])
def test_strict_funding_validation_rejects_malformed_rows(tmp_path, rows):
    from backend_nautilus.analysis.swing_horizon.engine import load_funding_rates

    funding = tmp_path / 'funding.json'
    funding.write_text(json.dumps({'rows': rows}), encoding='utf-8')
    with pytest.raises(ValueError):
        load_funding_rates(funding)
