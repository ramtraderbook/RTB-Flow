"""Synthetic behavioral fixtures for Setup Lab maker LIMIT execution."""
from datetime import timedelta
import csv

import numpy as np
import pytest

from test_setup_lab import DAY, day_bars, run_cli, save_day
from test_setup_lab_liquidations import save_liquidations


def maker_book(*, offset=2., maker_timeout=5, rule='cross', maker_bps=2., taker_side=6.5,
               tp_maker=False, stop=1., target=1., timeout=2, partial=False):
    from backend_nautilus.analysis.setup_lab.simulation import ExitConfig, MakerConfig, PositionBook
    maker = MakerConfig(offset, maker_timeout, rule, maker_bps, taker_side, tp_maker)
    return PositionBook((ExitConfig(stop, target, timeout, partial),), 13., maker=maker)


def run_maker(bars, *, side=1, atr=1., reference_close=None, **kwargs):
    book = maker_book(**kwargs)
    trade = book.consume(np.array(bars, dtype=float), 1, side, atr,
                         reference_close=reference_close)[0]
    return trade, book


def test_maker_fill_cross_requires_trade_through_but_touch_accepts_equality():
    # Signal close 100. LONG raw limit = 99.98, passively rounded to 99.9.
    bars_long = [(100, 100, 100, 100), (100, 100.1, 99.9, 100),
                 (100, 100.1, 99.8, 100), (100, 100.1, 99.9, 100), (100, 100, 100, 100)]
    miss, miss_book = run_maker(bars_long, side=1, maker_timeout=1, rule='cross', timeout=2)
    assert miss is None
    assert (miss_book.missed_entries.tolist(), miss_book.filled_entries.tolist()) == ([1], [0])
    touch, touch_book = run_maker(bars_long, side=1, maker_timeout=1, rule='touch', timeout=2)
    assert touch.entry == pytest.approx(99.9)
    assert touch.reason == 'timeout'
    assert touch_book.entry_improvement_sum.tolist() == pytest.approx([10.])
    through, through_book = run_maker(bars_long, side=1, maker_timeout=2, rule='cross', timeout=2)
    assert through.entry == pytest.approx(99.9)
    assert through.exit_index == 3  # fill on bar 2, timeout one bar later
    assert through.reason == 'timeout'
    assert through_book.filled_entries.tolist() == [1]
    assert through_book.missed_entries.tolist() == [0]

    # SHORT is the mirror: raw 100.02 rounds passively up to 100.1.
    bars_short = [(100, 100, 100, 100), (100, 100.1, 99.9, 100),
                  (100, 100.2, 99.9, 100), (100, 100.1, 99.9, 100), (100, 100, 100, 100)]
    miss, _ = run_maker(bars_short, side=-1, maker_timeout=1, rule='cross', timeout=2)
    assert miss is None
    touch, touch_book = run_maker(bars_short, side=-1, maker_timeout=1, rule='touch', timeout=2)
    assert touch.entry == pytest.approx(100.1)
    assert touch_book.entry_improvement_sum.tolist() == pytest.approx([10.])
    through, _ = run_maker(bars_short, side=-1, maker_timeout=2, rule='cross', timeout=2)
    assert through.entry == pytest.approx(100.1)
    assert through.exit_index == 3


def test_maker_timeout_miss_and_fill_at_timeout_boundary():
    flat = (100, 100.2, 99.95, 100)
    bars = [(100, 100, 100, 100)] + [flat] * 6
    trade, book = run_maker(bars, side=1, maker_timeout=2, rule='cross', timeout=2)
    assert trade is None
    assert (book.missed_entries.tolist(), book.filled_entries.tolist()) == ([1], [0])
    assert book.entry_improvement_sum.tolist() == [0.]

    # The last bar inside the timeout still fills.
    bars_boundary = [(100, 100, 100, 100), flat, (100, 100.2, 99.8, 100),
                     (100, 100.2, 99.95, 100), (100, 100, 100, 100)]
    trade, book = run_maker(bars_boundary, side=1, maker_timeout=2, rule='cross', timeout=2)
    assert trade is not None and trade.entry == pytest.approx(99.9)
    assert (book.missed_entries.tolist(), book.filled_entries.tolist()) == ([0], [1])


def test_maker_stop_in_fill_bar_and_target_not_before_fill():
    bars_stop = [(100, 100, 100, 100), (100, 100.2, 98.5, 100), (100, 100, 100, 100)]
    trade, _ = run_maker(bars_stop, timeout=2)
    assert trade.entry == pytest.approx(99.9)
    assert (trade.exit_index, trade.reason, trade.ambiguous) == (1, 'stop', False)
    assert trade.gross_bps == pytest.approx((98.9 - 99.9) / 99.9 * 10_000)
    assert trade.net_bps == pytest.approx(trade.gross_bps - 8.5)

    # If the target is also reached in the fill bar, stop still wins and is ambiguous.
    bars_both = [(100, 100, 100, 100), (100, 102.5, 98.5, 100), (100, 100, 100, 100)]
    trade, _ = run_maker(bars_both, timeout=2)
    assert (trade.exit_index, trade.reason, trade.ambiguous) == (1, 'stop', True)

    # A target touched only in the fill bar cannot fill before the entry.
    bars_target_fill = [(100, 100, 100, 100), (100, 102., 99.8, 100),
                        (100, 100.2, 99.9, 100), (100, 100.2, 99.9, 100)]
    trade, _ = run_maker(bars_target_fill, timeout=2)
    assert (trade.exit_index, trade.reason) == (2, 'timeout')


def test_maker_tp_maker_cross_touch_and_leg_costs():
    # Entry at 99.9 on bar 1; target 100.9 is touched at bar 2 and crossed at bar 3.
    bars = [(100, 100, 100, 100), (100, 100.2, 99.8, 100),
            (100, 100.9, 100.0, 100.5), (100, 100.2, 100.0, 100), (100, 100.2, 100.0, 100)]
    touch, _ = run_maker(bars, timeout=3, rule='touch', tp_maker=True)
    assert (touch.exit_index, touch.reason) == (2, 'target')
    assert touch.gross_bps == pytest.approx((100.9 - 99.9) / 99.9 * 10_000)
    assert touch.net_bps == pytest.approx(touch.gross_bps - 4.)

    cross, _ = run_maker(bars, timeout=3, rule='cross', tp_maker=True)
    assert (cross.exit_index, cross.reason) == (3, 'timeout')
    assert cross.net_bps == pytest.approx(cross.gross_bps - 8.5)

    crossed = list(bars)
    crossed[2] = (100, 100.95, 100.0, 100.5)
    cross, _ = run_maker(crossed, timeout=3, rule='cross', tp_maker=True)
    assert (cross.exit_index, cross.reason) == (2, 'target')
    assert cross.net_bps == pytest.approx(cross.gross_bps - 4.)

    # Without --tp-maker the target remains a touch exit with taker cost.
    taker_tp, _ = run_maker(bars, timeout=3, rule='cross', tp_maker=False)
    assert (taker_tp.exit_index, taker_tp.reason) == (2, 'target')
    assert taker_tp.net_bps == pytest.approx(taker_tp.gross_bps - 8.5)


def test_maker_partial_tp_maker_costs():
    bars = [(100, 100, 100, 100), (100, 100.2, 99.8, 100),
            (100, 101.0, 100.0, 100.5), (100, 102.1, 100.5, 102.0),
            (100, 100.2, 100.0, 100)]
    trade, _ = run_maker(bars, timeout=4, target=2., partial=True, rule='touch', tp_maker=True)
    assert (trade.exit_index, trade.reason, trade.partial) == (3, 'target', True)
    # .5 * 1R partial + .5 * 2R final = 1.5 price units above the 99.9 entry.
    assert trade.gross_bps == pytest.approx(1.5 / 99.9 * 10_000)
    # Entry maker 2 + half TP1 maker 1 + half final TP2 maker 1 = 4 bps.
    assert trade.net_bps == pytest.approx(trade.gross_bps - 4.)


@pytest.mark.parametrize('rule', ['cross', 'touch'])
def test_maker_long_short_symmetry(rule):
    long_bars = [(100, 100, 100, 100), (100, 100.2, 99.9, 100),
                 (100, 100.2, 99.8, 100), (100, 100.1, 99.9, 100),
                 (100, 100.1, 99.9, 100)]
    short_bars = [(200 - o, 200 - l, 200 - h, 200 - c)
                  for o, h, l, c in long_bars]
    long_trade, _ = run_maker(long_bars, side=1, timeout=3, rule=rule)
    short_trade, _ = run_maker(short_bars, side=-1, timeout=3, rule=rule)
    assert long_trade.entry + short_trade.entry == pytest.approx(200.)
    assert (long_trade.exit_index, long_trade.reason) == (short_trade.exit_index, short_trade.reason)
    assert long_trade.reason == 'timeout'
    assert long_trade.net_bps == pytest.approx((100 - long_trade.entry) / long_trade.entry * 10_000 - 8.5)
    assert short_trade.net_bps == pytest.approx((short_trade.entry - 100) / short_trade.entry * 10_000 - 8.5)


def save_breakout_fixture(root, *, fill):
    save_day(root, DAY - timedelta(days=1), day_bars())
    bars = day_bars()
    bars[4, 1:4] = [102., 99., 102.]
    if fill:
        bars[5, :4] = [102., 102.3, 101.8, 102.]
        bars[6:, :4] = [101.9, 101.95, 101.85, 101.9]
    else:
        bars[5:, :4] = [104., 108., 103.5, 107.]
    save_day(root, DAY, bars)
    save_day(root, DAY + timedelta(days=1), day_bars())


def _rows(path):
    with path.open() as fh:
        return list(csv.DictReader(fh))


def test_cli_maker_report_costs_fill_rate_and_taker_default_bytes(tmp_path):
    data = tmp_path / 'input'
    save_breakout_fixture(data, fill=True)
    default_out, taker_out = tmp_path / 'default', tmp_path / 'taker'
    default = run_cli(data, default_out, '--setups', 'prior_breakout')
    explicit = run_cli(data, taker_out, '--setups', 'prior_breakout', '--entry-model', 'taker',
                       '--maker-offset-bps', '9', '--maker-timeout-minutes', '11',
                       '--maker-fill-rule', 'touch', '--maker-bps', '3', '--tp-maker')
    assert [(r.returncode, r.stderr) for r in (default, explicit)] == [(0, ''), (0, '')]
    assert default.stdout.replace(str(default_out), '<out>') == explicit.stdout.replace(str(taker_out), '<out>')
    for name in ('SUMMARY.md', 'trades_summary.csv'):
        assert (default_out / name).read_bytes() == (taker_out / name).read_bytes()

    outputs = []
    for name in ('maker_a', 'maker_b'):
        out = tmp_path / name
        result = run_cli(data, out, '--setups', 'prior_breakout', '--entry-model', 'maker')
        assert (result.returncode, result.stderr) == (0, '')
        outputs.append(out)
    for name in ('SUMMARY.md', 'trades_summary.csv'):
        assert (outputs[0] / name).read_bytes() == (outputs[1] / name).read_bytes()

    rows = _rows(outputs[0] / 'trades_summary.csv')
    fields = set(rows[0])
    assert {'entry_model', 'maker_offset_bps', 'maker_timeout_minutes', 'maker_fill_rule',
            'maker_bps', 'tp_maker', 'design_missed_entries', 'design_filled_entries',
            'design_fill_rate', 'design_mean_entry_improvement_bps', 'holdout_missed_entries',
            'holdout_filled_entries', 'holdout_fill_rate',
            'holdout_mean_entry_improvement_bps'} <= fields
    row = next(r for r in rows if (r['side'], r['tf_minutes'], r['stop_atr'], r['target_r'],
                                   r['timeout_minutes'], r['partial'])
               == ('LONG', '5', '1.0', '1.0', '60', 'False'))
    assert (row['entry_model'], row['maker_offset_bps'], row['maker_timeout_minutes'],
            row['maker_fill_rule'], row['maker_bps'], row['tp_maker']) == (
               'maker', '2.0', '5', 'cross', '2.0', 'False')
    assert (row['design_n'], row['design_missed_entries'], row['design_filled_entries'],
            row['design_fill_rate']) == ('1', '0', '1', '1.0')
    assert float(row['design_mean_gross_bps']) == pytest.approx(0.)
    assert float(row['design_mean_net_bps']) == pytest.approx(-8.5)
    assert float(row['design_mean_entry_improvement_bps']) == pytest.approx((102. - 101.9) / 102. * 10_000)

    summary = (outputs[0] / 'SUMMARY.md').read_text(encoding='utf-8')
    assert '## Maker entry model' in summary
    assert '- Entry model: maker' in summary
    assert '- maker_offset_bps: 2' in summary
    assert '- maker_timeout_minutes: 5' in summary
    assert '- maker_fill_rule: cross' in summary
    assert '- maker_bps: 2' in summary
    assert '- tp_maker: False' in summary
    assert 'Overall missed entries' in summary
    assert 'Design missed entries' in summary
    assert 'Design fill rate' in summary
    assert 'Design entry improvement bps' in summary


def test_cli_maker_missed_entries_and_parameter_columns(tmp_path):
    data = tmp_path / 'input'
    save_breakout_fixture(data, fill=False)
    out = tmp_path / 'maker_miss'
    result = run_cli(data, out, '--setups', 'prior_breakout', '--entry-model', 'maker',
                     '--maker-offset-bps', '5', '--maker-timeout-minutes', '3',
                     '--maker-fill-rule', 'touch', '--maker-bps', '3', '--tp-maker')
    assert (result.returncode, result.stderr) == (0, '')
    rows = _rows(out / 'trades_summary.csv')
    row = next(r for r in rows if (r['side'], r['tf_minutes'], r['stop_atr'], r['target_r'],
                                   r['timeout_minutes'], r['partial'])
               == ('LONG', '5', '1.0', '1.0', '60', 'False'))
    assert (row['entry_model'], row['maker_offset_bps'], row['maker_timeout_minutes'],
            row['maker_fill_rule'], row['maker_bps'], row['tp_maker']) == (
               'maker', '5.0', '3', 'touch', '3.0', 'True')
    assert (row['design_n'], row['design_missed_entries'], row['design_filled_entries'],
            row['design_fill_rate'], row['design_mean_entry_improvement_bps']) == ('0', '1', '0', '0.0', '')
    summary = (out / 'SUMMARY.md').read_text(encoding='utf-8')
    assert '- maker_offset_bps: 5' in summary
    assert '- maker_timeout_minutes: 3' in summary
    assert '- maker_fill_rule: touch' in summary
    assert '- maker_bps: 3' in summary
    assert '- tp_maker: True' in summary


def test_cli_liquidation_context_taker_default_and_maker_determinism(tmp_path):
    data = tmp_path / 'input'
    holdout = DAY + timedelta(days=1)
    for day in (DAY - timedelta(days=1), DAY):
        save_day(data, day, day_bars())
    holdout_bars = day_bars()
    for i in range(114, 122):
        px = 100. - (i - 114) * 1.2
        holdout_bars[i, :4] = [px + .1, px + .2, px - .2, px]
    save_day(data, holdout, holdout_bars)
    save_liquidations(data, DAY, [(i * 60_000, (i + 1) * multiplier, side)
                                  for i in range(1440)
                                  for multiplier, side in ((1., 'SELL'), (2., 'BUY'))])
    save_liquidations(data, holdout, [(120 * 60_000, 1e5, 'SELL')])
    common = ['--setups', 'liquidation_context', '--bootstrap-resamples', '2']

    taker_a, taker_b = tmp_path / 'taker_a', tmp_path / 'taker_b'
    first = run_cli(data, taker_a, *common)
    second = run_cli(data, taker_b, *common, '--entry-model', 'taker',
                     '--maker-offset-bps', '7', '--maker-fill-rule', 'touch', '--tp-maker')
    assert [(r.returncode, r.stderr) for r in (first, second)] == [(0, ''), (0, '')]
    for name in ('SUMMARY.md', 'trades_summary.csv'):
        assert (taker_a / name).read_bytes() == (taker_b / name).read_bytes()

    maker_a, maker_b = tmp_path / 'maker_a', tmp_path / 'maker_b'
    for out in (maker_a, maker_b):
        result = run_cli(data, out, *common, '--entry-model', 'maker')
        assert (result.returncode, result.stderr) == (0, '')
    for name in ('SUMMARY.md', 'trades_summary.csv'):
        assert (maker_a / name).read_bytes() == (maker_b / name).read_bytes()
    fields = set(_rows(maker_a / 'trades_summary.csv')[0])
    assert 'design_missed_entries' in fields and 'entry_model' in fields
    summary = (maker_a / 'SUMMARY.md').read_text(encoding='utf-8')
    assert '## Maker entry model' in summary


def test_cli_rejects_invalid_maker_parameters(tmp_path):
    data = tmp_path / 'input'
    save_breakout_fixture(data, fill=False)
    cases = [
        (['--maker-offset-bps', '-1'], b'invalid --maker-offset-bps'),
        (['--maker-bps', 'nan'], b'invalid --maker-bps'),
        (['--maker-timeout-minutes', '0'], b'invalid --maker-timeout-minutes'),
        (['--entry-model', 'twap'], b'--entry-model'),
        (['--maker-fill-rule', 'mid'], b'--maker-fill-rule'),
    ]
    for i, (flags, message) in enumerate(cases):
        result = run_cli(data, tmp_path / f'out{i}', '--setups', 'prior_breakout', *flags)
        assert result.returncode == 2
        assert message in result.stderr.encode()
