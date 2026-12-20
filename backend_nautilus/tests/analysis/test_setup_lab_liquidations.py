"""Synthetic forceOrder tape and public Setup Lab report checks."""
from datetime import timedelta
import csv
import hashlib

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from test_setup_lab import DAY, MS, day_bars, run_cli, save_day


def save_liquidations(root, day, events):
    start = int(np.datetime64(day, 'ms').astype('int64'))
    path = root / 'btcusdt' / 'liquidations' / f'{day}.parquet'
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({
        'timestamp': pa.array([start + ms for ms, _, _ in events], type=pa.int64()),
        'price': pa.array([100.] * len(events), type=pa.float64()),
        'quantity': pa.array([q for _, q, _ in events], type=pa.float64()),
        'side': pa.array([side for _, _, side in events], type=pa.string()),
    }), path)
    return path


def test_rolling_close_boundary_and_unknown_days(tmp_path):
    from backend_nautilus.analysis.setup_lab.liquidations import rolling_notionals
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    following = DAY + timedelta(days=1)
    missing = following + timedelta(days=1)
    save_liquidations(tmp_path, DAY, [(5*MS-1, 2., 'SELL'), (5*MS, 3., 'BUY'),
                                      (1440*MS-1, 7., 'SELL')])
    save_liquidations(tmp_path, following, [])
    source = MarketSource(tmp_path)
    day = source.liquidations(DAY)
    empty = source.liquidations(following)
    unknown = source.liquidations(missing)
    assert unknown is None
    rolling = rolling_notionals(None, day)
    for tf in (5, 15, 60):
        assert np.isnan(rolling[tf][:tf-1]).all()
        assert np.isnan(rolling_notionals(day, unknown)[tf]).all()
        assert np.isnan(rolling_notionals(unknown, empty)[tf][:tf-1]).all()
        assert (rolling_notionals(day, empty)[tf][0] == [700., 0.]).all()
        assert (rolling_notionals(day, empty)[tf][tf-1] == [0., 0.]).all()
    assert rolling[5][4:6].tolist() == [[200., 0.], [200., 300.]]
    assert rolling[5][9:11].tolist() == [[0., 300.], [0., 0.]]


def test_cli_liquidations_freeze_design_and_trade_both_hypotheses(tmp_path):
    data = tmp_path / 'input'
    holdout = DAY + timedelta(days=1)
    for day in (DAY - timedelta(days=1), DAY, holdout):
        bars = day_bars()
        if day == holdout:
            # Both hypotheses hit stop and target on the next bar; use distinct
            # entry opens to distinguish the SELL and non-aligned BUY fills.
            bars[120, :4] = [104., 109., 99., 104.]
            bars[181, :4] = [107., 112., 102., 107.]
        save_day(data, day, bars)
    save_liquidations(data, DAY, [(i*MS, (i+1)*multiplier, side) for i in range(1440)
                                  for multiplier, side in ((1., 'SELL'), (2., 'BUY'))])
    save_liquidations(data, holdout, [(120*MS-1, 1e5, 'SELL'), (120*MS, 1e5, 'SELL'),
                                     (128*MS, 1e5, 'SELL'), (180*MS, 1e5, 'BUY')])
    for run in ('first', 'repeat'):
        output = tmp_path / run
        result = run_cli(data, output, '--setups', 'liquidation_cascade',
                         '--design-from', str(DAY-timedelta(days=1)),
                         '--holdout-to', str(holdout+timedelta(days=1)), '--bootstrap-resamples', '10')
        assert (result.returncode, result.stdout, result.stderr) == (
            0, f'family_size: 2592\nsurvivors: 0\ncsv: {output / "trades_summary.csv"}\n'
               f'summary: {output / "SUMMARY.md"}\n', '')
    for name in ('SUMMARY.md', 'trades_summary.csv'):
        assert (tmp_path/'first'/name).read_bytes() == (tmp_path/'repeat'/name).read_bytes()
    summary = (tmp_path/'first'/'SUMMARY.md').read_text(encoding='utf-8')
    assert 'Liquidation context' not in summary
    assert 'liquidation_context' not in summary
    assert summary.count('liquidation files: 1/2 UTC days (1 missing)') == 2
    assert f'liquidation missing UTC days: {DAY-timedelta(days=1)}' in summary
    assert f'liquidation missing UTC days: {holdout+timedelta(days=1)}' in summary
    assert '| 5 | SELL | 1436 | 683125 |' in summary
    assert '| 5 | BUY | 1436 | 1366250 |' in summary
    with (tmp_path/'first'/'trades_summary.csv').open() as fh:
        rows = [r for r in csv.DictReader(fh)
                if (r['tf_minutes'], r['stop_atr'], r['target_r'], r['timeout_minutes'], r['partial'])
                == ('5', '1.0', '1.0', '60', 'False') and r['setup'].endswith('_p95')]
    assert len(rows) == 4
    for row in rows:
        sell = (row['side'] == 'LONG') == (row['setup'] == 'fade_p95')
        atr = 2. if sell else 2. + 8./14 * (13./14)**11
        assert (row['holdout_n'], row['holdout_exit_stop'], row['holdout_ambiguous'],
                row['holdout_skipped_overlap']) == ('1', '1', '1', '0')
        assert float(row['holdout_mean_net_bps']) == pytest.approx(-atr * 10000/(104 if sell else 107) - 13)


def test_existing_family_ignores_liquidation_input(tmp_path):
    data = tmp_path / 'input'
    save_day(data, DAY-timedelta(days=1), day_bars())
    bars = day_bars()
    bars[4, 1:4] = [102., 99., 102.]
    bars[5, :4] = [104., 108., 104., 107.]
    save_day(data, DAY, bars)
    save_day(data, DAY+timedelta(days=1), day_bars())
    path = data / 'btcusdt' / 'liquidations' / f'{DAY}.parquet'
    path.parent.mkdir()
    path.write_bytes(b'Not parquet; must not be read')
    out = tmp_path / 'existing'
    result = run_cli(data, out, '--setups', 'prior_breakout')
    assert (result.returncode, result.stdout, result.stderr) == (
        0, f'family_size: 432\nsurvivors: 0\ncsv: {out / "trades_summary.csv"}\n'
           f'summary: {out / "SUMMARY.md"}\n', '')
    for name in ('SUMMARY.md', 'trades_summary.csv'):
        print(f'{name} sha256={hashlib.sha256((out/name).read_bytes()).hexdigest()}')
