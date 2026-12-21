"""Synthetic fixtures for the causal Market Profile structure family."""
from collections import Counter
from dataclasses import replace
from datetime import date, timedelta
import csv
import math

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


def save_mp_day(root, day, bars, *, taker_buy=None):
    bars = np.asarray(bars, dtype=float)
    path = root / 'btcusdt' / 'klines_1m' / f'{day}.parquet'
    path.parent.mkdir(parents=True, exist_ok=True)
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


def baseline_frame(tmp_path):
    from backend_nautilus.analysis.setup_lab.features import iter_features
    from backend_nautilus.analysis.setup_lab.source import MarketSource
    save_mp_day(tmp_path, DAY - timedelta(days=1), flat(105., 10.))
    save_mp_day(tmp_path, DAY, flat(105., 10.), taker_buy=np.full(1440, 7.))
    return next(f for f in iter_features(MarketSource(tmp_path), DAY, DAY, mp_structure=True)
                if f.tf == 5 and f.minute == 15)


def isolated(frame, **changes):
    base = dict(
        mp_session='asia', mp_session_end=480,
        mp_ib_high=math.nan, mp_ib_low=math.nan,
        mp_ib_ext1_high=math.nan, mp_ib_ext15_high=math.nan,
        mp_ib_ext1_low=math.nan, mp_ib_ext15_low=math.nan,
        mp_prior_day_type='', mp_prior_day_shape='',
        mp_prior_day_vah=math.nan, mp_prior_day_val=math.nan,
        mp_prior_day_vpoc=math.nan, mp_dev_vah=math.nan, mp_dev_val=math.nan,
        mp_dev_vpoc=math.nan, mp_va_migration='',
        mp_prior_lvns=(), mp_prior_hvns=(),
        mp_prior_poor_high=math.nan, mp_prior_poor_low=math.nan,
        mp_weekly_vah=math.nan, mp_weekly_val=math.nan, mp_weekly_vpoc=math.nan,
        mp_prior_session_name='', mp_prior_session_vah=math.nan,
        mp_prior_session_val=math.nan, mp_prior_session_vpoc=math.nan,
        mp_rv_percentile=math.nan, mp_daily_trend=math.nan,
        bar_open=105., high=106., low=104., close=105., atr=2.,
        prev_close=105., recent_closes=(),
    )
    base.update(changes)
    return replace(frame, **base)


def emitted(frame, thresholds=None, missing=None):
    from backend_nautilus.analysis.setup_lab.market_profile import MPThresholds
    from backend_nautilus.analysis.setup_lab.setups import Thresholds, mp_signals
    fit = Thresholds({}, {}, {}, (math.nan, math.nan),
                     mp=thresholds if thresholds is not None else MPThresholds(.3, .7))
    return [(key.variant, key.side, cap, trigger)
            for key, cap, trigger in mp_signals(frame, fit, missing)]


def by_variant(frame, thresholds=None, missing=None):
    result = {}
    for variant, side, cap, trigger in emitted(frame, thresholds, missing):
        result.setdefault(variant, []).append((side, cap, trigger))
    return result


def test_structure_features_causality_sessions_and_prior_day(tmp_path):
    from backend_nautilus.analysis.setup_lab.features import iter_features
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    prev = DAY - timedelta(days=1)
    for offset in range(20, 1, -1):
        save_mp_day(tmp_path, DAY - timedelta(days=offset), flat(100., 10.))
    previous = flat(100., 10.)
    previous[:, 1] = 100.5
    previous[:, 2] = 99.5
    previous[500] = [109., 110., 109., 109.5, 10.]  # poor high: high volume, no tail
    previous[700] = [93., 93., 90., 92., 15.]       # healthy low: 2-point tail
    save_mp_day(tmp_path, prev, previous)

    today = flat(105., 10.)
    today[0:60] = [105., 110., 100., 105., 10.]    # Asia IB 100..110
    today[480:540] = [115., 120., 110., 115., 10.]  # Europe IB 110..120
    today[780:840] = [125., 130., 120., 125., 10.]  # US IB 120..130
    save_mp_day(tmp_path, DAY, today, taker_buy=np.full(1440, 5.))

    frames = {(f.tf, f.minute): f
              for f in iter_features(MarketSource(tmp_path), DAY, DAY, mp_structure=True)}

    # IB is only known after its first hour completes, independently per session.
    assert math.isnan(frames[5, 55].mp_ib_high)
    assert (frames[5, 60].mp_ib_high, frames[5, 60].mp_ib_low) == pytest.approx((110., 100.))
    assert (frames[5, 60].mp_ib_ext1_high, frames[5, 60].mp_ib_ext15_high) == pytest.approx(
        (120., 125.))
    assert (frames[5, 60].mp_ib_ext1_low, frames[5, 60].mp_ib_ext15_low) == pytest.approx(
        (90., 85.))
    assert math.isnan(frames[5, 535].mp_ib_high)
    assert (frames[5, 540].mp_ib_high, frames[5, 540].mp_ib_low) == pytest.approx((120., 110.))
    assert math.isnan(frames[5, 835].mp_ib_high)
    assert (frames[5, 840].mp_ib_high, frames[5, 840].mp_ib_low) == pytest.approx((130., 120.))

    # Session boundaries: Asia 00-08, Europe 08-13, US 13-21 UTC.
    assert frames[5, 60].mp_session == 'asia'
    assert frames[5, 480].mp_session == 'asia'
    assert frames[5, 485].mp_session == 'europe'
    assert frames[5, 780].mp_session == 'europe'
    assert frames[5, 785].mp_session == 'us'
    assert frames[5, 1260].mp_session == 'us'
    assert frames[5, 1265].mp_session == ''

    # Prior-day type/shape/poor extremes/profile come from the completed previous UTC day.
    frame = frames[5, 65]
    assert frame.mp_prior_day_type == 'trend'
    assert frame.mp_prior_day_shape == 'P'
    assert frame.mp_prior_poor_high == pytest.approx(110.)
    assert math.isnan(frame.mp_prior_poor_low)
    assert all(map(math.isfinite, (frame.mp_prior_day_vah, frame.mp_prior_day_val,
                                   frame.mp_prior_day_vpoc)))
    assert frame.mp_prior_day_vah == pytest.approx(110.)
    assert frame.mp_prior_day_val == pytest.approx(100.)
    assert all(map(math.isfinite, (frame.mp_weekly_vah, frame.mp_weekly_val,
                                   frame.mp_weekly_vpoc)))

    # Prior session profile: Asia sees yesterday's US, Europe sees today's Asia, US sees Europe.
    prev_us = (frames[5, 65].mp_prior_session_vah, frames[5, 65].mp_prior_session_val,
               frames[5, 65].mp_prior_session_vpoc)
    assert frames[5, 65].mp_prior_session_name == 'us'
    assert prev_us == pytest.approx((110., 100., 105.))
    assert frames[5, 485].mp_prior_session_name == 'asia'
    assert frames[5, 785].mp_prior_session_name == 'europe'

    # Daily trend sign and trailing 20-day volatility percentile.
    assert frame.mp_daily_trend == 0.
    assert frame.mp_rv_percentile == pytest.approx(1.)

    # Developing VA migration uses only past minutes and completed prior VA.
    dev_before = (frame.mp_dev_vah, frame.mp_dev_val, frame.mp_dev_vpoc,
                  frame.mp_va_migration)
    mutated = today.copy()
    mutated[490:] = [205., 210., 200., 205., 10.]
    save_mp_day(tmp_path, DAY, mutated, taker_buy=np.full(1440, 5.))
    after = next(f for f in iter_features(MarketSource(tmp_path), DAY, DAY, mp_structure=True)
                 if f.tf == 5 and f.minute == 65)
    assert (after.mp_dev_vah, after.mp_dev_val, after.mp_dev_vpoc,
            after.mp_va_migration) == dev_before
    assert after.mp_prior_day_type == frame.mp_prior_day_type
    assert after.mp_prior_poor_high == frame.mp_prior_poor_high
    assert after.mp_weekly_vah == frame.mp_weekly_vah


def test_day_type_uses_completed_prior_day_only(tmp_path):
    from backend_nautilus.analysis.setup_lab.features import iter_features
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    prior_day = DAY - timedelta(days=1)
    balance = flat(100., 10.)
    balance[:60] = [100., 105., 95., 100., 10.]
    save_mp_day(tmp_path, prior_day, balance)
    trend = flat(100., 10.)
    trend[:60] = [100., 105., 95., 100., 10.]
    trend[600] = [130., 130., 120., 130., 10.]
    save_mp_day(tmp_path, DAY, trend)
    save_mp_day(tmp_path, DAY + timedelta(days=1), flat(100., 10.))

    frames = {(f.day, f.minute): f for f in iter_features(
        MarketSource(tmp_path), DAY, DAY + timedelta(days=1), mp_structure=True)
        if f.tf == 5}
    assert frames[DAY, 65].mp_prior_day_type == 'balance'
    assert frames[DAY + timedelta(days=1), 65].mp_prior_day_type == 'trend'


def test_lvn_hvn_poor_extremes_and_value_area_migration(tmp_path):
    from backend_nautilus.analysis.setup_lab.features import iter_features
    from backend_nautilus.analysis.setup_lab.market_profile import (
        MPState, profile_shape, smoothed_extrema, value_area_migration,
    )
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    lvns, hvns = smoothed_extrema({0: 100., 1: 100., 2: 1., 3: 1., 4: 1., 5: 100., 6: 100.})
    assert lvns == pytest.approx((35.,))
    assert hvns == ()
    lvns, hvns = smoothed_extrema({10: 1., 11: 80., 12: 160., 13: 958., 14: 160., 15: 80., 16: 1.})
    assert hvns == pytest.approx((135.,))
    assert all(profile_shape(value, 100., 130.) == shape
               for value, shape in ((125., 'P'), (115., 'D'), (105., 'b')))
    assert value_area_migration(115., 130., 100., 115.) == 'higher'
    assert value_area_migration(85., 100., 100., 115.) == 'lower'
    assert value_area_migration(100., 130., 100., 115.) == 'overlapping'
    state = MPState([(100. + i, 1. + (i % 2) * .01) for i in range(20)], [])
    assert state.rv_percentile() == pytest.approx(1.)
    assert MPState([(100., 1.)] * 5 + [(101., 1.)], []).trend_sign() == 1.
    assert MPState([(100., 1.)] * 5 + [(99., 1.)], []).trend_sign() == -1.

    prev = DAY - timedelta(days=1)
    prices = [105., 115., 125., 135., 145., 155., 165.]
    counts = [1, 80, 160, 958, 160, 80, 1]
    rows = []
    for price, count in zip(prices, counts):
        rows.extend([price] * count)
    hist = np.array([[p, p, p, p, 1.] for p in rows])
    save_mp_day(tmp_path, prev, hist)
    today = flat(100., 10.)
    today[0:60] = [200., 200., 200., 200., 10.]
    save_mp_day(tmp_path, DAY, today)
    frame = next(f for f in iter_features(MarketSource(tmp_path), DAY, DAY, mp_structure=True)
                 if f.tf == 5 and f.minute == 60)
    assert frame.mp_prior_hvns == pytest.approx((135.,))
    assert frame.mp_prior_lvns == ()
    assert frame.mp_dev_vah == pytest.approx(210.)
    assert frame.mp_dev_val == pytest.approx(200.)
    assert frame.mp_va_migration == 'higher'
    assert frame.mp_prior_day_vah == pytest.approx(140.)
    assert frame.mp_prior_day_val == pytest.approx(120.)

    mutated = today.copy()
    mutated[60:] = [300., 300., 300., 300., 10.]
    save_mp_day(tmp_path, DAY, mutated)
    after = next(f for f in iter_features(MarketSource(tmp_path), DAY, DAY, mp_structure=True)
                 if f.tf == 5 and f.minute == 60)
    assert after.mp_prior_hvns == frame.mp_prior_hvns
    assert (after.mp_dev_vah, after.mp_dev_val) == (frame.mp_dev_vah, frame.mp_dev_val)
    assert after.mp_va_migration == frame.mp_va_migration


def test_event_definitions(tmp_path):
    frame = baseline_frame(tmp_path)
    ib = dict(mp_ib_high=110., mp_ib_low=100., mp_ib_ext1_high=120.,
              mp_ib_ext15_high=125., mp_ib_ext1_low=90., mp_ib_ext15_low=85.)
    accept = isolated(frame, minute=65, close=115., recent_closes=(109., 112.), **ib)
    events = by_variant(accept)
    assert events['ib_accept_ext1_none'] == [(1, 120., 110.)]
    assert events['ib_accept_ext15_none'] == [(1, 125., 110.)]
    down_accept = isolated(frame, minute=65, close=95., recent_closes=(101., 98.), **ib)
    assert by_variant(down_accept)['ib_accept_ext1_none'] == [(-1, 90., 100.)]
    fail = isolated(frame, minute=65, close=105., recent_closes=(109., 112.), **ib)
    assert by_variant(fail)['ib_fail_none'] == [(-1, 100., 110.)]
    down_fail = isolated(frame, minute=65, close=105., recent_closes=(101., 98.), **ib)
    assert by_variant(down_fail)['ib_fail_none'] == [(1, 110., 100.)]

    traverse = isolated(frame, mp_prior_lvns=(105.,), mp_prior_hvns=(120.,),
                        prev_close=103., close=107., high=108., low=103.)
    assert by_variant(traverse)['lvn_traverse_none'] == [(1, 120., 105.)]
    traverse_short = isolated(frame, mp_prior_lvns=(115.,), mp_prior_hvns=(100.,),
                             prev_close=117., close=112., high=118., low=111.)
    assert by_variant(traverse_short)['lvn_traverse_none'] == [(-1, 100., 115.)]

    hvn_long = isolated(frame, mp_prior_hvns=(105.,), mp_prior_day_vah=115.,
                        mp_prior_day_val=95., bar_open=106., low=104., high=107., close=106.)
    assert by_variant(hvn_long)['hvn_reject_none'] == [(1, 115., 105.)]
    hvn_short = isolated(frame, mp_prior_hvns=(105.,), mp_prior_day_vah=115.,
                         mp_prior_day_val=95., bar_open=104., low=103., high=106., close=104.)
    assert by_variant(hvn_short)['hvn_reject_none'] == [(-1, 95., 105.)]

    poor_high = isolated(frame, mp_prior_poor_high=120., high=121., close=116., low=114.)
    assert by_variant(poor_high)['poor_retest_none'] == [(1, 120., 114.)]
    too_close = isolated(frame, mp_prior_poor_high=118., high=120., close=117., low=114.)
    assert 'poor_retest_none' not in by_variant(too_close)
    poor_low = isolated(frame, mp_prior_poor_low=80., low=79., close=84., high=86.)
    assert by_variant(poor_low)['poor_retest_none'] == [(-1, 80., 86.)]

    weekly = isolated(frame, mp_weekly_vah=110., mp_weekly_val=100.,
                      bar_open=105., high=111., low=104., close=108.)
    assert by_variant(weekly)['weekly_va_reject_none'] == [(-1, 100., 110.)]
    weekly_long = isolated(frame, mp_weekly_vah=110., mp_weekly_val=100.,
                           bar_open=105., high=106., low=99., close=102.)
    assert by_variant(weekly_long)['weekly_va_reject_none'] == [(1, 110., 100.)]

    session = isolated(frame, mp_prior_session_vah=110., mp_prior_session_val=100.,
                       bar_open=105., high=106., low=99., close=102.)
    assert by_variant(session)['session_va_reject_none'] == [(1, 110., 100.)]


def test_regime_filters_against_none_and_unknowns(tmp_path):
    frame = baseline_frame(tmp_path)
    base = dict(mp_weekly_vah=110., mp_weekly_val=100., bar_open=105.,
                high=106., low=99., close=102.)
    low = isolated(frame, mp_rv_percentile=.1, mp_daily_trend=1.,
                   mp_prior_day_type='balance', mp_va_migration='higher', **base)
    events = by_variant(low)
    assert events['weekly_va_reject_none'] == [(1, 110., 100.)]
    assert events['weekly_va_reject_vol_low'] == [(1, 110., 100.)]
    assert 'weekly_va_reject_vol_high' not in events
    assert events['weekly_va_reject_trend_up'] == [(1, 110., 100.)]
    assert 'weekly_va_reject_trend_down' not in events
    assert events['weekly_va_reject_prior_balance'] == [(1, 110., 100.)]
    assert 'weekly_va_reject_prior_trend' not in events
    assert events['weekly_va_reject_va_align'] == [(1, 110., 100.)]
    assert 'weekly_va_reject_va_against' not in events

    high = isolated(frame, mp_rv_percentile=.9, mp_daily_trend=-1.,
                    mp_prior_day_type='trend', mp_va_migration='lower', **base)
    events = by_variant(high)
    assert events['weekly_va_reject_vol_high'] == [(1, 110., 100.)]
    assert events['weekly_va_reject_trend_down'] == [(1, 110., 100.)]
    assert events['weekly_va_reject_prior_trend'] == [(1, 110., 100.)]
    assert events['weekly_va_reject_va_against'] == [(1, 110., 100.)]
    assert 'weekly_va_reject_vol_low' not in events
    assert 'weekly_va_reject_trend_up' not in events
    assert 'weekly_va_reject_prior_balance' not in events
    assert 'weekly_va_reject_va_align' not in events

    missing = Counter()
    unknown = isolated(frame, **base)
    events = by_variant(unknown, missing=missing)
    assert 'weekly_va_reject_none' in events
    for name in ('vol_low', 'trend_up', 'prior_balance', 'va_align'):
        assert f'weekly_va_reject_{name}' not in events
    assert missing['mp_structure_rv_unknown'] >= 1
    assert missing['mp_structure_trend_unknown'] >= 1
    assert missing['mp_structure_day_type_unknown'] >= 1
    assert missing['mp_structure_va_migration_unknown'] >= 1


def test_management_exits_structural_invalidation_trailing_session_close():
    from backend_nautilus.analysis.setup_lab.simulation import (
        ExitConfig, simulate_trade,
    )

    bars = np.array([
        [100., 100., 100., 100.],
        [100., 104., 99., 103.],
        [103., 111., 103., 110.],
    ])
    structural = simulate_trade(bars, 1, 1, 2., ExitConfig(1., 1., 60, False, 'structural'),
                                target_cap=110.)
    assert (structural.reason, structural.exit_index, structural.gross_bps) == (
        'target', 2, pytest.approx(1000.))
    atr = simulate_trade(bars, 1, 1, 2., ExitConfig(1., 1., 60, False, 'atr'),
                         target_cap=110.)
    assert (atr.reason, atr.exit_index, atr.gross_bps) == ('target', 1, pytest.approx(200.))

    invalidation_bars = np.array([
        [100., 100., 100., 100.],
        [100., 103., 99.5, 102.],
        [101., 101., 98.5, 98.],
    ])
    invalid = simulate_trade(invalidation_bars, 1, 1, 2.,
                             ExitConfig(1., 2., 60, False, 'invalidation'),
                             trigger_level=99.)
    assert (invalid.reason, invalid.exit_index, invalid.gross_bps) == (
        'invalidation', 2, pytest.approx(-200.))
    stop_first_bars = np.array([
        [100., 100., 100., 100.],
        [100., 103., 99.5, 102.],
        [101., 101., 97., 98.],
    ])
    stop_first = simulate_trade(stop_first_bars, 1, 1, 2.,
                                ExitConfig(1., 2., 60, False, 'invalidation'),
                                trigger_level=99.)
    assert (stop_first.reason, stop_first.exit_index) == ('stop', 2)

    trail_bars = np.array([
        [100., 100., 100., 100.],
        [100., 103., 99.5, 102.5],
        [102., 102.5, 100.5, 101.],
    ])
    trailed = simulate_trade(trail_bars, 1, 1, 2.,
                             ExitConfig(1., 5., 60, False, 'trail_1r'))
    assert (trailed.reason, trailed.exit_index, trailed.gross_bps) == (
        'trailing_stop', 2, pytest.approx(100.))
    no_activate_bars = np.array([
        [100., 100., 100., 100.],
        [100., 101., 99.5, 100.5],
        [100.5, 101., 99., 100.],
        [100., 101., 99., 100.],
    ])
    not_trailed = simulate_trade(no_activate_bars, 1, 1, 2.,
                                 ExitConfig(1., 5., 3, False, 'trail_1r'))
    assert not_trailed.reason == 'timeout'

    session_bars = flat(100., 1.)
    session_bars[:, 1] = 101.
    session_bars[:, 2] = 99.
    session_bars[479] = [103., 104., 103., 104., 1.]
    session_close = simulate_trade(
        session_bars, 478, 1, 10., ExitConfig(1., 5., 480, False, 'session_close'))
    assert (session_close.reason, session_close.exit_index, session_close.gross_bps) == (
        'session_close', 479, pytest.approx(400.))


def test_mp_non_ib_event_inside_session_still_emits(tmp_path):
    frame = baseline_frame(tmp_path)
    inside = isolated(frame, minute=479, mp_prior_hvns=(105.,), mp_prior_day_vah=115.,
                      mp_prior_day_val=95., bar_open=106., low=104., high=107., close=106.)
    assert by_variant(inside)['hvn_reject_none'] == [(1, 115., 105.)]


def test_session_close_before_midnight_still_uses_current_session_end():
    from backend_nautilus.analysis.setup_lab.simulation import ExitConfig, PositionBook

    bars = np.tile([60000., 60001., 59999., 60000.], (2160, 1))
    cfg = ExitConfig(1., 2., 480, False, 'session_close')
    trade = PositionBook((cfg,)).consume(bars, 350, 1, 100.)[0]
    assert (trade.exit_index, trade.reason, trade.net_bps) == (479, 'session_close', -13.)


def test_mp_cli_deterministic_grid_and_dimension_summary(tmp_path):
    data = tmp_path / 'input'
    for offset in (1, 0, -1):
        save_mp_day(data, DAY + timedelta(days=offset), flat(105., 10.))
    outputs = []
    for name in ('a', 'b'):
        out = tmp_path / name
        result = run_cli(data, out, '--setups', 'mp_structure', '--bootstrap-resamples', '10')
        assert (result.returncode, result.stderr) == (0, '')
        assert 'family_size: 5184\n' in result.stdout
        outputs.append(out)
    for fname in ('SUMMARY.md', 'trades_summary.csv'):
        assert (outputs[0] / fname).read_bytes() == (outputs[1] / fname).read_bytes()
    summary = (outputs[0] / 'SUMMARY.md').read_text(encoding='utf-8')
    assert '## Market Profile dimension summaries' in summary
    for dimension in ('event', 'level', 'tf_minutes', 'regime_filter', 'management', 'side'):
        assert f'| {dimension} |' in summary
    assert '| management | trail_1r |' in summary
    assert '| regime_filter | vol_low |' in summary
    assert '| event | ib_accept |' in summary
    rows = list(csv.DictReader((outputs[0] / 'trades_summary.csv').open()))
    assert len(rows) == 5184
    assert {row['management'] for row in rows} == {
        'atr', 'structural', 'invalidation', 'trail_1r', 'session_close'}


def test_existing_families_remain_unchanged_without_mp(tmp_path):
    data = tmp_path / 'input'
    for offset in (1, 0, -1):
        save_mp_day(data, DAY + timedelta(days=offset), flat(105., 10.))
    for family, size in (('prior_breakout', 432), ('vp_levels', 6048)):
        out = tmp_path / family
        result = run_cli(data, out, '--setups', family, '--bootstrap-resamples', '10')
        assert (result.returncode, result.stderr) == (0, '')
        assert f'family_size: {size}\n' in result.stdout
        summary = (out / 'SUMMARY.md').read_text(encoding='utf-8')
        assert 'Market Profile dimension summaries' not in summary
        assert 'Market Profile realized-volatility' not in summary
        with (out / 'trades_summary.csv').open() as file:
            header = next(csv.reader(file))
        assert 'management' not in header
        assert 'exit_invalidation' not in header
