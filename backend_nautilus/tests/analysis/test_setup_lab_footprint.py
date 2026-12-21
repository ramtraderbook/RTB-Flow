"""Synthetic aggTrades fixtures for the causal footprint Setup Lab family."""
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


def save_klines_day(root, day, bars):
    bars = np.asarray(bars, dtype=float)
    path = root / 'btcusdt' / 'klines_1m' / f'{day}.parquet'
    path.parent.mkdir(parents=True, exist_ok=True)
    t = day.toordinal() - date(1970, 1, 1).toordinal()
    stamp = (t * 1440 + np.arange(len(bars))) * MS
    pq.write_table(pa.table(dict(
        open_time=stamp, close_time=stamp + MS - 1,
        open=bars[:, 0], high=bars[:, 1], low=bars[:, 2], close=bars[:, 3],
        volume=bars[:, 4], quote_volume=bars[:, 4] * bars[:, 3])), path)


def save_agg_day(root, day, trades, *, invalid_column=False):
    """trades: iterable of (offset_ms, price, quantity, is_buyer_maker)."""
    rows = list(trades)
    path = root / 'btcusdt' / 'aggTrades' / f'{day}.parquet'
    path.parent.mkdir(parents=True, exist_ok=True)
    start = (day.toordinal() - date(1970, 1, 1).toordinal()) * 1440 * MS
    n = len(rows)
    stamp = np.array([start + r[0] for r in rows], dtype=np.int64)
    columns = dict(
        agg_trade_id=np.arange(n, dtype=np.int64),
        price=np.array([r[1] for r in rows], dtype=float),
        quantity=np.array([r[2] for r in rows], dtype=float),
        first_trade_id=np.arange(n, dtype=np.int64),
        last_trade_id=np.arange(n, dtype=np.int64),
        timestamp=stamp,
        is_buyer_maker=np.array([r[3] for r in rows], dtype=bool),
    )
    if invalid_column:
        columns.pop('is_buyer_maker')
    pq.write_table(pa.table(columns), path)


def baseline_frame(tmp_path):
    from backend_nautilus.analysis.setup_lab.features import iter_features
    from backend_nautilus.analysis.setup_lab.source import MarketSource
    save_klines_day(tmp_path, DAY - timedelta(days=1), flat(105., 10.))
    save_klines_day(tmp_path, DAY, flat(105., 10.))
    return next(f for f in iter_features(MarketSource(tmp_path), DAY, DAY)
                if f.tf == 5 and f.minute == 15)


FP_DEFAULTS = dict(
    fp_valid=True, fp_trades=4, fp_volume=4., fp_delta=0., fp_tps=.1,
    fp_max_notional=100., fp_large_buy_count=0, fp_large_sell_count=0,
    fp_large_buy_notional=0., fp_large_sell_notional=0.,
    fp_high_bucket_vol=0., fp_low_bucket_vol=0.,
    fp_delta_high=0., fp_delta_low=0.,
    fp_buy_high_zone=0., fp_sell_low_zone=0.,
    fp_stack_buy_center=math.nan, fp_stack_sell_center=math.nan,
    fp_prior_stack_buy_center=math.nan, fp_prior_stack_sell_center=math.nan,
    fp_exhaust_high_push=False, fp_exhaust_low_push=False,
    fp_prior_thin_high=math.nan, fp_prior_thin_low=math.nan,
    fp_rv_percentile=math.nan,
)


def isolated_fp(frame, **changes):
    base = dict(
        bar_open=105., high=110., low=100., close=105., atr=2.,
        prev_close=105., recent_closes=(105., 105.),
        prior_vah=math.nan, prior_val=math.nan, prior_vpoc=math.nan,
        day_vwap=math.nan,
        **FP_DEFAULTS,
    )
    base.update(changes)
    return replace(frame, **base)


def emitted_fp(frame, thresholds=None, missing=None):
    from backend_nautilus.analysis.setup_lab.footprint import FootprintThresholds
    from backend_nautilus.analysis.setup_lab.setups import Thresholds, fp_signals
    fit = Thresholds({}, {}, {}, (math.nan, math.nan),
                     footprint=thresholds if thresholds is not None else FootprintThresholds(
                         large_notional=1000., tps_p95={5: 1., 15: 1., 60: 1.},
                         rv_low=.3, rv_high=.7))
    return [(key.variant, key.side, cap, trigger)
            for key, cap, trigger in fp_signals(frame, fit, missing)]


def by_variant(frame, thresholds=None, missing=None):
    result = {}
    for variant, side, cap, trigger in emitted_fp(frame, thresholds, missing):
        result.setdefault(variant, []).append((side, cap, trigger))
    return result


def test_aggressor_mapping_bucketing_and_causality(tmp_path):
    from backend_nautilus.analysis.setup_lab.features import iter_features
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    save_klines_day(tmp_path, DAY - timedelta(days=1), flat(105., 10.))
    today = flat(105., 10.)
    today[0:5] = [105., 110., 100., 105., 10.]
    today[5:10] = [105., 111., 101., 105., 10.]
    save_klines_day(tmp_path, DAY, today)
    trades = [
        (0, 100.0, 1.0, False),     # BUY aggressor, bucket 10
        (1000, 109.9, .5, True),    # SELL aggressor, bucket 10
        (2000, 110.0, 2.0, False),  # BUY aggressor, bucket 11
        (3000, 110.0, .25, True),   # SELL aggressor, bucket 11
    ]
    save_agg_day(tmp_path, DAY, trades)
    frame = next(f for f in iter_features(MarketSource(tmp_path), DAY, DAY,
                                          footprint=True)
                 if f.tf == 5 and f.minute == 5)
    assert frame.fp_valid is True
    assert frame.fp_trades == 4
    assert frame.fp_volume == pytest.approx(3.75)
    assert frame.fp_delta == pytest.approx(2.25)
    assert frame.fp_tps == pytest.approx(4 / 300)
    assert frame.fp_max_notional == pytest.approx(220.)
    assert frame.fp_high_bucket_vol == pytest.approx(2.25)
    assert frame.fp_low_bucket_vol == pytest.approx(1.5)
    assert frame.fp_delta_high == pytest.approx(1.75)
    assert frame.fp_delta_low == pytest.approx(.5)
    assert frame.fp_buy_high_zone == pytest.approx(3.)
    assert frame.fp_sell_low_zone == pytest.approx(.75)
    before = (frame.fp_volume, frame.fp_delta, frame.fp_trades, frame.fp_delta_high)

    # Future trades (minute 5+) must not change the completed 00:00-00:05 bar.
    future = trades + [(5 * MS, 110.0, 99.0, False), (5 * MS + 1, 100.0, 77.0, True)]
    save_agg_day(tmp_path, DAY, future)
    after = next(f for f in iter_features(MarketSource(tmp_path), DAY, DAY,
                                          footprint=True)
                 if f.tf == 5 and f.minute == 5)
    assert (after.fp_volume, after.fp_delta, after.fp_trades,
            after.fp_delta_high) == before
    next_bar = next(f for f in iter_features(MarketSource(tmp_path), DAY, DAY,
                                             footprint=True)
                    if f.tf == 5 and f.minute == 10)
    assert next_bar.fp_volume == pytest.approx(176.)
    assert next_bar.fp_delta == pytest.approx(22.)


def test_stacked_imbalance_diagonal_convention():
    from backend_nautilus.analysis.setup_lab.footprint import stacked_centers
    buckets = {
        10: (1., 1.),
        11: (3., 1.),   # buy 3 >= 3 * sell(10)
        12: (6., 2.),   # buy 6 >= 3 * sell(11)
        13: (9., 0.),   # buy 9 >= 3 * sell(12) -> run 11..13
        20: (2., 1.),
    }
    buy, sell = stacked_centers(buckets, close=120.)
    assert math.isnan(sell)
    assert buy == pytest.approx((11 + 13 + 1) / 2 * 10.)
    # Zero diagonal counterpart does not qualify.
    buy2, sell2 = stacked_centers({10: (0., 0.), 11: (5., 1.), 12: (5., 1.),
                                   13: (5., 1.)}, close=120.)
    assert math.isnan(buy2) and math.isnan(sell2)
    nb, ns = stacked_centers({30: (1., 9.), 31: (1., 9.), 32: (1., 9.),
                              33: (1., 1.)}, close=310.)
    assert math.isnan(nb)
    assert ns == pytest.approx((30 + 32 + 1) / 2 * 10.)
    # Two consecutive buckets are not enough.
    b2, s2 = stacked_centers({10: (0., 1.), 11: (5., 1.), 12: (5., 1.)},
                             close=120.)
    assert math.isnan(b2) and math.isnan(s2)


def test_event_definitions_all_bases(tmp_path):
    frame = baseline_frame(tmp_path)
    # Absorption reversal: sell delta near low, close off low, bar closes down.
    long_absorb = isolated_fp(frame, bar_open=104., high=106., low=100., close=102.,
                              fp_volume=4., fp_delta=-1., fp_sell_low_zone=2.)
    assert by_variant(long_absorb)['absorb_none'] == [
        (1, 102. + 6., 100.)]
    short_absorb = isolated_fp(frame, bar_open=106., high=110., low=104., close=108.,
                               fp_volume=4., fp_delta=1., fp_buy_high_zone=2.)
    assert by_variant(short_absorb)['absorb_none'] == [
        (-1, 108. - 6., 110.)]

    # Exhaustion: thin vs heavy extreme and consecutive-push delta decline.
    thin_high = isolated_fp(frame, high=110., low=100., close=107.,
                            fp_volume=10., fp_high_bucket_vol=.5, fp_low_bucket_vol=5.)
    assert by_variant(thin_high)['exhaust_thin_none'] == [(-1, 97., 110.)]
    thin_low = isolated_fp(frame, high=110., low=100., close=103.,
                           fp_volume=10., fp_low_bucket_vol=.5, fp_high_bucket_vol=5.)
    assert by_variant(thin_low)['exhaust_thin_none'] == [(1, 113., 100.)]
    heavy_high = isolated_fp(frame, high=110., low=100., close=107.,
                             fp_volume=10., fp_high_bucket_vol=4.)
    assert by_variant(heavy_high)['exhaust_heavy_none'] == [(-1, 97., 110.)]
    heavy_low = isolated_fp(frame, high=110., low=100., close=103.,
                            fp_volume=10., fp_low_bucket_vol=4.)
    assert by_variant(heavy_low)['exhaust_heavy_none'] == [(1, 113., 100.)]
    push_high = isolated_fp(frame, fp_exhaust_high_push=True)
    assert by_variant(push_high)['exhaust_delta_dec_none'] == [(-1, 95., 110.)]
    push_low = isolated_fp(frame, fp_exhaust_low_push=True)
    assert by_variant(push_low)['exhaust_delta_dec_none'] == [(1, 115., 100.)]

    # Unfinished-auction retest variant.
    retest_high = isolated_fp(frame, fp_prior_thin_high=110., high=111., close=109.)
    assert by_variant(retest_high)['unfinished_retest_none'] == [(-1, 98., 111.)]
    retest_low = isolated_fp(frame, fp_prior_thin_low=100., low=99., close=101.)
    assert by_variant(retest_low)['unfinished_retest_none'] == [(1, 112., 99.)]

    # Stacked imbalances: immediate continuation and prior-stack retest.
    stack_buy = isolated_fp(frame, fp_stack_buy_center=105.)
    assert by_variant(stack_buy)['stacked_cont_none'] == [(1, 115., 100.)]
    stack_sell = isolated_fp(frame, fp_stack_sell_center=105.)
    assert by_variant(stack_sell)['stacked_cont_none'] == [(-1, 95., 110.)]
    retest_buy = isolated_fp(frame, fp_prior_stack_buy_center=104.,
                             low=103., close=105.)
    assert by_variant(retest_buy)['stacked_retest_none'] == [(1, 112., 103.)]
    retest_sell = isolated_fp(frame, fp_prior_stack_sell_center=106.,
                              high=107., close=105.)
    assert by_variant(retest_sell)['stacked_retest_none'] == [(-1, 98., 107.)]

    # Large-order print clusters: continuation and fade.
    buy_cluster = isolated_fp(frame, fp_large_buy_count=3,
                              fp_large_buy_notional=300., fp_large_sell_notional=10.)
    events = by_variant(buy_cluster)
    assert events['large_order_cont_none'] == [(1, 115., 100.)]
    assert events['large_order_fade_none'] == [(-1, 95., 110.)]
    sell_cluster = isolated_fp(frame, fp_large_sell_count=3,
                               fp_large_sell_notional=300., fp_large_buy_notional=10.)
    events = by_variant(sell_cluster)
    assert events['large_order_cont_none'] == [(-1, 95., 110.)]
    assert events['large_order_fade_none'] == [(1, 115., 100.)]

    # Tape acceleration continuation.
    tape_up = isolated_fp(frame, fp_tps=2., fp_delta=1.)
    assert by_variant(tape_up)['tape_accel_cont_none'] == [(1, 115., 100.)]
    tape_down = isolated_fp(frame, fp_tps=2., fp_delta=-1.)
    assert by_variant(tape_down)['tape_accel_cont_none'] == [(-1, 95., 110.)]
    slow = isolated_fp(frame, fp_tps=.5, fp_delta=1.)
    assert 'tape_accel_cont_none' not in by_variant(slow)


def test_filters_against_none_and_unknowns(tmp_path):
    frame = baseline_frame(tmp_path)
    base = dict(high=110., low=100., close=106., bar_open=105.,
                fp_volume=10., fp_high_bucket_vol=4., atr=2.)
    near_va = isolated_fp(frame, prior_vah=108., prior_val=104., prior_vpoc=106.,
                          day_vwap=108., fp_rv_percentile=.1, **base)
    events = by_variant(near_va)
    assert events['exhaust_heavy_none'] == [(-1, 96., 110.)]
    assert events['exhaust_heavy_prior_va'] == [(-1, 96., 110.)]
    assert events['exhaust_heavy_vwap_side'] == [(-1, 96., 110.)]
    assert events['exhaust_heavy_vol_low'] == [(-1, 96., 110.)]
    assert 'exhaust_heavy_vol_high' not in events

    far = isolated_fp(frame, prior_vah=120., prior_val=118., prior_vpoc=119.,
                      day_vwap=104., fp_rv_percentile=.9, **base)
    events = by_variant(far)
    assert 'exhaust_heavy_prior_va' not in events
    assert 'exhaust_heavy_vwap_side' not in events
    assert events['exhaust_heavy_vol_high'] == [(-1, 96., 110.)]
    assert 'exhaust_heavy_vol_low' not in events

    missing = Counter()
    unknown = isolated_fp(frame, **base)
    events = by_variant(unknown, missing=missing)
    assert 'exhaust_heavy_none' in events
    for name in ('prior_va', 'vwap_side', 'vol_low'):
        assert f'exhaust_heavy_{name}' not in events
    assert missing['footprint_prior_va_unknown'] >= 1
    assert missing['footprint_vwap_unknown'] >= 1
    assert missing['footprint_rv_unknown'] >= 1


def test_large_threshold_and_tape_fit_on_design_only(tmp_path):
    from backend_nautilus.analysis.setup_lab.footprint import fit_footprint_thresholds
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    design = DAY
    holdout = DAY + timedelta(days=1)
    for day in (DAY - timedelta(days=1), design, holdout):
        save_klines_day(tmp_path, day, flat(105., 10.))
    design_trades = [(0, 100., q, False) for q in (1., 2., 3., 4., 5.)]
    save_agg_day(tmp_path, design, design_trades)
    source = MarketSource(tmp_path)
    fitted = fit_footprint_thresholds(source, design, design)
    assert set(fitted.tps_p95) == {5, 15, 60}
    assert all(math.isfinite(v) and v >= 0 for v in fitted.tps_p95.values())
    # p99.9 of [100, 200, 300, 400, 500] is 500 (log-bin upper edge).
    assert 500. <= fitted.large_notional <= 500. * 1.001

    save_agg_day(tmp_path, holdout, [(0, 100., 10000., False)])
    again = fit_footprint_thresholds(MarketSource(tmp_path), design, design)
    assert again.large_notional == fitted.large_notional
    assert again.tps_p95 == fitted.tps_p95

    # Threshold drives large-trade counts per bar.
    save_klines_day(tmp_path, holdout, flat(105., 10.))
    save_agg_day(tmp_path, holdout, [(0, 100., 5., False), (1, 100., 100., True)])
    loaded = MarketSource(tmp_path).footprint(holdout, fitted.large_notional)
    assert loaded.large_buy_count[5][0] == 0
    assert loaded.large_sell_count[5][0] == 1
    loaded_big = MarketSource(tmp_path).footprint(holdout, 20000.)
    assert loaded_big.large_sell_count[5][0] == 0


def test_missing_and_invalid_days_unknown_and_reported(tmp_path):
    from backend_nautilus.analysis.setup_lab.features import iter_features
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    save_klines_day(tmp_path, DAY - timedelta(days=1), flat(105., 10.))
    for day in (DAY, DAY + timedelta(days=1)):
        save_klines_day(tmp_path, day, flat(105., 10.))
    save_agg_day(tmp_path, DAY + timedelta(days=1), [], invalid_column=True)
    frames = [f for f in iter_features(MarketSource(tmp_path), DAY,
                                       DAY + timedelta(days=1), footprint=True)]
    assert frames and all(f.fp_valid is False for f in frames)
    assert all(math.isnan(f.fp_delta) for f in frames)
    missing = Counter()
    from backend_nautilus.analysis.setup_lab.footprint import FootprintThresholds
    from backend_nautilus.analysis.setup_lab.setups import Thresholds, fp_signals
    fit = Thresholds({}, {}, {}, (math.nan, math.nan),
                     footprint=FootprintThresholds(1000., {5: 1., 15: 1., 60: 1.}, .3, .7))
    assert list(fp_signals(frames[0], fit, missing)) == []
    assert missing['footprint_unknown'] >= 1

    data = tmp_path / 'input'
    for day in (DAY, DAY + timedelta(days=1)):
        save_klines_day(data, day, flat(105., 10.))
    save_agg_day(data, DAY + timedelta(days=1), [], invalid_column=True)
    out = tmp_path / 'report'
    result = run_cli(data, out, '--setups', 'footprint', '--bootstrap-resamples', '10')
    assert (result.returncode, result.stderr) == (0, '')
    summary = (out / 'SUMMARY.md').read_text(encoding='utf-8')
    assert summary.count('aggTrades footprint files: 0/1 UTC days (1 unavailable)') == 2
    assert f'{DAY} (missing)' in summary
    assert f'{DAY + timedelta(days=1)} (invalid)' in summary


def test_footprint_cli_deterministic_grid_and_dimension_summary(tmp_path):
    data = tmp_path / 'input'
    for offset in (1, 0, -1):
        day = DAY + timedelta(days=offset)
        save_klines_day(data, day, flat(105., 10.))
        save_agg_day(data, day, [(i * 10 * MS, 105., 1., i % 2 == 0)
                                 for i in range(144)])
    outputs = []
    for name in ('a', 'b'):
        out = tmp_path / name
        result = run_cli(data, out, '--setups', 'footprint',
                         '--bootstrap-resamples', '10')
        assert (result.returncode, result.stderr) == (0, '')
        assert 'family_size: 3600\n' in result.stdout
        outputs.append(out)
    for fname in ('SUMMARY.md', 'trades_summary.csv'):
        assert (outputs[0] / fname).read_bytes() == (outputs[1] / fname).read_bytes()
    summary = (outputs[0] / 'SUMMARY.md').read_text(encoding='utf-8')
    assert '## Footprint dimension summaries' in summary
    for dimension in ('event', 'tf_minutes', 'filter', 'side'):
        assert f'| {dimension} |' in summary
    assert 'Footprint large-trade notional threshold' in summary
    rows = list(csv.DictReader((outputs[0] / 'trades_summary.csv').open()))
    assert len(rows) == 3600
    assert {row['management'] for row in rows} == {
        'atr', 'structural', 'invalidation', 'trail_1r', 'session_close'}


def test_existing_families_unchanged_without_footprint(tmp_path):
    data = tmp_path / 'input'
    for offset in (1, 0, -1):
        day = DAY + timedelta(days=offset)
        save_klines_day(data, day, flat(105., 10.))
        save_agg_day(data, day, [(i * 10 * MS, 105., 1., i % 2 == 0)
                                 for i in range(144)])
    for family, size in (('prior_breakout', 432), ('mp_structure', 5184)):
        out = tmp_path / family
        result = run_cli(data, out, '--setups', family,
                         '--bootstrap-resamples', '10')
        assert (result.returncode, result.stderr) == (0, '')
        assert f'family_size: {size}\n' in result.stdout
        summary = (out / 'SUMMARY.md').read_text(encoding='utf-8')
        assert 'Footprint dimension summaries' not in summary
        assert 'Footprint large-trade notional threshold' not in summary
        assert 'aggTrades footprint files' not in summary
        with (out / 'trades_summary.csv').open() as file:
            header = next(csv.reader(file))
        if family == 'prior_breakout':
            assert 'management' not in header


def test_footprint_streams_bounded_batches_and_bounded_cache(tmp_path, monkeypatch):
    from backend_nautilus.analysis.setup_lab import source as source_module
    from backend_nautilus.analysis.setup_lab.source import MarketSource

    for offset in (2, 1, 0):
        day = DAY - timedelta(days=offset)
        save_klines_day(tmp_path, day, flat(105., 10.))
        save_agg_day(tmp_path, day, [(0, 100., 1., False), (MS, 100., 2., True)])
    original = source_module.pq.ParquetFile
    calls = []

    class Recorder:
        def __init__(self, path, *args, **kwargs):
            self._inner = original(path, *args, **kwargs)
            self._path = str(path)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self._inner.__exit__(*args)

        def __getattr__(self, name):
            attr = getattr(self._inner, name)
            if callable(attr):
                def wrapped(*args, **kwargs):
                    calls.append((name, self._path, kwargs.get('batch_size')))
                    return attr(*args, **kwargs)
                return wrapped
            return attr

    monkeypatch.setattr(source_module.pq, 'ParquetFile', Recorder)
    src = MarketSource(tmp_path)
    for offset in (2, 1, 0):
        day = DAY - timedelta(days=offset)
        loaded = src.footprint(day, 1000.)
        assert loaded is not None
    batch_calls = [c for c in calls if c[0] == 'iter_batches']
    assert batch_calls and all(c[2] and c[2] <= 262144 for c in batch_calls)
    assert all(c[0] != 'read' for c in calls)
    assert src.footprint.cache_info().maxsize == 2
    assert src.footprint.cache_info().currsize <= 2
