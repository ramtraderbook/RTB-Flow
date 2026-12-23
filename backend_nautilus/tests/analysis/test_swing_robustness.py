"""Behavioral synthetic-only tests for the Donchian robustness study."""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / 'scripts' / 'research' / 'swing_robustness_study.py'
MS = 60_000
EPOCH_ORD = date(1970, 1, 1).toordinal()


def abs_min(day: date, hour: int = 0, minute: int = 0) -> int:
    return day.toordinal() * 1440 + hour * 60 + minute


def grid_ms(day: date, hour: int) -> int:
    return ((day.toordinal() - EPOCH_ORD) * 86400 + hour * 3600) * 1000


def flat_bars(open_=100.0, high=101.0, low=99.0, close=100.0, volume=10.0):
    return np.tile([open_, high, low, close, volume], (1440, 1)).astype(float)


def save_bars(directory: Path, day: date, bars: np.ndarray, taker_buy=None):
    directory.mkdir(parents=True, exist_ok=True)
    ordinal = (day - date(1970, 1, 1)).days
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
    else:
        data['taker_buy_volume'] = bars[:, 4] * 0.5
    pq.write_table(pa.table(data), directory / f'{day}.parquet')


def save_flat_sequence(directory: Path, first: date, count: int):
    for i in range(count):
        save_bars(directory, first + timedelta(days=i), flat_bars())


def write_funding(path: Path, rows) -> Path:
    path.write_text(json.dumps({
        'schema_version': 1,
        'rows': [[grid_ms(day, hour), rate] for day, hour, rate in rows],
    }), encoding='utf-8')
    return path


# ---------------------------------------------------------------- funding


def test_funding_sign_grid_offsets_boundaries_and_unknown(tmp_path):
    from backend_nautilus.analysis.swing_robustness.engine import (
        funding_for_trade, load_funding_rates,
    )

    day = date(2020, 1, 1)
    funding = tmp_path / 'funding.json'
    raw = {
        'schema_version': 1,
        'rows': [
            [grid_ms(day, 8) + 47, 0.001],
            [grid_ms(day, 16) - 500, -0.002],
        ],
    }
    funding.write_text(json.dumps(raw), encoding='utf-8')
    rates = load_funding_rates(funding)
    assert set(rates) == {grid_ms(day, 8), grid_ms(day, 16)}
    assert rates[grid_ms(day, 8)] == pytest.approx(0.001)

    # entry < ts <= exit: 08:00 is inside, long pays positive rate.
    known, cost = funding_for_trade(abs_min(day), abs_min(day, 12), rates, side=1)
    assert known is True and cost == pytest.approx(10.0)
    # Entry exactly on a settlement excludes it; exit exactly on settlement includes it.
    known, cost = funding_for_trade(
        abs_min(day, 8), abs_min(day, 16), rates, side=1)
    assert known is True and cost == pytest.approx(-20.0)
    known, cost = funding_for_trade(
        abs_min(day), abs_min(day, 8), rates, side=1)
    assert known is True and cost == pytest.approx(10.0)
    # No settlement in the interval is known zero.
    known, cost = funding_for_trade(
        abs_min(day), abs_min(day, 7), rates, side=1)
    assert known is True and cost == pytest.approx(0.0)
    # Any settlement in the interval missing from the table is unknown.
    known, cost = funding_for_trade(
        abs_min(day), abs_min(day, 12), {grid_ms(day, 16): -0.002}, side=1)
    assert known is False and cost is None

    # Duplicate after normalization, off-grid beyond tolerance, bad types fail closed.
    bad = tmp_path / 'bad.json'
    bad.write_text(json.dumps({'rows': [
        [grid_ms(day, 8), 0.001], [grid_ms(day, 8) + 100, 0.001]]}))
    with pytest.raises(ValueError):
        load_funding_rates(bad)
    bad.write_text(json.dumps({'rows': [[grid_ms(day, 8) + 120_000, 0.001]]}))
    with pytest.raises(ValueError):
        load_funding_rates(bad)
    bad.write_text(json.dumps({'rows': [[grid_ms(day, 8), True]]}))
    with pytest.raises(ValueError):
        load_funding_rates(bad)


# ---------------------------------------------------------------- stops


def test_stop_trigger_gap_entry_bar_slippage_and_funding_cut():
    from backend_nautilus.analysis.swing_robustness.engine import (
        funding_for_trade, simulate_stop_variants,
    )

    day = date(2020, 1, 1)
    horizon = 240
    entry_abs = abs_min(day)
    entry_price = 100.0
    atr = 10.0
    path = np.tile([100.0, 101.0, 99.0, 100.0, 10.0], (horizon, 1))

    # No trigger: all variants match the no-stop outcome.
    out = simulate_stop_variants(entry_abs, entry_price, entry_abs + horizon,
                                 110.0, path, atr, (1.0, 2.0, 3.0))
    for k in (1.0, 2.0, 3.0):
        assert out[k]['hit'] is False
        assert out[k]['exit_abs'] == entry_abs + horizon
        assert out[k]['gross_bps'] == pytest.approx(1000.0)

    # Trigger at bar 5: low 79 <= stop 80, open 79.5 => min(stop, open)=79.5.
    triggered = path.copy()
    triggered[5] = [79.5, 80.0, 79.0, 79.2, 10.0]
    out = simulate_stop_variants(entry_abs, entry_price, entry_abs + horizon,
                                 110.0, triggered, atr, (2.0,))
    fill = 79.5 * (1.0 - 5.0 / 10_000.0)
    assert out[2.0]['hit'] is True
    assert out[2.0]['exit_abs'] == entry_abs + 5
    assert out[2.0]['exit_price'] == pytest.approx(fill)
    assert out[2.0]['gross_bps'] == pytest.approx((fill / entry_price - 1) * 1e4)

    # Gap through stop: open 75 < stop 80 => min(stop, open) = 75.
    gapped = path.copy()
    gapped[10] = [75.0, 76.0, 74.0, 75.5, 10.0]
    out = simulate_stop_variants(entry_abs, entry_price, entry_abs + horizon,
                                 110.0, gapped, atr, (2.0,))
    assert out[2.0]['exit_price'] == pytest.approx(75.0 * (1.0 - 5.0 / 10_000.0))

    # Entry bar itself can trigger.
    entry_trigger = path.copy()
    entry_trigger[0] = [100.0, 101.0, 70.0, 72.0, 10.0]
    out = simulate_stop_variants(entry_abs, entry_price, entry_abs + horizon,
                                 110.0, entry_trigger, atr, (2.0,))
    assert out[2.0]['hit'] is True
    assert out[2.0]['exit_abs'] == entry_abs
    assert out[2.0]['exit_price'] == pytest.approx(80.0 * (1.0 - 5.0 / 10_000.0))

    # Funding cut uses settlements before the actual exit: trigger at 08:00
    # includes the 08:00 settlement; trigger at 07:59 excludes it.
    rates = {grid_ms(day, 8): 0.001}
    earlier = abs_min(day, 7, 59)
    at_8 = abs_min(day, 8)
    known_e, cost_e = funding_for_trade(entry_abs, earlier, rates, side=1)
    known_8, cost_8 = funding_for_trade(entry_abs, at_8, rates, side=1)
    assert known_e and cost_e == 0.0
    assert known_8 and cost_8 == pytest.approx(10.0)


# ---------------------------------------------------------------- concentration


def test_concentration_removals_metrics_and_loyo():
    from backend_nautilus.analysis.swing_robustness.engine import (
        compute_concentration,
    )

    day = date(2020, 1, 2)
    values = [10.0, -20.0, 5.0, -10.0]
    trades = [
        {'window': 'y2020', 'entry_abs': abs_min(day + timedelta(days=i)),
         'net_bps': value}
        for i, value in enumerate(values)
    ]
    stats = compute_concentration(
        trades, years=['y2020', 'y2021'], draws=64, seed=7)
    assert stats['trades'] == 4
    assert stats['mean_bps'] == pytest.approx(-3.75)
    assert stats['median_bps'] == pytest.approx(-2.5)
    # Win rate is strict > 0: 2 of 4.
    assert stats['win_rate'] == pytest.approx(0.5)
    # Profit factor positive 15 / abs negative 30.
    assert stats['profit_factor'] == pytest.approx(0.5)
    assert stats['worst_bps'] == pytest.approx(-20.0)
    # Cumulative curve 0,10,-10,-5,-15 => peak 10 to trough -15 => 25.
    assert stats['max_drawdown_bps'] == pytest.approx(25.0)

    ordered = sorted(values)
    total = sum(values)
    n = len(values)
    for pct, top_n in ((1, 1), (2, 1), (5, 1), (10, 1)):
        top_sum = sum(ordered[-top_n:])
        assert stats[f'top_{pct}pct_net_share'] == pytest.approx(top_sum / total)
    assert stats['top_remove_pct'] == 5
    assert stats['remove_top5_mean_bps'] == pytest.approx(
        np.mean([-20.0, -10.0, 5.0]))
    assert stats['remove_top_bottom5_mean_bps'] == pytest.approx(
        np.mean([-10.0, 5.0]))
    # Leave-one-year-out: y2020 removes all, y2021 leaves all.
    assert stats['loyo_mean_bps']['y2020'] is None
    assert stats['loyo_mean_bps']['y2021'] == pytest.approx(-3.75)

    # ceil(): 3 trades => 5% is ceil(0.15)=1; 20 trades => ceil(1)=1.
    more = [
        {'window': 'y2020', 'entry_abs': abs_min(day + timedelta(days=i)),
         'net_bps': float(i + 1)}
        for i in range(3)
    ]
    stats = compute_concentration(more, draws=16, seed=3)
    assert stats['top_remove_pct'] == 5
    assert stats['remove_top5_mean_bps'] == pytest.approx(1.5)

    # Exact zero is not a win; no losses => profit factor undefined.
    zero = [
        {'window': 'y2020', 'entry_abs': abs_min(day), 'net_bps': 0.0},
        {'window': 'y2020', 'entry_abs': abs_min(day + timedelta(days=1)),
         'net_bps': 5.0},
    ]
    stats = compute_concentration(zero, draws=16, seed=3)
    assert stats['win_rate'] == pytest.approx(0.5)
    assert stats['profit_factor'] is None


def test_month_block_bootstrap_determinism_and_blocks():
    from backend_nautilus.analysis.swing_robustness.engine import (
        monthly_block_bootstrap_ci, compute_concentration,
    )

    day = date(2020, 1, 2)
    trades = [
        {'window': 'y2020', 'entry_abs': abs_min(day), 'net_bps': 10.0},
        {'window': 'y2020', 'entry_abs': abs_min(day + timedelta(days=1)),
         'net_bps': 30.0},
        {'window': 'y2020', 'entry_abs': abs_min(date(2020, 2, 3)),
         'net_bps': -5.0},
        {'window': 'y2020', 'entry_abs': abs_min(date(2020, 3, 4)),
         'net_bps': 15.0},
    ]
    first = monthly_block_bootstrap_ci(trades, draws=128, seed=11)
    second = monthly_block_bootstrap_ci(list(reversed(trades)), draws=128, seed=11)
    assert first == second
    assert first[0] <= first[1]
    # Single month block resamples to itself: degenerate CI at the mean.
    single = trades[:2]
    low, high = monthly_block_bootstrap_ci(single, draws=32, seed=11)
    assert low == pytest.approx(20.0) and high == pytest.approx(20.0)
    stats = compute_concentration(trades, draws=128, seed=11)
    assert (stats['ci_low_bps'], stats['ci_high_bps']) == first


# ---------------------------------------------------------------- timing null


def _null_year(name: str, start: date, length: int, signals_by_n, outcomes_by_h):
    day_ords = tuple((start + timedelta(days=i)).toordinal()
                     for i in range(length))
    return __import__(
        'backend_nautilus.analysis.swing_robustness.engine', fromlist=['YearNullData']
    ).YearNullData(name, day_ords, signals_by_n, outcomes_by_h)


def test_timing_null_identity_planted_signal_and_pure_noise():
    from backend_nautilus.analysis.swing_robustness.engine import (
        HOLDS, LOOKBACKS, evaluate_null_shifts, timing_null,
    )

    start = date(2020, 1, 2)
    length = 120
    signal = np.zeros(length, dtype=bool)
    signal[[3, 17, 31, 58, 79, 91]] = True
    signals = {n: signal.copy() for n in LOOKBACKS}
    outcomes = {}
    for h in HOLDS:
        outcomes[h] = [(True, 100.0 if signal[i] else -50.0)
                       for i in range(length)]
    year = _null_year('y2020', start, length, signals, outcomes)

    observed = evaluate_null_shifts([year], [0])
    assert observed['primary_mean_bps'] == pytest.approx(100.0 - 13.0)
    assert observed['max_cell_mean_bps'] == pytest.approx(100.0 - 13.0)

    result = timing_null([year], draws=500, seed=7)
    # Identity shift reproduces observed statistics.
    assert result['observed_primary_bps'] == pytest.approx(
        observed['primary_mean_bps'])
    assert result['observed_max_bps'] == pytest.approx(
        observed['max_cell_mean_bps'])
    # Planted signal: observed is far above circular-shift null.
    assert result['p_a'] <= 0.05
    assert result['p_b'] <= 0.05

    # Pure noise: every outcome is the same constant, so all shifts have the
    # same mean and the one-sided p is maximal.
    noise_outcomes = {h: [(True, 5.0) for _ in range(length)] for h in HOLDS}
    noise = _null_year('y2020', start, length, signals, noise_outcomes)
    noise_result = timing_null([noise], draws=50, seed=7)
    assert noise_result['observed_primary_bps'] == pytest.approx(5.0 - 13.0)
    assert noise_result['p_a'] == pytest.approx(1.0)
    assert noise_result['p_b'] == pytest.approx(1.0)


# ---------------------------------------------------------------- gates


def _good_metrics(**overrides):
    metrics = {
        'seen_net_mean': 5.0,
        'seen_net_ci_low': 1.0,
        'seen_remove_top5_mean': 2.0,
        'seen_loyo_means': {f'y{year}': 3.0 for year in range(2020, 2027)},
        'timing_null_p_b': 0.01,
        'stop_no_net_mean': 5.0,
        'stop_primary_net_mean': 4.0,
        'stop_net_means': {1.0: 4.0, 1.5: 4.0, 2.0: 4.0, 3.0: 4.0},
        'spot_net_mean': 2.0,
        'spot_scored': 30,
    }
    metrics.update(overrides)
    return metrics


def test_gate_boundaries_and_verdict_table():
    from backend_nautilus.analysis.swing_robustness.engine import evaluate_gates

    base = evaluate_gates(_good_metrics())
    assert base['verdict'] == 'PASS'
    assert all(base['gates'][f'G{i}']['status'] == 'PASS' for i in range(1, 7))

    # G1: strict mean > 0 and CI low > 0.
    assert evaluate_gates(_good_metrics(seen_net_ci_low=0.0))[
        'gates']['G1']['status'] == 'FAIL'
    assert evaluate_gates(_good_metrics(seen_net_mean=0.0))[
        'gates']['G1']['status'] == 'FAIL'
    # G2: strict > 0 after top 5% removal.
    assert evaluate_gates(_good_metrics(seen_remove_top5_mean=0.0))[
        'gates']['G2']['status'] == 'FAIL'
    # G3: every leave-one-year-out mean > 0.
    bad_loyo = {f'y{year}': 3.0 for year in range(2020, 2027)}
    bad_loyo['y2023'] = 0.0
    assert evaluate_gates(_good_metrics(seen_loyo_means=bad_loyo))[
        'gates']['G3']['status'] == 'FAIL'
    # G4: p <= 0.05 inclusive.
    assert evaluate_gates(_good_metrics(timing_null_p_b=0.05))[
        'gates']['G4']['status'] == 'PASS'
    assert evaluate_gates(_good_metrics(timing_null_p_b=0.051))[
        'gates']['G4']['status'] == 'FAIL'
    # G5: k=2 > 0 and >= 70% of no-stop, at least 3 of 4 k > 0.
    assert evaluate_gates(_good_metrics(
        stop_primary_net_mean=3.5, stop_no_net_mean=5.0))[
        'gates']['G5']['status'] == 'PASS'
    assert evaluate_gates(_good_metrics(
        stop_primary_net_mean=3.49, stop_no_net_mean=5.0))[
        'gates']['G5']['status'] == 'FAIL'
    assert evaluate_gates(_good_metrics(
        stop_primary_net_mean=0.0, stop_no_net_mean=5.0))[
        'gates']['G5']['status'] == 'FAIL'
    two_pos = {1.0: 1.0, 1.5: 1.0, 2.0: -1.0, 3.0: -1.0}
    assert evaluate_gates(_good_metrics(stop_net_means=two_pos))[
        'gates']['G5']['status'] == 'FAIL'
    three_pos = {1.0: 1.0, 1.5: 1.0, 2.0: 3.5, 3.0: 0.0}
    assert evaluate_gates(_good_metrics(stop_net_means=three_pos))[
        'gates']['G5']['status'] == 'PASS'
    # G6: net > 0 and >= 30 scored; fewer than 30 is INCONCLUSIVE.
    assert evaluate_gates(_good_metrics(spot_scored=29))[
        'gates']['G6']['status'] == 'INCONCLUSIVE'
    assert evaluate_gates(_good_metrics(spot_scored=29))['verdict'] == 'INCONCLUSIVE'
    assert evaluate_gates(_good_metrics(spot_scored=30, spot_net_mean=0.0))[
        'gates']['G6']['status'] == 'FAIL'

    # Verdict table.
    # G6 fails => FAIL even if everything else passes.
    assert evaluate_gates(_good_metrics(
        spot_scored=30, spot_net_mean=-1.0))['verdict'] == 'FAIL'
    # G1 point estimate <= 0 => FAIL.
    assert evaluate_gates(_good_metrics(
        seen_net_mean=0.0, seen_net_ci_low=-1.0))['verdict'] == 'FAIL'
    # Two or more gate failures => FAIL.
    two_fail = evaluate_gates(_good_metrics(
        seen_remove_top5_mean=0.0, timing_null_p_b=0.5))
    assert two_fail['verdict'] == 'FAIL'
    # One non-G1-point failure, G6 passes => INCONCLUSIVE.
    one_fail = evaluate_gates(_good_metrics(seen_remove_top5_mean=0.0))
    assert one_fail['verdict'] == 'INCONCLUSIVE'
    # G1 CI low <= 0 but point > 0 is one failure => INCONCLUSIVE.
    ci_fail = evaluate_gates(_good_metrics(seen_net_ci_low=0.0))
    assert ci_fail['verdict'] == 'INCONCLUSIVE'
    # G6 inconclusive and all others pass => INCONCLUSIVE.
    assert evaluate_gates(_good_metrics(spot_scored=10))['verdict'] == 'INCONCLUSIVE'


# ---------------------------------------------------------------- CLI fixtures


def build_seen_data(root: Path, *, poison=False):
    klines = root / 'btcusdt' / 'klines_1m'
    # 55 completed days before 2020-02-25 (Jan 1..Feb 24).
    save_flat_sequence(klines, date(2020, 1, 1), 55)
    save_bars(klines, date(2020, 2, 25),
              flat_bars(100.0, 103.0, 99.0, 102.0))
    entry = flat_bars()
    entry[240] = [105.0, 106.0, 104.0, 105.0, 10.0]
    entry[480] = [108.0, 109.0, 107.0, 108.0, 10.0]
    entry[720] = [110.0, 111.0, 109.0, 110.0, 10.0]
    entry[960] = [106.0, 107.0, 105.0, 106.0, 10.0]
    if poison:
        # Poison strictly after the 720m primary exit open (minute 720):
        # minute 721 onward and the next day change; minute 720 stays intact.
        entry[721:] = [500.0, 501.0, 499.0, 500.0, 10.0]
    save_bars(klines, date(2020, 2, 26), entry)
    next_day = flat_bars(111.0, 112.0, 110.0, 111.0)
    next_day[0] = [112.0, 113.0, 111.0, 111.0, 10.0]
    if poison:
        next_day[:] = [500.0, 501.0, 499.0, 500.0, 10.0]
    save_bars(klines, date(2020, 2, 27), next_day)
    return root


def build_spot_data(root: Path):
    # 55 completed days before 2019-02-25 (Jan 1..Feb 24).
    save_flat_sequence(root, date(2019, 1, 1), 55)
    save_bars(root, date(2019, 2, 25), flat_bars(100.0, 103.0, 99.0, 102.0))
    entry = flat_bars()
    entry[720] = [110.0, 111.0, 109.0, 110.0, 10.0]
    save_bars(root, date(2019, 2, 26), entry)
    save_bars(root, date(2019, 2, 27), flat_bars())
    return root


@pytest.fixture(scope='module')
def base_inputs(tmp_path_factory):
    root = tmp_path_factory.mktemp('robust-inputs')
    data = build_seen_data(root / 'data')
    extra = root / 'extra'
    extra.mkdir()
    spot = build_spot_data(root / 'spot')
    funding = write_funding(root / 'funding.json', [
        (date(2020, 2, 26), 8, 0.0002),
        (date(2020, 2, 26), 16, 0.0001),
        (date(2020, 2, 27), 0, 0.0003),
    ])
    return {'root': root, 'data': data, 'extra': extra, 'spot': spot,
            'funding': funding}


def run_cli(data, extra, funding, spot, out, *, reconcile=None,
            draws=32, seed=3, timeout=240):
    args = [
        sys.executable, '-B', str(SCRIPT),
        '--data-dir', str(data),
        '--extra-klines-dir', str(extra),
        '--funding-file', str(funding),
        '--spot-klines-dir', str(spot),
        '--output', str(out),
        '--min-free-ram-gb', '0',
        '--bootstrap-draws', str(draws),
        '--timing-null-draws', str(draws),
        '--seed', str(seed),
    ]
    if reconcile is not None:
        args += ['--reconcile-dir', str(reconcile)]
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def read_csv(path: Path):
    with path.open(encoding='utf-8', newline='') as fh:
        return list(csv.DictReader(fh))


def test_cli_artifacts_deterministic_and_primary_rows(base_inputs, tmp_path):
    inp = base_inputs
    out1 = tmp_path / 'out1'
    out2 = tmp_path / 'out2'
    first = run_cli(inp['data'], inp['extra'], inp['funding'], inp['spot'], out1)
    assert (first.returncode, first.stderr) == (0, ''), first.stderr
    second = run_cli(inp['data'], inp['extra'], inp['funding'], inp['spot'], out2)
    assert (second.returncode, second.stderr) == (0, ''), second.stderr
    expected = {'SUMMARY.md', 'gates.json', 'trades.csv', 'per_year.csv',
                'grid.csv', 'stops.csv', 'null.csv'}
    assert {p.name for p in out1.iterdir()} == expected
    for name in expected:
        assert (out1 / name).read_bytes() == (out2 / name).read_bytes(), name

    summary = (out1 / 'SUMMARY.md').read_text(encoding='utf-8')
    # Gates table first: no other '## ' section before it.
    assert summary.splitlines()[0].startswith('#')
    assert summary.index('## ') == summary.index('## Gates')
    gates = json.loads((out1 / 'gates.json').read_text(encoding='utf-8'))
    assert set(gates['gates']) == {'G1', 'G2', 'G3', 'G4', 'G5', 'G6'}
    assert gates['verdict'] in {'PASS', 'FAIL', 'INCONCLUSIVE'}
    assert 'not out-of-sample' in summary.lower()
    assert 'proxy' in summary.lower()
    assert '800' in summary
    assert 'secondary' in summary.lower()

    trades = read_csv(out1 / 'trades.csv')
    seen_primary = [r for r in trades
                    if r['dataset'] == 'seen' and r['rule'] == 'donchian_1d_lb20'
                    and r['horizon_minutes'] == '720']
    spot_primary = [r for r in trades
                    if r['dataset'] == 'spot' and r['rule'] == 'donchian_1d_lb20'
                    and r['horizon_minutes'] == '720']
    assert {r['stop_k'] for r in seen_primary} == {'0', '1.0', '1.5', '2.0', '3.0'}
    assert {r['stop_k'] for r in spot_primary} == {'0', '1.0', '1.5', '2.0', '3.0'}
    seen_no_stop = next(r for r in seen_primary if r['stop_k'] == '0')
    assert float(seen_no_stop['gross_bps']) == pytest.approx(1000.0)
    assert seen_no_stop['funding_known'] == 'True'
    assert float(seen_no_stop['funding_bps']) == pytest.approx(2.0)
    assert float(seen_no_stop['net_bps']) == pytest.approx(985.0)
    spot_no_stop = next(r for r in spot_primary if r['stop_k'] == '0')
    assert float(spot_no_stop['gross_bps']) == pytest.approx(1000.0)
    assert float(spot_no_stop['net_bps']) == pytest.approx(987.0)

    per_year = read_csv(out1 / 'per_year.csv')
    seen_years = [r for r in per_year if r['dataset'] == 'seen']
    assert {r['window'] for r in seen_years} == {
        'y2020', 'y2021', 'y2022', 'y2023', 'y2024', 'y2025', 'y2026', 'seen'}
    spot_years = [r for r in per_year if r['dataset'] == 'spot']
    assert {'spot_2017_2019', 'y2017', 'y2018', 'y2019'} <= {
        r['window'] for r in spot_years}
    grid = read_csv(out1 / 'grid.csv')
    assert len([r for r in grid if r['dataset'] == 'seen']) == 25
    assert len([r for r in grid if r['dataset'] == 'spot']) == 25
    stops = read_csv(out1 / 'stops.csv')
    assert len([r for r in stops if r['dataset'] == 'seen']) == 5
    assert len([r for r in stops if r['dataset'] == 'spot']) == 5
    no_stop = next(r for r in stops
                   if r['dataset'] == 'seen' and r['stop_k'] == '0')
    for col in ('mae_p50_bps', 'mae_p90_bps', 'mae_p95_bps', 'mae_max_bps'):
        assert float(no_stop[col]) >= 0.0
    null = read_csv(out1 / 'null.csv')
    assert {r['statistic'] for r in null} == {'a_primary', 'b_max_25'}
    assert all(0.0 <= float(r['p_value']) <= 1.0 for r in null)


def test_cli_funding_unknown_is_excluded_and_counted(base_inputs, tmp_path):
    inp = base_inputs
    # Missing the 08:00 settlement makes the H=720 primary trade unknown.
    funding = write_funding(tmp_path / 'missing_settlement.json', [
        (date(2020, 2, 26), 16, 0.0001),
    ])
    out = tmp_path / 'out'
    res = run_cli(inp['data'], inp['extra'], funding, inp['spot'], out)
    assert (res.returncode, res.stderr) == (0, ''), res.stderr
    per_year = read_csv(out / 'per_year.csv')
    y2020 = next(r for r in per_year
                 if r['dataset'] == 'seen' and r['window'] == 'y2020')
    assert y2020['funding_known'] == '0'
    assert y2020['funding_unknown'] == '1'
    assert y2020['net_mean_bps'] == ''
    assert float(y2020['gross_mean_bps']) == pytest.approx(1000.0)
    trades = read_csv(out / 'trades.csv')
    row = next(r for r in trades
               if r['dataset'] == 'seen' and r['stop_k'] == '0')
    assert row['funding_known'] == 'False'
    assert row['funding_bps'] == '' and row['net_bps'] == ''
    assert float(row['gross_bps']) == pytest.approx(1000.0)
    gates = json.loads((out / 'gates.json').read_text(encoding='utf-8'))
    assert gates['gates']['G1']['status'] == 'FAIL'


def test_cli_spot_isolation(base_inputs, tmp_path):
    inp = base_inputs
    variant = tmp_path / 'spot_variant'
    shutil.copytree(inp['spot'], variant)
    # Remove the breakout so spot results differ completely.
    save_bars(variant, date(2019, 2, 25), flat_bars())
    out_a = tmp_path / 'out_a'
    out_b = tmp_path / 'out_b'
    a = run_cli(inp['data'], inp['extra'], inp['funding'], inp['spot'], out_a)
    assert (a.returncode, a.stderr) == (0, ''), a.stderr
    b = run_cli(inp['data'], inp['extra'], inp['funding'], variant, out_b)
    assert (b.returncode, b.stderr) == (0, ''), b.stderr

    for name in ('trades.csv', 'per_year.csv', 'grid.csv', 'stops.csv'):
        rows_a = [r for r in read_csv(out_a / name)
                  if r.get('dataset') == 'seen']
        rows_b = [r for r in read_csv(out_b / name)
                  if r.get('dataset') == 'seen']
        assert rows_a == rows_b, name
    spot_a = [r for r in read_csv(out_a / 'trades.csv')
              if r.get('dataset') == 'spot']
    spot_b = [r for r in read_csv(out_b / 'trades.csv')
              if r.get('dataset') == 'spot']
    assert spot_a and not spot_b
    gates_a = json.loads((out_a / 'gates.json').read_text(encoding='utf-8'))
    gates_b = json.loads((out_b / 'gates.json').read_text(encoding='utf-8'))
    for gate in ('G1', 'G2', 'G3', 'G4', 'G5'):
        assert gates_a['gates'][gate] == gates_b['gates'][gate]


def test_spot_primary_800_and_last_slot_with_strict_secondary(
        base_inputs, tmp_path):
    inp = base_inputs
    # Primary accepts >=800 slots AND slot 23:59 exists; strict secondary rejects.
    accepted = tmp_path / 'spot_801'
    shutil.copytree(inp['spot'], accepted)
    partial = flat_bars()
    partial[800:1439] = np.nan
    partial[1439] = [100.0, 103.0, 99.0, 102.0, 10.0]
    save_bars(accepted, date(2019, 2, 25), partial)
    out_a = tmp_path / 'out_a'
    res_a = run_cli(inp['data'], inp['extra'], inp['funding'], accepted, out_a)
    assert (res_a.returncode, res_a.stderr) == (0, ''), res_a.stderr
    gates_a = json.loads((out_a / 'gates.json').read_text(encoding='utf-8'))
    assert gates_a['spot_primary']['scored'] == 1
    assert gates_a['spot_secondary_strict']['scored'] == 0
    # Secondary never drives G6: primary scored 1 (<30) => INCONCLUSIVE gate.
    assert gates_a['gates']['G6']['status'] == 'INCONCLUSIVE'

    # >=800 slots but missing the last slot 23:59 => primary rejects the day,
    # resets daily history, and no later 55 bars exist.
    rejected = tmp_path / 'spot_no_last'
    shutil.copytree(inp['spot'], rejected)
    partial2 = flat_bars()
    partial2[1000:] = np.nan
    save_bars(rejected, date(2019, 2, 25), partial2)
    out_b = tmp_path / 'out_b'
    res_b = run_cli(inp['data'], inp['extra'], inp['funding'], rejected, out_b)
    assert (res_b.returncode, res_b.stderr) == (0, ''), res_b.stderr
    gates_b = json.loads((out_b / 'gates.json').read_text(encoding='utf-8'))
    assert gates_b['spot_primary']['scored'] == 0
    assert gates_b['spot_secondary_strict']['scored'] == 0


def _write_fake_reconciliation(directory: Path, *, pooled_gross='1000',
                               results_gross='1000'):
    directory.mkdir(parents=True, exist_ok=True)
    pooled_header = ['window', 'rule', 'side', 'horizon_minutes', 'group',
                     'scored', 'gross_mean_bps']
    with (directory / 'pooled.csv').open('w', encoding='utf-8', newline='') as fh:
        writer = csv.writer(fh, lineterminator='\n')
        writer.writerow(pooled_header)
        writer.writerow(['pooled', 'donchian_1d_lb20', 'LONG', '720', 'base',
                         '1', pooled_gross])
    results_header = ['window', 'rule', 'side', 'horizon_minutes', 'group',
                      'scored', 'gross_mean_bps']
    with (directory / 'results.csv').open('w', encoding='utf-8', newline='') as fh:
        writer = csv.writer(fh, lineterminator='\n')
        writer.writerow(results_header)
        for year in range(2020, 2027):
            scored = '1' if year == 2020 else '0'
            gross = results_gross if year == 2020 else ''
            writer.writerow([f'y{year}', 'donchian_1d_lb20', 'LONG', '720',
                             'base', scored, gross])


def test_cli_reconciliation_and_mismatch(base_inputs, tmp_path):
    inp = base_inputs
    report = tmp_path / 'report'
    _write_fake_reconciliation(report)
    good = tmp_path / 'out_good'
    ok = run_cli(inp['data'], inp['extra'], inp['funding'], inp['spot'],
                 good, reconcile=report)
    assert (ok.returncode, ok.stderr) == (0, ''), ok.stderr
    gates = json.loads((good / 'gates.json').read_text(encoding='utf-8'))
    assert gates['reconciliation']['matched'] is True

    bad_report = tmp_path / 'bad_report'
    _write_fake_reconciliation(bad_report, results_gross='999')
    bad_out = tmp_path / 'out_bad'
    bad = run_cli(inp['data'], inp['extra'], inp['funding'], inp['spot'],
                  bad_out, reconcile=bad_report)
    assert bad.returncode != 0
    assert bad.stdout == ''
    assert not bad_out.exists()

    missing_out = tmp_path / 'out_missing'
    missing = run_cli(inp['data'], inp['extra'], inp['funding'], inp['spot'],
                      missing_out, reconcile=tmp_path / 'does-not-exist')
    assert missing.returncode != 0 and missing.stdout == ''
    assert not missing_out.exists()


def test_cli_no_lookahead_after_exit(base_inputs, tmp_path):
    inp = base_inputs
    poisoned_data = build_seen_data(tmp_path / 'poisoned_data', poison=True)
    out_base = tmp_path / 'out_base'
    out_poison = tmp_path / 'out_poison'
    a = run_cli(inp['data'], inp['extra'], inp['funding'], inp['spot'], out_base)
    assert (a.returncode, a.stderr) == (0, ''), a.stderr
    b = run_cli(poisoned_data, inp['extra'], inp['funding'], inp['spot'],
                out_poison)
    assert (b.returncode, b.stderr) == (0, ''), b.stderr

    def primary_rows(path):
        return [r for r in read_csv(path / 'trades.csv')
                if r['dataset'] == 'seen' and r['rule'] == 'donchian_1d_lb20'
                and r['horizon_minutes'] == '720'
                and r['decision_day'] == '2020-02-25']
    rows_a = primary_rows(out_base)
    rows_b = primary_rows(out_poison)
    assert rows_a == rows_b and len(rows_a) == 5


def test_cli_exit2_bad_inputs_empty_stdout_no_output(base_inputs, tmp_path):
    inp = base_inputs
    out = tmp_path / 'out'
    cases = []
    # Missing data dir.
    cases.append(run_cli(tmp_path / 'nope', inp['extra'], inp['funding'],
                         inp['spot'], out))
    # File where directory is required.
    file_path = tmp_path / 'not_a_dir'
    file_path.write_text('x', encoding='utf-8')
    cases.append(run_cli(inp['data'], file_path, inp['funding'], inp['spot'], out))
    # Invalid funding JSON.
    bad_funding = tmp_path / 'bad_funding.json'
    bad_funding.write_text('{not json', encoding='utf-8')
    cases.append(run_cli(inp['data'], inp['extra'], bad_funding, inp['spot'], out))
    # Missing spot dir.
    cases.append(run_cli(inp['data'], inp['extra'], inp['funding'],
                         tmp_path / 'no_spot', out))
    # Existing output directory.
    existing = tmp_path / 'existing'
    existing.mkdir()
    cases.append(run_cli(inp['data'], inp['extra'], inp['funding'], inp['spot'],
                         existing))
    for result in cases:
        assert result.returncode == 2, (result.returncode, result.stderr)
        assert result.stdout == ''
        assert "can't open file" not in result.stderr
        assert not out.exists()
    assert existing.exists() and list(existing.iterdir()) == []

    # Missing required argparse options also exit 2 with empty stdout.
    result = subprocess.run([sys.executable, '-B', str(SCRIPT)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 2 and result.stdout == ''
