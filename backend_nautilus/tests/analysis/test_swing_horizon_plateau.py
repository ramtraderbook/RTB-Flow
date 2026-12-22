"""Behavioural tests for the opt-in plateau + intraday swing-horizon mode."""
from __future__ import annotations

import csv
from datetime import date, timedelta
import hashlib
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
WARM_DAYS = 55
PLATEAU_LOOKBACKS = (10, 15, 20, 30, 55)
PLATEAU_HOLDS = (240, 480, 720, 960, 1440)
BASELINE_RESULTS_SHA = (
    '504d782411140775a9a6f1967ff970b922ff9d75234734a14f79de0c900ffb2b')
BASELINE_SUMMARY_SHA = (
    '7c91e9acfe2a708a837e425dba6d728fb0c530e065026bfe3e4551ae0291a656')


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


def save_constant_day(root, day, open_, high, low, close, *,
                      volume=10.0, taker=5.0):
    bars = np.tile([open_, high, low, close, volume], (1440, 1))
    save_day(root, day, bars, flat_taker(taker))


def save_warm_days(root, first_window_day, count=WARM_DAYS):
    for offset in range(count, 0, -1):
        save_constant_day(root, first_window_day - timedelta(days=offset),
                          100.0, 101.0, 99.0, 100.0)


def set_5m_bar(bars, index, close, *, open_=100.0, high=None, low=None,
               volume=10.0):
    start = index * 5
    top = max(open_, close) if high is None else max(high, open_, close)
    bottom = min(open_, close) if low is None else min(low, open_, close)
    bars[start:start + 5] = [open_, top, bottom, close, volume]


def study_result_plateau(root, windows, **kwargs):
    from backend_nautilus.analysis.compression_study.source import CompressionMarketSource
    from backend_nautilus.analysis.swing_horizon.engine import Config, Window, run_study

    config = Config(
        tuple(Window(name, first, last) for name, first, last in windows),
        bootstrap_resamples=8,
        seed=7,
        rule_set='plateau',
        **kwargs,
    )
    return run_study(CompressionMarketSource(root), config)


def find_row(rows, **keys):
    matches = [row for row in rows
               if all(str(row[key]) == str(value) for key, value in keys.items())]
    assert len(matches) == 1, (keys, len(matches))
    return matches[0]


def run_cli(data, out, windows, *, extra=(), timeout=180):
    args = [sys.executable, '-B', str(SCRIPT), '--data-dir', str(data),
            '--out', str(out), '--min-free-ram-gb', '0',
            '--bootstrap-resamples', '16', *extra]
    for label, first, last in windows:
        args += ['--window', f'{label}:{first}:{last}']
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def read_csv(path):
    with path.open(encoding='utf-8', newline='') as fh:
        return list(csv.DictReader(fh))


def test_daily_prior_n_max_excludes_current_day(tmp_path):
    # Last 10 warm bars have high 101; older 45 have high 300. Current day
    # high 500 is NOT in the prior-N window, so close 102 > 101 triggers lb10 only.
    long_root = tmp_path / 'long'
    for offset in range(WARM_DAYS, 10, -1):
        save_constant_day(long_root, DAY - timedelta(days=offset),
                          250.0, 300.0, 200.0, 250.0)
    for offset in range(10, 0, -1):
        save_constant_day(long_root, DAY - timedelta(days=offset),
                          100.0, 101.0, 99.0, 100.0)
    save_constant_day(long_root, DAY, 100.0, 500.0, 1.0, 102.0)
    rows = study_result_plateau(long_root, [('y2020', DAY, DAY)]).rows
    row = find_row(rows, window='y2020', rule='donchian_1d_lb10', side='LONG',
                   horizon_minutes=240, group='base')
    assert (int(row['raw_events']), int(row['admitted'])) == (1, 1)
    assert int(row['split_censored']) == 1 and int(row['scored']) == 0
    for lookback in (15, 20, 30, 55):
        other = find_row(rows, window='y2020',
                         rule=f'donchian_1d_lb{lookback}', side='LONG',
                         horizon_minutes=240, group='base')
        assert int(other['raw_events']) == 0

    # Strict equality at the prior max does not trigger; mirrored SHORT below
    # the prior min low triggers only lb10 while the current day's low 1 is ignored.
    short_root = tmp_path / 'short'
    for offset in range(WARM_DAYS, 10, -1):
        save_constant_day(short_root, DAY - timedelta(days=offset),
                          1.5, 2.0, 1.0, 1.5)
    for offset in range(10, 0, -1):
        save_constant_day(short_root, DAY - timedelta(days=offset),
                          100.0, 101.0, 99.0, 100.0)
    save_constant_day(short_root, DAY, 100.0, 500.0, 1.0, 98.0)
    short_rows = study_result_plateau(short_root, [('y2020', DAY, DAY)]).rows
    short = find_row(short_rows, window='y2020', rule='donchian_1d_lb10',
                     side='SHORT', horizon_minutes=240, group='base')
    assert int(short['raw_events']) == 1
    for lookback in (15, 20, 30, 55):
        other = find_row(short_rows, window='y2020',
                         rule=f'donchian_1d_lb{lookback}', side='SHORT',
                         horizon_minutes=240, group='base')
        assert int(other['raw_events']) == 0

    equal_root = tmp_path / 'equal'
    save_warm_days(equal_root, DAY)
    save_constant_day(equal_root, DAY, 100.0, 500.0, 99.0, 101.0)
    equal_rows = study_result_plateau(equal_root, [('y2020', DAY, DAY)]).rows
    for lookback in PLATEAU_LOOKBACKS:
        for side in ('LONG', 'SHORT'):
            row = find_row(equal_rows, window='y2020',
                           rule=f'donchian_1d_lb{lookback}', side=side,
                           horizon_minutes=240, group='base')
            assert int(row['raw_events']) == 0


def test_intraday_trigger_strict_equality_and_prior_completed_daily_bars(tmp_path):
    root = tmp_path / 'intraday'
    save_warm_days(root, DAY)
    bars = flat_day()
    set_5m_bar(bars, 0, 100.5, high=500.0, low=99.0)  # current-day high ignored
    set_5m_bar(bars, 1, 101.0)  # equal to prior max high: no LONG
    set_5m_bar(bars, 2, 102.0)  # strictly above prior max high: LONG
    set_5m_bar(bars, 3, 99.0)   # equal to prior min low: no SHORT
    set_5m_bar(bars, 4, 98.0)   # strictly below prior min low: SHORT
    save_day(root, DAY, bars, flat_taker(6.0))
    result = study_result_plateau(root, [('y2020', DAY, DAY)])
    assert result.first_eligible['y2020'][5] == f'{DAY}T00:05:00Z'
    assert result.first_eligible['y2020'][1440] == (
        f'{DAY + timedelta(days=1)}T00:00:00Z')
    for lookback in PLATEAU_LOOKBACKS:
        for side, expected in (('LONG', 1), ('SHORT', 1)):
            row = find_row(result.rows, window='y2020',
                           rule=f'donchian_intraday_lb{lookback}', side=side,
                           horizon_minutes=240, group='base')
            assert int(row['raw_events']) == expected


def test_intraday_one_per_day_and_non_overlap_admission(tmp_path):
    # Case A: day D triggers at 00:05 and 04:05; H=240 non-overlap would allow
    # 04:05 exactly, but one-admitted-per-day rejects it. Next day admits again.
    root_a = tmp_path / 'day_cap'
    save_warm_days(root_a, DAY)
    day = flat_day()
    set_5m_bar(day, 0, 102.0)
    set_5m_bar(day, 48, 102.0)
    save_day(root_a, DAY, day, flat_taker())
    next_day = flat_day()
    set_5m_bar(next_day, 0, 103.0)
    set_5m_bar(next_day, 48, 103.0)
    save_day(root_a, DAY + timedelta(days=1), next_day, flat_taker())
    rows_a = study_result_plateau(
        root_a, [('y2020', DAY, DAY + timedelta(days=1))]).rows
    row_a = find_row(rows_a, window='y2020', rule='donchian_intraday_lb10',
                     side='LONG', horizon_minutes=240, group='base')
    assert int(row_a['raw_events']) == 4
    assert int(row_a['admitted']) == 2
    assert int(row_a['common_overlap_rejected']) == 2
    assert int(row_a['scored']) == 2

    # Case B: H=1440. Day D 12:05 admitted; day D+1 00:05 is a new day but
    # overlaps (< 12:05+1440) and is rejected; day D+1 12:05 is exactly
    # previous entry + H and is admitted (inclusive boundary).
    root_b = tmp_path / 'overlap'
    save_warm_days(root_b, DAY)
    first = flat_day()
    set_5m_bar(first, 144, 102.0)
    save_day(root_b, DAY, first, flat_taker())
    second = flat_day()
    set_5m_bar(second, 0, 103.0)
    set_5m_bar(second, 144, 103.0)
    save_day(root_b, DAY + timedelta(days=1), second, flat_taker())
    rows_b = study_result_plateau(
        root_b, [('y2020', DAY, DAY + timedelta(days=1))]).rows
    row_b = find_row(rows_b, window='y2020', rule='donchian_intraday_lb10',
                     side='LONG', horizon_minutes=1440, group='base')
    assert int(row_b['raw_events']) == 3
    assert int(row_b['admitted']) == 2
    assert int(row_b['common_overlap_rejected']) == 1
    assert int(row_b['scored']) == 1 and int(row_b['split_censored']) == 1


def test_intraday_baseline_uses_5m_decision_bars(tmp_path):
    root = tmp_path / 'baseline'
    save_warm_days(root, DAY)
    bars = flat_day()
    # First 5m decision bar closes at 00:05 -> entry open minute 5 is 100;
    # H=240 exits at minute 245 open 110 => +1000 bps for LONG.
    bars[245] = [110.0, 111.0, 109.0, 110.0, 10.0]
    save_day(root, DAY, bars, flat_taker())
    rows = study_result_plateau(root, [('y2020', DAY, DAY)]).rows
    intraday = find_row(rows, window='y2020', rule='donchian_intraday_lb10',
                        side='LONG', horizon_minutes=240, group='base')
    assert int(intraday['raw_events']) == 0
    assert int(intraday['baseline_admitted']) == 1
    assert int(intraday['baseline_scored']) == 1
    assert float(intraday['baseline_gross_mean_bps']) == pytest.approx(1000.0)
    intraday_short = find_row(rows, window='y2020',
                              rule='donchian_intraday_lb10', side='SHORT',
                              horizon_minutes=240, group='base')
    assert float(intraday_short['baseline_gross_mean_bps']) == pytest.approx(-1000.0)
    daily = find_row(rows, window='y2020', rule='donchian_1d_lb10',
                     side='LONG', horizon_minutes=240, group='base')
    assert int(daily['baseline_admitted']) == 1
    assert int(daily['baseline_scored']) == 0
    assert daily['baseline_gross_mean_bps'] is None


def _cell(rule, side, horizon, timing, years_timing, *, group='base'):
    return {
        'rule': rule,
        'side': side,
        'horizon_minutes': horizon,
        'group': group,
        'pooled_timing_value_bps': timing,
        'years_positive_timing': years_timing,
        'years_positive_gross': years_timing,
        'years_total': 7,
        'pooled_trades': 10,
        'pooled_gross_mean_bps': timing + 5.0,
        'margin_after_cost_bps': timing + 5.0 - 13.0,
    }


def test_plateau_criterion_arithmetic_boundaries():
    from backend_nautilus.analysis.swing_horizon.plateau import (
        evaluate_plateau_criteria,
    )

    cells = []
    for index in range(25):
        lookback = PLATEAU_LOOKBACKS[index // 5]
        horizon = PLATEAU_HOLDS[index % 5]
        rule = f'donchian_1d_lb{lookback}'
        # daily LONG: exactly 15 qualifying cells -> pass boundary.
        if index < 15:
            cells.append(_cell(rule, 'LONG', horizon, 10.0, 5))
        else:
            cells.append(_cell(rule, 'LONG', horizon, 5.0, 4))
        # daily SHORT: 14 qualifying, remaining positive pooled but <5 years.
        if index < 14:
            cells.append(_cell(rule, 'SHORT', horizon, 10.0, 5))
        else:
            cells.append(_cell(rule, 'SHORT', horizon, 10.0, 4))
        intraday = f'donchian_intraday_lb{lookback}'
        # intraday LONG: positive pooled in all years? no, pooled>0 but years=4.
        cells.append(_cell(intraday, 'LONG', horizon, 5.0, 4))
        # intraday SHORT: years positive but pooled timing not > 0.
        cells.append(_cell(intraday, 'SHORT', horizon, 0.0, 7))
    criteria = evaluate_plateau_criteria(cells, years_total=7)
    by_key = {(item['grid'], item['side']): item for item in criteria}
    assert set(by_key) == {
        ('daily', 'LONG'), ('daily', 'SHORT'),
        ('intraday', 'LONG'), ('intraday', 'SHORT'),
    }
    daily_long = by_key[('daily', 'LONG')]
    assert daily_long['cells_total'] == 25
    assert daily_long['qualifying_cells'] == 15
    assert daily_long['criterion_met'] is True
    daily_short = by_key[('daily', 'SHORT')]
    assert daily_short['qualifying_cells'] == 14
    assert daily_short['positive_pooled_cells'] == 25
    assert daily_short['positive_year_cells'] == 14
    assert daily_short['criterion_met'] is False
    intraday_long = by_key[('intraday', 'LONG')]
    assert intraday_long['positive_pooled_cells'] == 25
    assert intraday_long['positive_year_cells'] == 0
    assert intraday_long['qualifying_cells'] == 0
    assert intraday_long['criterion_met'] is False
    intraday_short = by_key[('intraday', 'SHORT')]
    assert intraday_short['positive_pooled_cells'] == 0
    assert intraday_short['positive_year_cells'] == 25
    assert intraday_short['qualifying_cells'] == 0
    assert intraday_short['criterion_met'] is False


def _year_row(window, *, scored, gross, baseline_scored, baseline_gross):
    return {
        'window': window,
        'rule': 'donchian_1d_lb10',
        'tf_minutes': 1440,
        'side': 'LONG',
        'horizon_minutes': 240,
        'group': 'base',
        'scored': scored,
        'gross_mean_bps': gross,
        'baseline_scored': baseline_scored,
        'baseline_gross_mean_bps': baseline_gross,
        'timing_value_bps': (gross - baseline_gross
                             if gross is not None and baseline_gross is not None
                             else None),
        'diagnostic_cost_bps': 13.0,
    }


def test_pooled_aggregation_is_trade_count_weighted():
    from backend_nautilus.analysis.swing_horizon.plateau import pool_plateau_rows

    pooled = pool_plateau_rows([
        _year_row('y2020', scored=3, gross=100.0,
                  baseline_scored=2, baseline_gross=50.0),
        _year_row('y2021', scored=1, gross=200.0,
                  baseline_scored=4, baseline_gross=80.0),
    ], cost_bps=13.0)
    assert len(pooled) == 1
    row = pooled[0]
    assert row['window'] == 'pooled'
    assert int(row['scored']) == 4
    assert float(row['gross_mean_bps']) == pytest.approx(125.0)
    assert int(row['baseline_scored']) == 6
    assert float(row['baseline_gross_mean_bps']) == pytest.approx(70.0)
    assert float(row['timing_value_bps']) == pytest.approx(
        (3 * (100.0 - 50.0) + 1 * (200.0 - 80.0)) / 4)
    assert float(row['pooled_gross_minus_pooled_baseline_bps']) == pytest.approx(55.0)
    assert float(row['margin_after_cost_bps']) == pytest.approx(112.0)
    assert row['years_positive_gross'] == 2
    assert row['years_positive_timing'] == 2
    assert row['years_total'] == 2


def test_pooled_aggregation_equals_trade_weighted_yearly_rows_via_cli(tmp_path):
    root = tmp_path / 'input'
    save_warm_days(root, DAY)
    save_constant_day(root, DAY, 100.0, 102.0, 99.0, 102.0)
    exit_one = flat_day()
    exit_one[240] = [110.0, 111.0, 109.0, 110.0, 10.0]
    save_day(root, DAY + timedelta(days=1), exit_one, flat_taker())
    save_day(root, DAY + timedelta(days=2), flat_day(), flat_taker())
    save_constant_day(root, DAY + timedelta(days=3), 100.0, 120.0, 99.0, 120.0)
    exit_two = flat_day()
    exit_two[240] = [120.0, 121.0, 119.0, 120.0, 10.0]
    save_day(root, DAY + timedelta(days=4), exit_two, flat_taker())
    save_day(root, DAY + timedelta(days=5), flat_day(), flat_taker())
    out = tmp_path / 'out'
    result = run_cli(root, out, [
        ('y2020', DAY, DAY + timedelta(days=2)),
        ('y2021', DAY + timedelta(days=3), DAY + timedelta(days=5)),
    ], extra=('--rule-set', 'plateau'))
    assert (result.returncode, result.stderr) == (0, ''), result.stderr
    yearly = read_csv(out / 'results.csv')
    pooled_rows = read_csv(out / 'pooled.csv')
    rule_years = [row for row in yearly
                  if row['rule'] == 'donchian_1d_lb10'
                  and row['side'] == 'LONG' and row['horizon_minutes'] == '240'
                  and row['group'] == 'base']
    assert len(rule_years) == 2
    assert [float(row['gross_mean_bps']) for row in rule_years] == pytest.approx(
        [1000.0, 2000.0])
    assert [float(row['baseline_gross_mean_bps']) for row in rule_years] == \
        pytest.approx([500.0, 1000.0])
    pooled = find_row(pooled_rows, rule='donchian_1d_lb10', side='LONG',
                      horizon_minutes=240, group='base')
    assert int(pooled['scored']) == 2
    assert float(pooled['gross_mean_bps']) == pytest.approx(1500.0)
    assert int(pooled['baseline_scored']) == 4
    assert float(pooled['baseline_gross_mean_bps']) == pytest.approx(750.0)
    assert float(pooled['timing_value_bps']) == pytest.approx(750.0)
    assert float(pooled['margin_after_cost_bps']) == pytest.approx(1487.0)
    assert int(pooled['years_positive_gross']) == 2
    assert int(pooled['years_positive_timing']) == 2
    # Every pooled numeric cell equals the trade-count-weighted yearly rows.
    for pooled_row in pooled_rows:
        matching = [row for row in yearly
                    if all(row[key] == pooled_row[key]
                           for key in ('rule', 'tf_minutes', 'side',
                                       'horizon_minutes', 'group'))]
        scored = sum(int(row['scored']) for row in matching)
        assert int(pooled_row['scored']) == scored
        gross_pairs = [(int(row['scored']), row['gross_mean_bps'])
                       for row in matching if int(row['scored']) > 0]
        if gross_pairs:
            weighted = sum(count * float(value)
                           for count, value in gross_pairs) / scored
            assert float(pooled_row['gross_mean_bps']) == pytest.approx(weighted)
        base_pairs = [(int(row['baseline_scored']), row['baseline_gross_mean_bps'])
                      for row in matching if int(row['baseline_scored']) > 0]
        if base_pairs:
            base_scored = sum(count for count, _ in base_pairs)
            base_weighted = sum(count * float(value)
                                for count, value in base_pairs) / base_scored
            assert float(pooled_row['baseline_gross_mean_bps']) == pytest.approx(
                base_weighted)


def test_cli_plateau_mode_artifacts_and_help(tmp_path):
    root = tmp_path / 'input'
    save_warm_days(root, DAY)
    save_day(root, DAY, flat_day(), flat_taker())
    out = tmp_path / 'out'
    result = run_cli(root, out, [('y2020', DAY, DAY)],
                     extra=('--rule-set', 'plateau'))
    assert (result.returncode, result.stderr) == (0, ''), result.stderr
    assert result.stdout.splitlines()[0] == 'rows: 400'
    assert {path.name for path in out.iterdir()} == {
        'results.csv', 'SUMMARY.md', 'pooled.csv', 'plateau_cells.csv'}
    results = read_csv(out / 'results.csv')
    assert len(results) == 10 * 2 * 5 * 4
    pooled = read_csv(out / 'pooled.csv')
    assert len(pooled) == 10 * 2 * 5 * 4
    cells = read_csv(out / 'plateau_cells.csv')
    assert len(cells) == 4 * 5 * 5
    for cell in cells:
        assert 'pooled_trades' in cell
        assert 'pooled_gross_mean_bps' in cell
        assert 'pooled_timing_value_bps' in cell
        assert 'years_positive_gross' in cell
        assert 'years_positive_timing' in cell
        assert 'margin_after_cost_bps' in cell
    assert {(cell['grid'], cell['side']) for cell in cells} == {
        ('daily', 'LONG'), ('daily', 'SHORT'),
        ('intraday', 'LONG'), ('intraday', 'SHORT')}
    summary = (out / 'SUMMARY.md').read_text(encoding='utf-8')
    assert 'Plateau' in summary
    for group in ('daily', 'intraday'):
        for side in ('LONG', 'SHORT'):
            assert f'{side} {group} plateau' in summary
            assert 'not evaluated (non-preregistered windows)' in summary
    assert all(cell['grid_criterion_met'] == 'not_evaluated' for cell in cells)
    help_result = subprocess.run(
        [sys.executable, '-B', str(SCRIPT), '--help'],
        capture_output=True, text=True, timeout=60)
    assert help_result.returncode == 0 and help_result.stderr == ''
    assert '--rule-set' in help_result.stdout
    assert '--funding-file' in help_result.stdout
    assert 'plateau' in help_result.stdout


def test_default_cli_behavior_is_byte_identical(tmp_path):
    data = tmp_path / 'input'
    windows = [
        ('design', DAY, DAY),
        ('eval', DAY + timedelta(days=2), DAY + timedelta(days=2)),
        ('later', DAY + timedelta(days=4), DAY + timedelta(days=4)),
    ]
    for delta in range(-5, 5):
        day = DAY + timedelta(days=delta)
        if delta in (0, 2, 4):
            bars = flat_day()
            bars[239] = [100.0, 111.0, 99.0, 110.0, 10.0]
            bars[480] = [110.0, 111.0, 109.0, 110.0, 10.0]
            save_day(data, day, bars, flat_taker(6.0))
        else:
            save_day(data, day, flat_day(), flat_taker())
    out = tmp_path / 'out'
    result = run_cli(data, out, windows)
    assert (result.returncode, result.stderr) == (0, ''), result.stderr
    results_bytes = (out / 'results.csv').read_bytes()
    summary_bytes = (out / 'SUMMARY.md').read_bytes()
    assert hashlib.sha256(results_bytes).hexdigest() == BASELINE_RESULTS_SHA
    assert hashlib.sha256(summary_bytes).hexdigest() == BASELINE_SUMMARY_SHA
    assert b'plateau' not in summary_bytes
    out_explicit = tmp_path / 'out_explicit'
    explicit = run_cli(data, out_explicit, windows,
                       extra=('--rule-set', 'default'))
    assert (explicit.returncode, explicit.stderr) == (0, ''), explicit.stderr
    assert (out_explicit / 'results.csv').read_bytes() == results_bytes
    assert (out_explicit / 'SUMMARY.md').read_bytes() == summary_bytes


def test_s13_pooled_timing_weights_yearly_timing_by_rule_trades():
    from backend_nautilus.analysis.swing_horizon.plateau import pool_plateau_rows

    rows = []
    for i in range(7):
        n, gross, m, drift = (3, 20, 4, 10) if i < 5 else (1, 10, 40, 30)
        rows.append(_year_row(
            f'y{2020 + i}', scored=n, gross=gross,
            baseline_scored=m, baseline_gross=drift,
        ))
    row = pool_plateau_rows(rows)[0]
    assert row['years_positive_timing'] == 5
    assert row['timing_value_bps'] == pytest.approx((15 * 10 - 2 * 20) / 17)


def test_s13_custom_windows_cannot_claim_preregistered_pass(tmp_path):
    data = tmp_path / 'input'
    windows = []
    for j in range(5):
        start = date(2024, 1, 1) + timedelta(days=j * 62)
        target = start + timedelta(days=55)
        windows.append((f'w{j}', target, target + timedelta(days=4)))
        for i in range(60):
            bars = flat_day()
            if i == 55:
                bars[-1] = [100, 103, 99, 102, 10]
            if i == 56:
                bars[[240, 480, 720, 960]] = [110, 111, 99, 100, 10]
            if i == 57:
                bars[0] = [110, 111, 99, 100, 10]
            save_day(data, start + timedelta(days=i), bars, flat_taker())

    out = tmp_path / 'out'
    result = run_cli(data, out, windows, extra=('--rule-set', 'plateau'))
    assert (result.returncode, result.stderr) == (0, '')
    summary = (out / 'SUMMARY.md').read_text(encoding='utf-8')
    assert 'LONG daily plateau criterion: PASS' not in summary
    assert all(
        row['grid_criterion_met'] != 'True'
        for row in read_csv(out / 'plateau_cells.csv')
    )

