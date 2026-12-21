"""Synthetic 1m behavioral fixtures for the public research lab."""
from datetime import date
import csv
import json
from datetime import timedelta
from pathlib import Path
import subprocess
import sys

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest


ROOT = Path(__file__).resolve().parents[3]
DAY = date(2026, 1, 2)
MS = 60_000


def tape(*bars):
    return np.array(bars, dtype=float)


def day_bars():
    return np.tile([100., 101., 99., 100., 1.], (1440, 1))


def save_day(root, day, bars):
    path = root / 'btcusdt' / 'klines_1m' / f'{day}.parquet'
    path.parent.mkdir(parents=True, exist_ok=True)
    t = day.toordinal() - date(1970, 1, 1).toordinal()
    stamp = (t * 1440 + np.arange(len(bars))) * MS
    values = dict(zip(('open', 'high', 'low', 'close', 'volume'), bars.T))
    pq.write_table(pa.table(dict(open_time=stamp, close_time=stamp+MS-1,
                                 quote_volume=bars[:, -1]*bars[:, 3], **values)), path)


def simulate(bars, *, side=1, atr=2., stop=1., target=2., timeout=3, partial=False):
    from backend_nautilus.analysis.setup_lab.simulation import ExitConfig, simulate_trade
    return simulate_trade(tape(*bars), 1, side, atr, ExitConfig(stop, target, timeout, partial))


def test_enters_next_open_and_charges_round_trip_cost():
    trade = simulate([(90, 150, 70, 90), (100, 103, 99, 103), (103, 104, 103, 104)])
    assert (trade.entry, trade.exit_index, trade.reason, trade.ambiguous) == (100, 2, 'target', False)
    assert (trade.gross_bps, trade.net_bps) == pytest.approx((400, 387))
    assert (trade.mfe_r, trade.mae_r) == pytest.approx((2, .5))


@pytest.mark.parametrize('side', [1, -1])
def test_same_bar_stop_first(side):
    trade = simulate([(100, 100, 100, 100), (100, 105, 95, 100)], side=side)
    assert (trade.exit_index, trade.reason, trade.ambiguous) == (1, 'stop', True)
    assert (trade.gross_bps, trade.net_bps, trade.mfe_r, trade.mae_r) == pytest.approx((-200, -213, 0, 1))


def test_atr_stop_and_target_scale():
    bars = [(100, 100, 100, 100), (100, 102, 99, 101), (101, 105, 100, 104)]
    small = simulate(bars, atr=1)
    large = simulate(bars, atr=2)
    assert (small.exit_index, small.reason, small.gross_bps) == (1, 'stop', -100)
    assert (large.exit_index, large.reason, large.gross_bps) == (2, 'target', 400)


def test_partial_then_breakeven_and_timeout():
    bars = [(100,100,100,100), (100,101,99,101), (101,102,101,102), (102,105,99,104)]
    trade = simulate(bars, partial=True)
    assert (trade.reason, trade.exit_index, trade.ambiguous, trade.partial) == ('breakeven', 3, True, True)
    assert (trade.gross_bps, trade.net_bps) == pytest.approx((100, 87))
    timed = simulate(bars, target=3, timeout=2)
    assert (timed.reason, timed.exit_index, timed.gross_bps, timed.net_bps) == ('timeout', 2, 200, 187)
    assert simulate(bars, target=3, timeout=4) is None  # right-censored, not an early timeout


def test_deoverlap_resumes_on_next_minute_and_censors_gap():
    from backend_nautilus.analysis.setup_lab.simulation import ExitConfig, PositionBook
    bars = tape((100,101,99,100), (100,101,99,100), (100,101,99,100),
                (100,104,99,103), (np.nan,)*4)
    book = PositionBook((ExitConfig(1,2,2,False),))
    trades = [book.consume(bars, i, 1, 2)[0] for i in [0,1,2,3,4]]
    assert [(item.reason if item else None) for item in trades] == ['timeout', None, 'target', None, None]
    assert book.missing_entries.tolist() == [1]
    assert book.overlapping.tolist() == [2]


def test_causality_and_true_range_on_signal_timeframe(tmp_path):
    from backend_nautilus.analysis.setup_lab.features import iter_features
    from backend_nautilus.analysis.setup_lab.source import MarketSource
    previous = date(2026, 1, 1)
    save_day(tmp_path, previous, day_bars())
    bars = day_bars()
    bars[73] = [100, 103, 99, 100, 1]
    save_day(tmp_path, DAY, bars)
    def frames():
        return [f for f in iter_features(MarketSource(tmp_path), DAY, DAY) if f.tf == 5]
    before = frames()[14]
    assert before.minute == 75
    assert before.atr == pytest.approx((2*13+4)/14)
    assert before.high == 103
    assert before.close == 100
    bars[75:] *= [2, 2, 2, 2, 1]
    save_day(tmp_path, DAY, bars)
    after = frames()[14]
    assert (after.minute, after.atr, after.high, after.close, after.vwap) == (
        before.minute, before.atr, before.high, before.close, before.vwap)


def test_design_thresholds_frozen_before_holdout(tmp_path):
    from backend_nautilus.analysis.setup_lab.features import iter_features
    from backend_nautilus.analysis.setup_lab.setups import fit_thresholds, signals
    from backend_nautilus.analysis.setup_lab.source import MarketSource
    holdout = date(2026, 1, 3)
    for day, shift in [(DAY, 0), (holdout, 1000)]:
        save_day(tmp_path, day, day_bars())
        path = tmp_path / 'btcusdt' / 'net_positions' / f'{day}.parquet'
        path.parent.mkdir(parents=True, exist_ok=True)
        axis = ((day-date(1970,1,1)).days*1440+np.arange(0,1440,5))*MS
        ratios = np.arange(1.,289.) + shift
        pq.write_table(pa.table(dict(timestamp=axis, longAccount=ratios/(ratios+1),
                                     shortAccount=1/(ratios+1), longShortRatio=ratios)), path)
    src = MarketSource(tmp_path)
    thresholds = fit_thresholds(iter_features(src, DAY, DAY))
    assert thresholds.ratio[5] == pytest.approx((29.7,259.3))
    matches = [key.side for f in iter_features(src,holdout,holdout) if f.tf==5 and f.minute==5
               for key, _ in signals(f, thresholds, {'ratio_extreme'})]
    assert matches == [-1]


def test_bh_full_family_and_survivor_boundaries():
    from backend_nautilus.analysis.setup_lab.statistics import adjust_pvalues, is_survivor
    assert adjust_pvalues([.009, .02, .03, 1.]) == pytest.approx([.036, .04, .04, 1.])
    assert adjust_pvalues([.009, .02, .03, 1., 1., 1.])[0] > .05
    evidence = dict(q=.05, bh_q=.05, design_mean=3., design_low=.001,
                    holdout_n=31, holdout_mean=.001, holdout_pf=1.10001, min_n=61)
    assert is_survivor(**evidence)
    for key, bad in [('q', .05001), ('design_mean', 0), ('design_low', 0),
                     ('holdout_n', 30), ('holdout_mean', 0), ('holdout_pf', 1.1)]:
        assert not is_survivor(**(evidence | {key: bad}))
    assert not is_survivor(**(evidence | {'min_n': 10, 'holdout_n': 29}))


def run_cli(root, out, *flags):
    return subprocess.run([sys.executable, '-B', str(ROOT/'scripts/research/setup_lab.py'),
                           '--data-dir', str(root), '--out', str(out), '--design-from', '2026-01-02',
                           '--design-to','2026-01-02','--holdout-from','2026-01-03',
                           '--holdout-to','2026-01-03','--min-free-ram-gb','0', *flags],
                          capture_output=True, text=True, timeout=90)


def test_cli_deterministic_grid_coverage_and_no_trade_rows(tmp_path):
    data = tmp_path / 'input'
    save_day(data, DAY, day_bars())
    for name in ['a', 'b']:
        result = run_cli(data, tmp_path/name, '--setups', 'prior_breakout')
        assert (result.returncode, result.stderr) == (0, '')
        assert 'family_size: 432\n' in result.stdout
    for fname in ['SUMMARY.md','trades_summary.csv']:
        assert (tmp_path/'a'/fname).read_bytes() == (tmp_path/'b'/fname).read_bytes()
    rows = list(csv.DictReader((tmp_path/'a'/'trades_summary.csv').open()))
    assert len(rows) == 432
    assert {row['design_p'] for row in rows} == {'1.0'}
    assert {row['survivor'] for row in rows} == {'False'}
    assert 'klines: 0/1440 minutes' in (tmp_path/'a'/'SUMMARY.md').read_text()


def test_cli_ram_abort_leaves_no_outputs(tmp_path):
    result = run_cli(tmp_path/'input', tmp_path/'out', '--min-free-ram-gb', '1000000')
    assert (result.returncode, result.stdout) == (3, '')
    assert result.stderr.startswith('setup_lab: available system RAM ')
    assert result.stderr.endswith('below the minimum 1e+06 GiB; scan aborted\n')
    assert list(tmp_path.iterdir()) == []


def test_day_block_same_day_fill_stays_on_entry_day(monkeypatch):
    from dataclasses import replace
    from backend_nautilus.analysis.setup_lab import engine
    from backend_nautilus.analysis.setup_lab.liquidations import CascadeThreshold
    from backend_nautilus.analysis.setup_lab.source import MarketDay

    first = date(2026, 3, 2)

    class Tape:
        funding = {}

        def day(self, day):
            candles = np.tile([60000., 60001., 59999., 60000., 2.], (1440, 1))
            candles[601, 2] = 59980.
            unknown = np.full(288, np.nan)
            return MarketDay(candles, np.full(1440, 120000.), unknown, unknown, 0)

        def liquidations(self, day):
            flows = np.zeros((1440, 2))
            if day == first:
                flows[600, engine.LIQUIDATION_SIDES.index('SELL')] = 100000.
            return flows

    stamped = []
    original_record = engine.TradeStats.record

    def record(self, day, trade):
        stamped.append(day)
        return original_record(self, day, trade)

    monkeypatch.setattr(engine.TradeStats, 'record', record)
    selected = {'liquidation_cascade'}
    thresholds = replace(engine.fit_thresholds(()),
                         cascades={(5, 'SELL'): CascadeThreshold(100, (5000.,)*3)})
    for entry_model in ('taker', 'maker'):
        stamped.clear()
        stamp = first + timedelta(days=1 if entry_model == 'maker' else 2)
        config = engine.Config((first, stamp), (stamp + timedelta(days=1),)*2,
                               selected, entry_model=entry_model, resamples=16)
        engine._window(Tape(), config, config.design, tuple(engine.keys(selected)),
                       thresholds, lambda: None, engine._maker_config(config))
        assert stamped and set(stamped) == {0}, (entry_model, len(stamped), set(stamped))


def test_cli_scores_prior_breakout_from_next_minute_and_freezes_output(tmp_path):
    data = tmp_path/'input'
    save_day(data, DAY-timedelta(days=1), day_bars())
    for i in range(2):
        bars = day_bars() + [i*3, i*3, i*3, i*3, 0]
        bars[4, 1:4] = [102+i*3, 99+i*3, 102+i*3]
        bars[5, :4] = [104+i*3, 108+i*3, 104+i*3, 107+i*3]
        # Today's breakout is relative to the preceding day's *entire* range.
        save_day(data, DAY+timedelta(days=i), bars)
    results = [run_cli(data, tmp_path/name, '--setups', 'prior_breakout') for name in ('a','b')]
    assert [(r.returncode, r.stderr) for r in results] == [(0,''),(0,'')]
    for name in ('trades_summary.csv','SUMMARY.md'):
        assert (tmp_path/'a'/name).read_bytes() == (tmp_path/'b'/name).read_bytes()
    with (tmp_path/'a'/'trades_summary.csv').open() as fh:
        row = next(r for r in csv.DictReader(fh)
                   if (r['side'], r['tf_minutes'], r['stop_atr'], r['target_r'],
                       r['timeout_minutes'], r['partial']) == ('LONG','5','1.0','1.0','60','False'))
    assert (row['design_n'], row['design_exit_target'], row['design_ambiguous']) == ('1','1','0')
    assert float(row['design_mean_net_bps']) == pytest.approx((2+1/14)*10000/104-13)


def test_funding_known_at_close_and_prior_day_value_area_target(tmp_path):
    from backend_nautilus.analysis.setup_lab.features import iter_features
    from backend_nautilus.analysis.setup_lab.setups import Thresholds, signals
    from backend_nautilus.analysis.setup_lab.source import MarketSource, start_ms
    previous = DAY-timedelta(days=1)
    save_day(tmp_path, previous, day_bars())
    today = day_bars()
    today[0, :4] = [140,141,100,101]
    save_day(tmp_path, DAY, today)
    path = tmp_path/'btcusdt'/'funding_rate'/'funding_rates.json'
    path.parent.mkdir()
    start = start_ms(DAY)
    path.write_text(json.dumps({'schema_version':'1.0', 'rows': [[start, -.001],[start+480*MS,.001]]}))
    frames = {f.minute: f for f in iter_features(MarketSource(tmp_path), DAY, DAY) if f.tf == 5}
    fit = Thresholds({}, {}, {}, (-.0005,.0005))
    value = list(signals(frames[5], fit, {'value_area'}))
    assert [(k.side, target) for k,target in value] == [(-1,100.)]
    before = list(signals(frames[480], fit, {'funding_extreme'}))
    after = list(signals(frames[485], fit, {'funding_extreme'}))
    assert [(k.variant, k.side) for k,_ in before+after] == [('pre',1),('post',-1)]


def test_resource_abort_during_staging_does_not_publish(tmp_path, monkeypatch, capsys):
    from backend_nautilus.analysis.edge_scan import safety
    from backend_nautilus.analysis.setup_lab.cli import cli_main
    data = tmp_path/'input'
    save_day(data, DAY, day_bars())
    staged_csv = lambda: any(tmp_path.glob('.setup-lab-*/report/trades_summary.csv'))
    monkeypatch.setattr(safety, 'available_ram_bytes', lambda: 0 if staged_csv() else 2**31)
    out = tmp_path/'out'
    assert cli_main(['--data-dir',str(data),'--out',str(out),'--min-free-ram-gb','1',
                     '--design-from','2026-01-02','--design-to','2026-01-02',
                     '--holdout-from','2026-01-03','--holdout-to','2026-01-03',
                     '--setups','prior_breakout']) == 3
    got = capsys.readouterr()
    assert (got.out, got.err) == ('', 'setup_lab: available system RAM 0.00 GiB is below the minimum 1 GiB; scan aborted\n')
    assert list(tmp_path.iterdir()) == [data]
