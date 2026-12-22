"""Behavioral tests for the standalone BTC compression research study."""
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
SCRIPT = ROOT / 'scripts' / 'research' / 'compression_study.py'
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


def long_trigger_day(exit15_open=110.0, taker_trigger=6.0):
    bars = base_day()
    bars[79] = [100., 105., 99., 105., 10.]
    bars[95] = [exit15_open, exit15_open + 1, exit15_open - 1, exit15_open, 10.]
    taker = flat_taker()
    taker[75:80] = taker_trigger
    return bars, taker


def short_trigger_day(exit15_open=90.0, taker_trigger=4.0):
    bars = base_day()
    bars[79] = [100., 101., 95., 95., 10.]
    bars[95] = [exit15_open, exit15_open + 1, exit15_open - 1, exit15_open, 10.]
    taker = flat_taker()
    taker[75:80] = taker_trigger
    return bars, taker


def wide_box_day(exit15_open=120.0, taker_trigger=4.0):
    bars = base_day()
    bars[0:55] = [100., 100.5, 99.5, 100., 10.]
    bars[55:75] = [100., 102., 98., 100., 10.]
    bars[75:79] = [100., 101., 99., 100., 10.]
    bars[79] = [100., 103., 99., 103., 10.]
    bars[95] = [exit15_open, exit15_open + 1, exit15_open - 1, exit15_open, 10.]
    taker = flat_taker()
    taker[75:80] = taker_trigger
    return bars, taker


def overlapping_breakout_day():
    bars = base_day()
    bars[55:75] = [100., 102., 98., 100., 10.]
    bars[75:79] = [100., 101., 99., 100., 10.]
    bars[79] = [100., 103., 99., 103., 10.]
    bars[80:100] = [100., 100.5, 99.5, 100., 10.]
    bars[100:104] = [100., 100.5, 99.5, 100., 10.]
    bars[104] = [100., 102., 99., 102., 10.]
    bars[120] = [120., 121., 119., 120., 10.]
    taker = flat_taker()
    taker[75:80] = 6.0
    taker[100:105] = 6.0
    return bars, taker


def run_cli(data, out, *, design_from=DAY, design_to=DAY,
            eval_from=DAY + timedelta(days=1), eval_to=DAY + timedelta(days=1),
            extra=(), timeout=120):
    return subprocess.run(
        [sys.executable, '-B', str(SCRIPT),
         '--data-dir', str(data), '--out', str(out),
         '--design-from', str(design_from), '--design-to', str(design_to),
         '--eval-from', str(eval_from), '--eval-to', str(eval_to),
         '--min-free-ram-gb', '0', *extra],
        capture_output=True, text=True, timeout=timeout)


def read_csv(path):
    with path.open(encoding='utf-8', newline='') as fh:
        return list(csv.DictReader(fh))


def find_row(rows, **keys):
    matches = [row for row in rows
               if all(str(row[key]) == str(value) for key, value in keys.items())]
    assert len(matches) == 1, matches
    return matches[0]


def test_cli_help_invalid_args_and_resource_abort_leave_no_output(tmp_path):
    help_result = subprocess.run(
        [sys.executable, '-B', str(SCRIPT), '--help'],
        capture_output=True, text=True, timeout=60)
    assert help_result.returncode == 0
    assert help_result.stderr == ''
    assert 'compression_study.py' in help_result.stdout
    assert 'Exit codes: 0 reports written, 2 invalid inputs or IO error, 3 memory abort.' in help_result.stdout
    assert '--design-from' in help_result.stdout and '--eval-from' in help_result.stdout

    data = tmp_path / 'input'
    out = tmp_path / 'out'
    bad_order = run_cli(data, out, design_from=DAY + timedelta(days=1),
                        design_to=DAY, eval_from=DAY + timedelta(days=2),
                        eval_to=DAY + timedelta(days=2))
    assert (bad_order.returncode, bad_order.stdout) == (2, '')
    assert bad_order.stderr.startswith('compression_study: error: ')
    assert not out.exists()

    bad_format = run_cli(data, out, design_from='2026-1-2')
    assert (bad_format.returncode, bad_format.stdout) == (2, '')
    assert bad_format.stderr.startswith('compression_study: error: ')
    assert not out.exists()

    abort = subprocess.run(
        [sys.executable, '-B', str(SCRIPT),
         '--data-dir', str(data), '--out', str(out),
         '--design-from', str(DAY), '--design-to', str(DAY),
         '--eval-from', str(DAY + timedelta(days=1)),
         '--eval-to', str(DAY + timedelta(days=1)),
         '--min-free-ram-gb', '1000000'],
        capture_output=True, text=True, timeout=60)
    assert (abort.returncode, abort.stdout) == (3, '')
    assert abort.stderr.startswith('compression_study: available system RAM ')
    assert abort.stderr.endswith('scan aborted\n')
    assert not out.exists()


def test_staging_resource_abort_publishes_nothing(tmp_path, monkeypatch, capsys):
    from backend_nautilus.analysis.edge_scan import safety
    from backend_nautilus.analysis.compression_study.cli import cli_main

    data = tmp_path / 'input'
    bars, taker = long_trigger_day()
    save_day(data, DAY - timedelta(days=1), base_day(), flat_taker())
    save_day(data, DAY, bars, taker)
    save_day(data, DAY + timedelta(days=1), base_day(), flat_taker())

    def staged():
        return any(tmp_path.glob('.compression-study-*/report/results.csv'))

    monkeypatch.setattr(safety, 'available_ram_bytes', lambda: 0 if staged() else 2**31)
    out = tmp_path / 'out'
    code = cli_main([
        '--data-dir', str(data), '--out', str(out),
        '--design-from', str(DAY), '--design-to', str(DAY),
        '--eval-from', str(DAY + timedelta(days=1)),
        '--eval-to', str(DAY + timedelta(days=1)),
        '--min-free-ram-gb', '1',
    ])
    assert code == 3
    captured = capsys.readouterr()
    assert captured.out == ''
    assert captured.err.startswith('compression_study: available system RAM ')
    assert captured.err.endswith('scan aborted\n')
    assert list(tmp_path.iterdir()) == [data]


def test_fit_uses_exact_tf_counts_simple_atr14_and_warmup_reset(tmp_path):
    from backend_nautilus.analysis.compression_study.engine import fit_design
    from backend_nautilus.analysis.compression_study.source import CompressionMarketSource

    warm = DAY - timedelta(days=1)
    save_day(tmp_path, warm, base_day(), flat_taker())
    save_day(tmp_path, DAY, base_day(), flat_taker())
    thresholds, fit_n = fit_design(CompressionMarketSource(tmp_path), DAY, DAY)
    assert fit_n == {5: 288, 15: 96, 60: 24}
    for tf in (5, 15, 60):
        assert thresholds[tf] == pytest.approx(1.0)

    gap_root = tmp_path / 'gap'
    save_day(gap_root, DAY, base_day(), flat_taker())
    thresholds_gap, fit_n_gap = fit_design(CompressionMarketSource(gap_root), DAY, DAY)
    assert fit_n_gap == {5: 274, 15: 82, 60: 10}
    for tf in (5, 15, 60):
        assert thresholds_gap[tf] == pytest.approx(1.0)


def test_box_state_strict_breaks_midnight_continuity_and_gap_reset():
    from backend_nautilus.analysis.compression_study.engine import TFBoxState, trigger_side

    state = TFBoxState(5)
    start = 1440 - 14 * 5
    for i in range(14):
        box = state.feed(start + i * 5, True, 101., 99., 100.)
        assert box is None
    # Contiguous bar at UTC midnight must not reset ATR/box history.
    box = state.feed(1440, True, 102., 100., 105.)
    assert box is not None
    box_high, box_low, atr, ratio = box
    assert (box_high, box_low, atr, ratio) == pytest.approx((101., 99., 2., 1.))
    assert trigger_side(101.0, box_high, box_low) == 0
    assert trigger_side(101.0001, box_high, box_low) == 1
    assert trigger_side(99.0, box_high, box_low) == 0
    assert trigger_side(98.9999, box_high, box_low) == -1

    # An incomplete bar resets state; after a gap 14 completed bars are needed.
    assert state.feed(1445, False, math.nan, math.nan, math.nan) is None
    boxes = [state.feed(1450 + i * 5, True, 101., 99., 100.) for i in range(14)]
    assert all(item is None for item in boxes)
    box = state.feed(1520, True, 101., 99., 100.)
    assert box is not None
    assert box[2] == pytest.approx(2.0) and box[3] == pytest.approx(1.0)


def test_flow_status_boundary_mirror_and_unknown():
    from backend_nautilus.analysis.compression_study.engine import flow_status

    volume = np.array([10., 10.])
    status, imbalance = flow_status(1, volume, np.array([6., 6.]))
    assert (status, imbalance) == ('pass', pytest.approx(0.2))
    assert flow_status(-1, volume, np.array([6., 6.]))[0] == 'reject'
    status, imbalance = flow_status(-1, volume, np.array([4., 4.]))
    assert (status, imbalance) == ('pass', pytest.approx(-0.2))
    assert flow_status(1, volume, np.array([4., 4.]))[0] == 'reject'
    assert flow_status(1, volume, np.array([5., np.nan]))[0] == 'unknown'
    assert flow_status(1, np.array([0., 0.]), np.array([0., 0.]))[0] == 'unknown'
    assert flow_status(1, volume, np.array([11., 0.]))[0] == 'unknown'


def test_flow_status_decimal_inclusive_boundary_both_sides_and_just_outside():
    from backend_nautilus.analysis.compression_study.engine import flow_status

    volume = np.array([0.10] * 5)
    # Binary float gives .19999999999999996 here; exact market decimal is .20.
    assert flow_status(1, volume, np.array([0.06] * 5))[0] == 'pass'
    assert flow_status(-1, volume, np.array([0.04] * 5))[0] == 'pass'
    assert flow_status(-1, volume, np.array([0.06] * 5))[0] == 'reject'
    assert flow_status(1, volume, np.array([0.04] * 5))[0] == 'reject'
    # Just outside the inclusive boundary must reject: no blanket tolerance.
    assert flow_status(1, volume, np.array([0.0599, 0.06, 0.06, 0.06, 0.06]))[0] == 'reject'
    assert flow_status(-1, volume, np.array([0.0401, 0.04, 0.04, 0.04, 0.04]))[0] == 'reject'
    assert flow_status(1, volume, np.array([0.05999999999999999] * 5))[0] == 'reject'
    assert flow_status(-1, volume, np.array([0.04000000000000001] * 5))[0] == 'reject'
    # Just above passes on both mirrored sides.
    assert flow_status(1, volume, np.array([0.0601, 0.06, 0.06, 0.06, 0.06]))[0] == 'pass'
    assert flow_status(-1, volume, np.array([0.0399, 0.04, 0.04, 0.04, 0.04]))[0] == 'pass'


def test_outcome_exact_next_open_horizon_gap_and_split_fail_closed():
    from backend_nautilus.analysis.compression_study.engine import resolve_outcome

    day_ord = DAY.toordinal()
    window_end = (day_ord + 1) * 1440
    bars = base_day()
    bars[:, 0] = 100.0
    bars[95, 0] = 110.0
    entry = day_ord * 1440 + 80
    status, gross = resolve_outcome(1, entry, 15, bars, None, day_ord, window_end)
    assert (status, gross) == ('scored', pytest.approx(1000.))
    bars[95, 0] = 90.0
    assert resolve_outcome(-1, entry, 15, bars, None, day_ord, window_end) == (
        'scored', pytest.approx(1000.))
    assert resolve_outcome(1, entry, 30, bars, None, day_ord, window_end) == (
        'scored', pytest.approx(0.))

    missing_entry = bars.copy()
    missing_entry[80, 0] = math.nan
    assert resolve_outcome(1, entry, 15, missing_entry, None, day_ord, window_end)[0] == 'entry_unavailable'
    missing_path = bars.copy()
    missing_path[90, 0] = math.nan
    assert resolve_outcome(1, entry, 15, missing_path, None, day_ord, window_end)[0] == 'path_unavailable'
    # No forward search from a missing exact exit open.
    no_search = bars.copy()
    no_search[95, 0] = math.nan
    no_search[96, 0] = 120.0
    assert resolve_outcome(1, entry, 15, no_search, None, day_ord, window_end)[0] == 'path_unavailable'
    # Crossing the window/split boundary fails closed.
    late_entry = day_ord * 1440 + 1435
    assert resolve_outcome(1, late_entry, 15, bars, None, day_ord, window_end)[0] == 'split_censored'
    # Crossing UTC midnight with contiguous next-day data is allowed inside one window.
    next_bars = base_day()
    next_bars[:, 0] = 100.0
    next_bars[10, 0] = 110.0
    wide_end = (day_ord + 2) * 1440
    status, gross = resolve_outcome(1, late_entry, 15, bars, next_bars, day_ord, wide_end)
    assert (status, gross) == ('scored', pytest.approx(1000.))


def test_admission_is_common_non_overlapping_and_horizon_specific():
    from backend_nautilus.analysis.compression_study.engine import admit_event

    admission = {}
    key = (5, 1, 15)
    assert admit_event(admission, key, 100, 15) is True
    assert admit_event(admission, key, 110, 15) is False
    assert admit_event(admission, key, 115, 15) is True
    assert admit_event(admission, (5, -1, 15), 110, 15) is True
    assert admit_event(admission, (5, 1, 30), 110, 30) is True


def test_cli_compression_flow_comparison_gross_vs_common_cohort_and_determinism(tmp_path):
    data = tmp_path / 'input'
    warm = DAY - timedelta(days=1)
    save_day(data, warm, base_day(), flat_taker())
    save_day(data, DAY, *long_trigger_day(exit15_open=110., taker_trigger=6.))
    save_day(data, DAY + timedelta(days=1), *wide_box_day(exit15_open=120., taker_trigger=4.))
    save_day(data, DAY + timedelta(days=2), base_day(), flat_taker())

    outputs = []
    for name in ('a', 'b'):
        out = tmp_path / name
        result = run_cli(data, out, design_from=DAY, design_to=DAY + timedelta(days=1),
                         eval_from=DAY + timedelta(days=2), eval_to=DAY + timedelta(days=2))
        assert (result.returncode, result.stderr) == (0, '')
        outputs.append(out)
    for fname in ('results.csv', 'SUMMARY.md', 'thresholds.csv'):
        assert (outputs[0] / fname).read_bytes() == (outputs[1] / fname).read_bytes()

    thresholds = {row['tf_minutes']: row for row in read_csv(outputs[0] / 'thresholds.csv')}
    assert float(thresholds['5']['q20_ratio']) == pytest.approx(1.0)
    assert thresholds['5']['fit_n'] == '576'

    rows = read_csv(outputs[0] / 'results.csv')
    base = find_row(rows, window='design', tf_minutes='5', side='LONG',
                    horizon_minutes='15', group='base')
    assert int(base['common_raw_breaks']) == 2
    assert int(base['admitted']) == 2 and int(base['scored']) == 2
    assert int(base['active_days']) == 2
    assert float(base['gross_mean_bps']) == pytest.approx(1500.)
    assert (float(base['gross_day_ci_low_bps']) <= 1500.0 <=
            float(base['gross_day_ci_high_bps']))
    assert float(base['diagnostic_cost_bps']) == pytest.approx(13.)
    assert float(base['margin_after_cost_bps']) == pytest.approx(1487.)
    assert int(base['flow_pass']) == 1 and int(base['flow_reject']) == 1
    assert int(base['flow_unknown']) == 0
    assert base['count_floor'] == '60' and base['days_floor'] == '120'
    assert base['floors_met'] == 'False'

    compressed = find_row(rows, window='design', tf_minutes='5', side='LONG',
                          horizon_minutes='15', group='compressed')
    assert int(compressed['admitted']) == 1
    assert float(compressed['gross_mean_bps']) == pytest.approx(1000.)
    assert float(compressed['base_gross_mean_bps']) == pytest.approx(1500.)
    assert float(compressed['delta_vs_base_bps']) == pytest.approx(-500.)
    assert float(compressed['compressed_retention']) == pytest.approx(0.5)
    assert int(compressed['flow_pass']) == 1 and int(compressed['flow_reject']) == 0
    assert int(compressed['flow_unknown']) == 0
    # Nested rows with smaller/zero n still show the explicitly common totals.
    assert int(compressed['common_raw_breaks']) == int(base['common_raw_breaks']) == 2
    assert (int(compressed['common_overlap_rejected']) ==
            int(base['common_overlap_rejected']))

    base_pass = find_row(rows, window='design', tf_minutes='5', side='LONG',
                         horizon_minutes='15', group='base_flow_pass')
    assert int(base_pass['admitted']) == 1
    assert int(base_pass['common_raw_breaks']) == 2
    assert float(base_pass['gross_mean_bps']) == pytest.approx(1000.)
    base_reject = find_row(rows, window='design', tf_minutes='5', side='LONG',
                           horizon_minutes='15', group='base_flow_reject')
    assert int(base_reject['admitted']) == 1
    assert float(base_reject['gross_mean_bps']) == pytest.approx(2000.)
    eval_base = find_row(rows, window='eval', tf_minutes='5', side='LONG',
                         horizon_minutes='15', group='base')
    assert eval_base['count_floor'] == '30' and eval_base['days_floor'] == '90'
    assert int(eval_base['admitted']) == 0 and eval_base['gross_mean_bps'] == ''


def test_cli_mirror_sides_exact_15_30_60_outcomes(tmp_path):
    data = tmp_path / 'input'
    save_day(data, DAY - timedelta(days=1), base_day(), flat_taker())
    save_day(data, DAY, *long_trigger_day(exit15_open=110., taker_trigger=6.))
    save_day(data, DAY + timedelta(days=1), *short_trigger_day(exit15_open=90., taker_trigger=4.))
    save_day(data, DAY + timedelta(days=2), base_day(), flat_taker())
    out = tmp_path / 'out'
    result = run_cli(data, out, design_from=DAY, design_to=DAY + timedelta(days=1),
                     eval_from=DAY + timedelta(days=2), eval_to=DAY + timedelta(days=2))
    assert (result.returncode, result.stderr) == (0, '')
    rows = read_csv(out / 'results.csv')
    for side, gross15 in (('LONG', 1000.), ('SHORT', 1000.)):
        row15 = find_row(rows, window='design', tf_minutes='5', side=side,
                         horizon_minutes='15', group='base')
        row30 = find_row(rows, window='design', tf_minutes='5', side=side,
                         horizon_minutes='30', group='base')
        row60 = find_row(rows, window='design', tf_minutes='5', side=side,
                         horizon_minutes='60', group='base')
        assert int(row15['admitted']) == int(row30['admitted']) == int(row60['admitted']) == 1
        assert float(row15['gross_mean_bps']) == pytest.approx(gross15)
        assert float(row30['gross_mean_bps']) == pytest.approx(0.)
        assert float(row60['gross_mean_bps']) == pytest.approx(0.)
        assert int(row15['flow_pass']) == 1
        assert int(row30['active_days']) == 1


def test_cli_no_rolling_fork_for_overlapping_compressed_breakout(tmp_path):
    data = tmp_path / 'input'
    save_day(data, DAY - timedelta(days=1), base_day(), flat_taker())
    save_day(data, DAY, base_day(), flat_taker())
    save_day(data, DAY + timedelta(days=1), *overlapping_breakout_day())
    save_day(data, DAY + timedelta(days=2), base_day(), flat_taker())
    out = tmp_path / 'out'
    result = run_cli(data, out, design_from=DAY, design_to=DAY + timedelta(days=1),
                     eval_from=DAY + timedelta(days=2), eval_to=DAY + timedelta(days=2))
    assert (result.returncode, result.stderr) == (0, '')
    rows = read_csv(out / 'results.csv')
    h60_base = find_row(rows, window='design', tf_minutes='5', side='LONG',
                        horizon_minutes='60', group='base')
    h60_compressed = find_row(rows, window='design', tf_minutes='5', side='LONG',
                              horizon_minutes='60', group='compressed')
    assert int(h60_base['admitted']) == 1
    assert int(h60_base['common_overlap_rejected']) >= 1
    assert int(h60_compressed['admitted']) == 0
    assert (int(h60_compressed['common_raw_breaks']) ==
            int(h60_base['common_raw_breaks']))
    assert (int(h60_compressed['common_overlap_rejected']) ==
            int(h60_base['common_overlap_rejected']))
    h15_base = find_row(rows, window='design', tf_minutes='5', side='LONG',
                        horizon_minutes='15', group='base')
    h15_compressed = find_row(rows, window='design', tf_minutes='5', side='LONG',
                              horizon_minutes='15', group='compressed')
    assert int(h15_base['admitted']) == 2
    assert int(h15_compressed['admitted']) == 1


def test_compression_adapter_primary_string_optional_stays_unknown_over_alternate_flow(tmp_path):
    from backend_nautilus.analysis.compression_study.source import CompressionMarketSource

    primary = tmp_path / 'primary'
    extra_root = tmp_path / 'extra_root'
    bars, _taker = long_trigger_day(exit15_open=110., taker_trigger=6.)
    save_day(primary, DAY - timedelta(days=1), base_day(), taker_string='unavailable')
    save_day(primary, DAY, bars, taker_string='unavailable')
    save_day(primary, DAY + timedelta(days=1), base_day(), flat_taker())
    extra_klines = extra_root / 'btcusdt' / 'klines_1m'
    save_day(extra_root, DAY - timedelta(days=1), base_day(), flat_taker())
    save_day(extra_root, DAY, *long_trigger_day(exit15_open=110., taker_trigger=6.))

    market = CompressionMarketSource(primary, extra_klines).day(DAY)
    assert np.isfinite(market.bars).all()
    assert float(market.bars[79, 3]) == pytest.approx(105.)
    assert np.isnan(market.taker_buy).all()
    assert market.extra_minutes == 0

    out = tmp_path / 'out'
    result = run_cli(primary, out, extra=('--extra-klines-dir', str(extra_klines)))
    assert (result.returncode, result.stderr) == (0, '')
    row = find_row(read_csv(out / 'results.csv'), window='design', tf_minutes='5',
                   side='LONG', horizon_minutes='15', group='base')
    assert int(row['admitted']) == 1 and int(row['scored']) == 1
    assert float(row['gross_mean_bps']) == pytest.approx(1000.)
    assert int(row['flow_unknown']) == 1
    assert int(row['flow_pass']) == 0 and int(row['flow_reject']) == 0


def test_compression_adapter_secondary_only_price_with_string_optional_unknown(tmp_path):
    from backend_nautilus.analysis.compression_study.source import CompressionMarketSource

    primary = tmp_path / 'primary'
    extra_root = tmp_path / 'extra_root'
    bars, _taker = long_trigger_day(exit15_open=110., taker_trigger=6.)
    save_day(primary, DAY + timedelta(days=1), base_day(), flat_taker())
    save_day(extra_root, DAY - timedelta(days=1), base_day(), taker_string='unavailable')
    save_day(extra_root, DAY, bars, taker_string='unavailable')
    extra_klines = extra_root / 'btcusdt' / 'klines_1m'

    market = CompressionMarketSource(primary, extra_klines).day(DAY)
    assert np.isfinite(market.bars).all()
    assert float(market.bars[79, 3]) == pytest.approx(105.)
    assert np.isnan(market.taker_buy).all()
    assert market.extra_minutes == 1440

    out = tmp_path / 'out'
    result = run_cli(primary, out, extra=('--extra-klines-dir', str(extra_klines)))
    assert (result.returncode, result.stderr) == (0, '')
    row = find_row(read_csv(out / 'results.csv'), window='design', tf_minutes='5',
                   side='LONG', horizon_minutes='15', group='base')
    assert int(row['admitted']) == 1 and int(row['scored']) == 1
    assert float(row['gross_mean_bps']) == pytest.approx(1000.)
    assert int(row['flow_unknown']) == 1
    summary = (out / 'SUMMARY.md').read_text(encoding='utf-8')
    assert 'extra-directory filled minutes: 1440' in summary
    assert 'taker_buy known minutes: 0, unknown observed minutes: 1440' in summary


def test_compression_source_precedence_duplicates_later_gaps_and_required_schema(tmp_path):
    from backend_nautilus.analysis.compression_study.source import CompressionMarketSource

    primary = tmp_path / 'primary'
    extra_root = tmp_path / 'extra_root'
    p_bars = base_day()
    p_taker = flat_taker(5.0)
    for slot in (10, 30, 31, 40):
        p_bars[slot] = [math.nan] * 5
    save_day(primary, DAY, p_bars, p_taker)
    p_path = primary / 'btcusdt' / 'klines_1m' / f'{DAY}.parquet'
    p_table = pq.read_table(p_path)
    pq.write_table(pa.concat_tables([p_table, p_table.slice(20, 1)]), p_path)

    extra_bars = base_day() + 500.0
    extra_bars[40] = [math.nan] * 5
    save_day(extra_root, DAY, extra_bars, flat_taker(7.0))
    e_path = extra_root / 'btcusdt' / 'klines_1m' / f'{DAY}.parquet'
    e_table = pq.read_table(e_path)
    pq.write_table(pa.concat_tables([e_table, e_table.slice(30, 1)]), e_path)
    extra_klines = extra_root / 'btcusdt' / 'klines_1m'

    market = CompressionMarketSource(primary, extra_klines).day(DAY)
    assert float(market.bars[0, 0]) == pytest.approx(100.)
    assert float(market.taker_buy[0]) == pytest.approx(5.)
    # Primary missing slot filled by secondary; duplicate primary slot too.
    assert float(market.bars[10, 0]) == pytest.approx(600.)
    assert float(market.taker_buy[10]) == pytest.approx(7.)
    assert float(market.bars[20, 0]) == pytest.approx(600.)
    assert float(market.taker_buy[20]) == pytest.approx(7.)
    # Extra duplicate leaves gap; later extra slot does not forward-fill the gap.
    assert not np.isfinite(market.bars[30, 0])
    assert float(market.bars[31, 0]) == pytest.approx(600.)
    assert not np.isfinite(market.bars[40, 0])
    assert market.extra_minutes == 3

    good = tmp_path / 'good'
    save_day(good, DAY, base_day(), flat_taker())
    good_path = good / 'btcusdt' / 'klines_1m' / f'{DAY}.parquet'
    good_data = pq.read_table(good_path).to_pydict()

    missing = tmp_path / 'missing_required'
    missing_path = missing / 'btcusdt' / 'klines_1m' / f'{DAY}.parquet'
    missing_path.parent.mkdir(parents=True)
    no_open = dict(good_data)
    no_open.pop('open')
    pq.write_table(pa.table(no_open), missing_path)
    with pytest.raises(ValueError, match='expected klines columns'):
        CompressionMarketSource(missing).day(DAY)

    wrong = tmp_path / 'wrong_required_type'
    wrong_path = wrong / 'btcusdt' / 'klines_1m' / f'{DAY}.parquet'
    wrong_path.parent.mkdir(parents=True)
    bad_open = dict(good_data)
    bad_open['open'] = ['bad'] * len(bad_open['open'])
    pq.write_table(pa.table(bad_open), wrong_path)
    with pytest.raises(ValueError, match='expected numeric klines column'):
        CompressionMarketSource(wrong).day(DAY)

    out = tmp_path / 'bad_out'
    result = run_cli(missing, out)
    assert (result.returncode, result.stdout) == (2, '')
    assert result.stderr.startswith('compression_study: error: ')
    assert not out.exists()


def test_cli_split_fail_closed_and_unknown_aggressor_separate(tmp_path):
    data = tmp_path / 'input'
    save_day(data, DAY - timedelta(days=1), base_day(), flat_taker())
    bars = base_day()
    bars[1439] = [100., 105., 99., 105., 10.]
    save_day(data, DAY, bars, None)  # no taker_buy_volume column -> unknown
    save_day(data, DAY + timedelta(days=1), base_day(), flat_taker())
    out = tmp_path / 'out'
    result = run_cli(data, out, design_from=DAY, design_to=DAY,
                     eval_from=DAY + timedelta(days=1), eval_to=DAY + timedelta(days=1))
    assert (result.returncode, result.stderr) == (0, '')
    rows = read_csv(out / 'results.csv')
    row = find_row(rows, window='design', tf_minutes='60', side='LONG',
                   horizon_minutes='15', group='base')
    assert int(row['admitted']) == 1
    assert int(row['split_censored']) == 1
    assert int(row['scored']) == 0
    assert int(row['flow_unknown']) == 1
    assert int(row['flow_pass']) == 0 and int(row['flow_reject']) == 0


def test_cli_missing_entry_path_and_duplicate_gap_handling(tmp_path):
    from backend_nautilus.analysis.compression_study.source import CompressionMarketSource

    data = tmp_path / 'input'
    save_day(data, DAY - timedelta(days=1), base_day(), flat_taker())
    bars, taker = long_trigger_day()
    bars[80] = [math.nan] * 5  # exact next 1m open unavailable
    save_day(data, DAY, bars, taker)
    out_missing = tmp_path / 'out_missing'
    result = run_cli(data, out_missing, design_from=DAY, design_to=DAY,
                     eval_from=DAY + timedelta(days=1), eval_to=DAY + timedelta(days=1))
    assert (result.returncode, result.stderr) == (0, '')
    row = find_row(read_csv(out_missing / 'results.csv'), window='design',
                   tf_minutes='5', side='LONG', horizon_minutes='15', group='base')
    assert int(row['entry_unavailable']) == 1 and int(row['scored']) == 0

    data2 = tmp_path / 'input2'
    save_day(data2, DAY - timedelta(days=1), base_day(), flat_taker())
    bars, taker = long_trigger_day()
    bars[90] = [math.nan] * 5  # gap in the exact hold path
    save_day(data2, DAY, bars, taker)
    out_path = tmp_path / 'out_path'
    result = run_cli(data2, out_path, design_from=DAY, design_to=DAY,
                     eval_from=DAY + timedelta(days=1), eval_to=DAY + timedelta(days=1))
    assert (result.returncode, result.stderr) == (0, '')
    row = find_row(read_csv(out_path / 'results.csv'), window='design',
                   tf_minutes='5', side='LONG', horizon_minutes='15', group='base')
    assert int(row['path_unavailable']) == 1 and int(row['scored']) == 0

    # Duplicate minute rows invalidate that minute slot (gap), never duplicated.
    dup = tmp_path / 'dup'
    dup_bars = base_day()
    save_day(dup, DAY, dup_bars, flat_taker())
    path = dup / 'btcusdt' / 'klines_1m' / f'{DAY}.parquet'
    table = pq.read_table(path)
    pq.write_table(pa.concat_tables([table, table.slice(80, 1)]), path)
    market = CompressionMarketSource(dup).day(DAY)
    assert not np.isfinite(market.bars[80, 0])
    assert int(np.isfinite(market.bars[:, 0]).sum()) == 1439


def test_cli_older_prefix_before_warmup_is_bounded_and_poison_ignored(tmp_path):
    data = tmp_path / 'input'
    save_day(data, DAY - timedelta(days=2), base_day(), flat_taker())
    save_day(data, DAY - timedelta(days=1), base_day(), flat_taker())
    save_day(data, DAY, *long_trigger_day(exit15_open=110., taker_trigger=6.))
    save_day(data, DAY + timedelta(days=1), base_day(), flat_taker())
    out_a = tmp_path / 'a'
    result = run_cli(data, out_a, design_from=DAY, design_to=DAY,
                     eval_from=DAY + timedelta(days=1), eval_to=DAY + timedelta(days=1))
    assert (result.returncode, result.stderr) == (0, '')
    poison = base_day() * 100.
    poison[0] = [1., 999., 0.5, 500., 1.]
    save_day(data, DAY - timedelta(days=2), poison, flat_taker())
    out_b = tmp_path / 'b'
    result = run_cli(data, out_b, design_from=DAY, design_to=DAY,
                     eval_from=DAY + timedelta(days=1), eval_to=DAY + timedelta(days=1))
    assert (result.returncode, result.stderr) == (0, '')
    for fname in ('thresholds.csv', 'results.csv', 'SUMMARY.md'):
        assert (out_a / fname).read_bytes() == (out_b / fname).read_bytes()


def test_cli_holdout_poison_does_not_change_design_fit_or_rows(tmp_path):
    data = tmp_path / 'input'
    save_day(data, DAY - timedelta(days=1), base_day(), flat_taker())
    save_day(data, DAY, *long_trigger_day(exit15_open=110., taker_trigger=6.))
    save_day(data, DAY + timedelta(days=1), *wide_box_day(exit15_open=120., taker_trigger=4.))
    save_day(data, DAY + timedelta(days=2), base_day(), flat_taker())
    out_a = tmp_path / 'a'
    result = run_cli(data, out_a, design_from=DAY, design_to=DAY + timedelta(days=1),
                     eval_from=DAY + timedelta(days=2), eval_to=DAY + timedelta(days=2))
    assert (result.returncode, result.stderr) == (0, '')

    poison_bars = base_day() * 50.
    poison_bars[79] = [100., 500., 1., 400., 999.]
    save_day(data, DAY + timedelta(days=2), poison_bars, flat_taker())
    out_b = tmp_path / 'b'
    result = run_cli(data, out_b, design_from=DAY, design_to=DAY + timedelta(days=1),
                     eval_from=DAY + timedelta(days=2), eval_to=DAY + timedelta(days=2))
    assert (result.returncode, result.stderr) == (0, '')
    assert (out_a / 'thresholds.csv').read_bytes() == (out_b / 'thresholds.csv').read_bytes()
    rows_a = [row for row in read_csv(out_a / 'results.csv') if row['window'] == 'design']
    rows_b = [row for row in read_csv(out_b / 'results.csv') if row['window'] == 'design']
    assert rows_a == rows_b


def test_cli_extra_older_klines_fallback_and_coverage_report(tmp_path):
    primary = tmp_path / 'data'
    extra = tmp_path / 'old_klines'
    save_day(extra, DAY - timedelta(days=1), base_day(), flat_taker())
    save_day(extra, DAY, *long_trigger_day(), )
    save_day(primary, DAY + timedelta(days=1), base_day(), flat_taker())
    out = tmp_path / 'out'
    result = run_cli(primary, out, extra=('--extra-klines-dir', str(extra / 'btcusdt' / 'klines_1m')))
    assert (result.returncode, result.stderr) == (0, '')
    summary = (out / 'SUMMARY.md').read_text(encoding='utf-8')
    assert 'extra-directory filled minutes: 1440' in summary
    assert 'missing UTC days: none' in summary
    row = find_row(read_csv(out / 'results.csv'), window='design',
                   tf_minutes='5', side='LONG', horizon_minutes='15', group='base')
    assert int(row['admitted']) == 1 and int(row['scored']) == 1
    assert float(row['gross_mean_bps']) == pytest.approx(1000.)


def test_cli_missing_days_reported_as_gaps_not_fabricated(tmp_path):
    data = tmp_path / 'input'
    save_day(data, DAY, base_day(), flat_taker())
    out = tmp_path / 'out'
    result = run_cli(data, out, design_from=DAY, design_to=DAY,
                     eval_from=DAY + timedelta(days=1), eval_to=DAY + timedelta(days=1))
    assert (result.returncode, result.stderr) == (0, '')
    summary = (out / 'SUMMARY.md').read_text(encoding='utf-8')
    assert f'missing UTC days: {DAY + timedelta(days=1)}' in summary


def test_thresholds_use_linear_q20_and_active_day_bootstrap_helper(tmp_path):
    from backend_nautilus.analysis.edge_scan.stats import block_bootstrap_mean_ci
    from backend_nautilus.analysis.compression_study.engine import Config, run_study
    from backend_nautilus.analysis.compression_study.source import CompressionMarketSource
    import numpy as np

    assert float(np.quantile([0., 1., 2., 3., 4.], 0.20)) == pytest.approx(0.8)
    data = tmp_path / 'input'
    save_day(data, DAY - timedelta(days=1), base_day(), flat_taker())
    save_day(data, DAY, *long_trigger_day(exit15_open=110., taker_trigger=6.))
    save_day(data, DAY + timedelta(days=1), base_day(), flat_taker())
    config = Config(DAY, DAY, DAY + timedelta(days=1), DAY + timedelta(days=1),
                    bootstrap_resamples=32, seed=7)
    result = run_study(CompressionMarketSource(data), config)
    row = next(r for r in result.rows
               if r['window'] == 'design' and r['tf_minutes'] == 5
               and r['side'] == 'LONG' and r['horizon_minutes'] == 15
               and r['group'] == 'base')
    assert row['scored'] == 1 and row['active_days'] == 1
    entry_day = DAY.toordinal()
    ci = block_bootstrap_mean_ci({entry_day: [1000.]}, resamples=32, seed=7)
    assert row['gross_day_ci_low_bps'] == pytest.approx(ci.low)
    assert row['gross_day_ci_high_bps'] == pytest.approx(ci.high)
