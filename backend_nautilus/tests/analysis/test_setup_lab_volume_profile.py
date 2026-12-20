"""Synthetic fixtures for the causal Volume Profile research family."""
from collections import Counter
from dataclasses import replace
from datetime import timedelta
import math
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from test_setup_lab import DAY, MS, run_cli


def flat(price, volume=10., n=1440):
    bars = np.empty((n, 5), dtype=float)
    bars[:, :4] = price
    bars[:, 4] = volume
    return bars


def save_vp_day(root, day, bars, *, taker_buy=None):
    bars = np.asarray(bars, dtype=float)
    path = root / 'btcusdt' / 'klines_1m' / f'{day}.parquet'
    path.parent.mkdir(parents=True, exist_ok=True)
    t = day.toordinal() - DAY.toordinal()
    # Match the epoch used by Setup Lab's source loader.
    from datetime import date
    t = day.toordinal() - date(1970, 1, 1).toordinal()
    stamp = (t * 1440 + np.arange(len(bars))) * MS
    table = dict(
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
        table['taker_buy_volume'] = np.asarray(taker_buy, dtype=float)
    pq.write_table(pa.table(table), path)


def same(a, b):
    if isinstance(a, float) and isinstance(b, float):
        return (math.isnan(a) and math.isnan(b)) or a == b
    if isinstance(a, tuple) and isinstance(b, tuple):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


def baseline_frame(tmp_path):
    from backend_nautilus.analysis.setup_lab.features import iter_features
    from backend_nautilus.analysis.setup_lab.source import MarketSource
    save_vp_day(tmp_path, DAY - timedelta(days=1), flat(105., 10.))
    save_vp_day(tmp_path, DAY, flat(105., 10.), taker_buy=np.full(1440, 7.))
    return next(f for f in iter_features(MarketSource(tmp_path), DAY, DAY, vp_levels=True)
                if f.tf == 5 and f.minute == 15)


def isolated(frame, **changes):
    base = dict(
        prior_vah=math.nan, prior_val=math.nan, prior_vpoc=math.nan,
        dev_vah=math.nan, dev_val=math.nan, dev_vpoc=math.nan,
        naked_vpocs=(), day_vwap=math.nan, bar_delta=math.nan,
        bar_rel_volume=math.nan, cvd_div_long=math.nan, cvd_div_short=math.nan,
        recent_closes=(), bar_open=105., high=106., low=104., close=105.,
        atr=2., prev_close=105.,
    )
    base.update(changes)
    return replace(frame, **base)


def emitted(frame, missing=None):
    from backend_nautilus.analysis.setup_lab.setups import Thresholds, signals
    fit = Thresholds({}, {}, {}, (math.nan, math.nan))
    return [(key.variant, key.side, cap) for key, cap in
            signals(frame, fit, {'vp_levels'}, missing)]


def test_profile_levels_bucket_and_developing_causality(tmp_path):
    from backend_nautilus.analysis.setup_lab.features import iter_features
    from backend_nautilus.analysis.setup_lab.source import MarketSource
    from backend_nautilus.analysis.setup_lab.volume_profile import BUCKET_WIDTH, profile_levels
    assert BUCKET_WIDTH == 10.0
    data = np.vstack([
        np.tile([105., 105., 105., 105., 1.], (10, 1)),
        np.tile([115., 115., 115., 115., 1.], (4, 1)),
        np.tile([125., 125., 125., 125., 1.], (3, 1)),
    ])
    assert profile_levels(data) == pytest.approx((120., 100., 105.))

    prev = DAY - timedelta(days=1)
    save_vp_day(tmp_path, prev, flat(105., 10.))
    today = flat(105., 10.)
    today[5:, :4] = 305.
    save_vp_day(tmp_path, DAY, today, taker_buy=np.full(1440, 7.))

    fields = ('prior_vah', 'prior_val', 'prior_vpoc', 'dev_vah', 'dev_val',
              'dev_vpoc', 'naked_vpocs', 'day_vwap', 'bar_delta', 'bar_rel_volume',
              'cvd_div_long', 'cvd_div_short', 'recent_closes', 'bar_open')

    def snapshot():
        src = MarketSource(tmp_path)
        frame = next(f for f in iter_features(src, DAY, DAY, vp_levels=True)
                     if f.tf == 5 and f.minute == 5)
        return frame, tuple(getattr(frame, name) for name in fields)

    before, values_before = snapshot()
    assert (before.prior_vah, before.prior_val, before.prior_vpoc) == pytest.approx((110., 100., 105.))
    assert (before.dev_vah, before.dev_val, before.dev_vpoc) == pytest.approx((110., 100., 105.))
    assert before.day_vwap == pytest.approx(105.)
    assert before.bar_delta == pytest.approx(20.)
    assert math.isnan(before.bar_rel_volume)
    assert before.naked_vpocs == (105.,)
    assert before.recent_closes == ()

    mutated = flat(105., 10.)
    mutated[5:, :4] = 505.
    mutated_taker = np.full(1440, 7.)
    mutated_taker[5:] = 1.
    save_vp_day(tmp_path, DAY, mutated, taker_buy=mutated_taker)
    _, values_after = snapshot()
    assert all(same(a, b) for a, b in zip(values_before, values_after))


def test_naked_vpoc_bookkeeping_previous_five_days(tmp_path):
    from backend_nautilus.analysis.setup_lab.features import iter_features
    from backend_nautilus.analysis.setup_lab.source import MarketSource
    centers = {5: 105., 4: 205., 3: 305., 2: 405., 1: 505.}
    for offset, center in centers.items():
        day = DAY - timedelta(days=offset)
        bars = flat(center, 10.)
        if offset == 1:
            bars[0, :4] = 405.  # touches day-2 VPOC inside day-1
        save_vp_day(tmp_path, day, bars)
    save_vp_day(tmp_path, DAY, flat(505., 10.))
    frames = {f.minute: f for f in iter_features(MarketSource(tmp_path), DAY, DAY, vp_levels=True)
              if f.tf == 5}
    assert frames[5].naked_vpocs == (105., 205., 305., 505.)
    # The current bar touched 505 at minute 0; after its bar start it is no longer naked.
    assert frames[10].naked_vpocs == (105., 205., 305.)


def test_events_rejection_acceptance_failed_breakout_and_magnet(tmp_path):
    frame = baseline_frame(tmp_path)
    # Rejection inside prior value area: VAH resistance -> SHORT, VAL support -> LONG.
    short = isolated(frame, prior_vah=110., prior_val=100.,
                     bar_open=105., high=111., low=104., close=108.)
    events = emitted(short)
    assert ('reject_prior_va_none', -1, 100.) in events
    long = isolated(frame, prior_vah=110., prior_val=100.,
                    bar_open=105., high=106., low=99., close=102.)
    assert ('reject_prior_va_none', 1, 110.) in emitted(long)

    # Accepted breakout requires N consecutive closes beyond after a fresh breakout.
    n1 = isolated(frame, prior_vah=110., prior_val=100., close=115.,
                  high=116., low=114., bar_open=114., recent_closes=(105., 112.))
    assert ('accept_prior_va_n1', 1, None) in emitted(n1)
    assert not any(v == 'accept_dev_va_n2' for v, _, _ in emitted(n1))
    dev_n2 = isolated(frame, dev_vah=110., dev_val=100., close=115.,
                      high=116., low=114., bar_open=114., recent_closes=(105., 112., 113.))
    e2 = emitted(dev_n2)
    assert ('accept_dev_va_n2', 1, None) in e2
    assert not any(v == 'accept_prior_va_n1' for v, _, _ in e2)
    down = isolated(frame, prior_vah=110., prior_val=100., close=90.,
                    high=92., low=89., bar_open=91., recent_closes=(105., 98.))
    assert ('accept_prior_va_n1', -1, None) in emitted(down)

    # Failed breakout trades back inside with the opposite boundary as target.
    fail1 = isolated(frame, prior_vah=110., prior_val=100., close=105.,
                     high=108., low=104., bar_open=106., recent_closes=(105., 112.))
    assert ('fail_prior_va_n1', -1, 100.) in emitted(fail1)
    assert not any(v == 'fail_prior_va_n2' for v, _, _ in emitted(fail1))
    fail2 = isolated(frame, prior_vah=110., prior_val=100., close=105.,
                     high=108., low=104., bar_open=106., recent_closes=(105., 112., 113.))
    assert ('fail_prior_va_n2', -1, 100.) in emitted(fail2)
    fail_down = isolated(frame, prior_vah=110., prior_val=100., close=105.,
                         high=106., low=101., bar_open=103., recent_closes=(110., 98.))
    assert ('fail_prior_va_n1', 1, 110.) in emitted(fail_down)

    # VPOC magnet inside developing value area, distance >= 1 ATR, target VPOC.
    magnet = isolated(frame, dev_vah=110., dev_val=100., dev_vpoc=105.,
                      atr=3., close=101., high=102., low=100., bar_open=101.)
    assert ('magnet_dev_vpoc', 1, 105.) in emitted(magnet)
    too_close = isolated(frame, dev_vah=110., dev_val=100., dev_vpoc=105.,
                         atr=5., close=101., high=102., low=100., bar_open=101.)
    assert not any(v == 'magnet_dev_vpoc' for v, _, _ in emitted(too_close))


def test_delta_cvd_relative_volume_vwap_and_unknowns(tmp_path):
    from backend_nautilus.analysis.setup_lab.features import iter_features
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    for offset in range(20, 0, -1):
        save_vp_day(tmp_path, DAY - timedelta(days=offset), flat(105., 2.))
    save_vp_day(tmp_path, DAY, flat(105., 10.), taker_buy=np.full(1440, 7.))
    frame = next(f for f in iter_features(MarketSource(tmp_path), DAY, DAY, vp_levels=True)
                 if f.tf == 5 and f.minute == 5)
    assert frame.bar_delta == pytest.approx(20.)
    assert frame.day_vwap == pytest.approx(105.)
    assert frame.bar_rel_volume == pytest.approx(5.)
    assert math.isnan(frame.cvd_div_long) and math.isnan(frame.cvd_div_short)

    # Missing column and invalid values are unknown, never zero.
    missing_root = tmp_path / 'missing'
    save_vp_day(missing_root, DAY - timedelta(days=1), flat(105., 10.))
    save_vp_day(missing_root, DAY, flat(105., 10.))
    missing_frame = next(f for f in iter_features(MarketSource(missing_root), DAY, DAY,
                                                  vp_levels=True) if f.tf == 5 and f.minute == 5)
    assert math.isnan(missing_frame.bar_delta)
    assert math.isnan(missing_frame.cvd_div_long)
    assert missing_frame.day_vwap == pytest.approx(105.)

    invalid_root = tmp_path / 'invalid'
    save_vp_day(invalid_root, DAY - timedelta(days=1), flat(105., 10.))
    save_vp_day(invalid_root, DAY, flat(105., 10.), taker_buy=np.full(1440, 11.))
    invalid_frame = next(f for f in iter_features(MarketSource(invalid_root), DAY, DAY,
                                                  vp_levels=True) if f.tf == 5 and f.minute == 5)
    assert math.isnan(invalid_frame.bar_delta)

    # CVD divergence from taker_buy_volume: new session low and high while CVD stays flat.
    cvd_root = tmp_path / 'cvd'
    save_vp_day(cvd_root, DAY - timedelta(days=1), flat(105., 10.))
    bars = np.tile([102., 103., 101., 102., 10.], (1440, 1))
    bars[5:10] = [101., 105., 100., 102., 10.]
    save_vp_day(cvd_root, DAY, bars, taker_buy=np.full(1440, 5.))
    cvd_frame = next(f for f in iter_features(MarketSource(cvd_root), DAY, DAY,
                                              vp_levels=True) if f.tf == 5 and f.minute == 10)
    assert cvd_frame.bar_delta == pytest.approx(0.)
    assert (cvd_frame.cvd_div_long, cvd_frame.cvd_div_short) == (1., 1.)

    # Filters are separate predeclared variants with a none control.
    long = isolated(frame, prior_vah=110., prior_val=100.,
                    bar_open=105., high=106., low=99., close=102., atr=4.,
                    day_vwap=100., bar_delta=20., cvd_div_long=1., cvd_div_short=1.,
                    bar_rel_volume=5., recent_closes=())
    variants = {v for v, _, _ in emitted(long)}
    assert {'reject_prior_va_none', 'reject_prior_va_delta_favor',
            'reject_prior_va_cvd_div', 'reject_prior_va_rel_vol',
            'reject_prior_va_vwap_side', 'reject_prior_va_vwap_conf'} <= variants
    assert 'reject_prior_va_delta_against' not in variants
    short = isolated(frame, prior_vah=110., prior_val=100.,
                     bar_open=105., high=111., low=104., close=108., atr=4.,
                     day_vwap=109., bar_delta=20., cvd_div_long=1., cvd_div_short=1.,
                     bar_rel_volume=5.)
    variants = {v for v, _, _ in emitted(short)}
    assert {'reject_prior_va_none', 'reject_prior_va_delta_against',
            'reject_prior_va_cvd_div', 'reject_prior_va_rel_vol',
            'reject_prior_va_vwap_side', 'reject_prior_va_vwap_conf'} <= variants
    assert 'reject_prior_va_delta_favor' not in variants
    far_vwap = isolated(frame, prior_vah=110., prior_val=100.,
                        bar_open=105., high=106., low=99., close=102., atr=2.,
                        day_vwap=98., bar_delta=-20., cvd_div_long=0., cvd_div_short=0.,
                        bar_rel_volume=1.)
    variants = {v for v, _, _ in emitted(far_vwap)}
    assert 'reject_prior_va_vwap_side' in variants
    assert 'reject_prior_va_vwap_conf' not in variants
    assert 'reject_prior_va_rel_vol' not in variants

    unknown_missing = Counter()
    unknown_frame = isolated(missing_frame, prior_vah=110., prior_val=100.,
                             bar_open=105., high=106., low=99., close=102., atr=4.)
    variants = {v for v, _, _ in emitted(unknown_frame, unknown_missing)}
    assert 'reject_prior_va_none' in variants
    for confirm in ('delta_favor', 'delta_against', 'cvd_div', 'rel_vol',
                    'vwap_side', 'vwap_conf'):
        assert f'reject_prior_va_{confirm}' not in variants
    assert unknown_missing['vp_levels_delta_unknown'] >= 1
    assert unknown_missing['vp_levels_cvd_divergence_unknown'] >= 1
    assert unknown_missing['vp_levels_rel_volume_unknown'] >= 1
    assert unknown_missing['vp_levels_vwap_unknown'] >= 1


def test_vp_levels_cli_deterministic_grid_and_dimension_summary(tmp_path):
    data = tmp_path / 'input'
    for offset in (1, 0, -1):
        save_vp_day(data, DAY + timedelta(days=offset), flat(105., 10.))
    outputs = []
    for name in ('a', 'b'):
        out = tmp_path / name
        result = run_cli(data, out, '--setups', 'vp_levels', '--bootstrap-resamples', '10')
        assert (result.returncode, result.stderr) == (0, '')
        assert 'family_size: 6048\n' in result.stdout
        outputs.append(out)
    for fname in ('SUMMARY.md', 'trades_summary.csv'):
        assert (outputs[0] / fname).read_bytes() == (outputs[1] / fname).read_bytes()
    summary = (outputs[0] / 'SUMMARY.md').read_text(encoding='utf-8')
    assert '## Volume profile dimension summaries' in summary
    for dimension in ('level', 'event', 'tf_minutes', 'confirmation', 'side'):
        assert f'| {dimension} |' in summary
    assert '| confirmation | delta_favor |' in summary
    assert '| level | prior_va |' in summary
