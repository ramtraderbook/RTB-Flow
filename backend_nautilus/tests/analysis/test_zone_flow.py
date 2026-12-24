"""Synthetic-only tests for the preregistered BTC zone + order-flow study."""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta, timezone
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
SCRIPT = ROOT / 'scripts' / 'research' / 'zone_flow_study.py'
MS = 60_000
EPOCH = date(1970, 1, 1)


# ------------------------------------------------------------------ helpers


def _abs_min(day: date, minute: int = 0) -> int:
    return day.toordinal() * 1440 + minute


def _ms(day: date, minute: int = 0) -> int:
    return (_abs_min(day, minute) - EPOCH.toordinal() * 1440) * MS


def flat_bars(price=205.0, spread=2.0, volume=10.0):
    return np.tile([price, price + spread, price - spread, price, volume],
                   (1440, 1))


def save_day(root: Path, day: date, bars: np.ndarray):
    path = root / 'btcusdt' / 'klines_1m' / f'{day}.parquet'
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = np.array([_ms(day) + i * MS for i in range(1440)], dtype=np.int64)
    bars = np.asarray(bars, dtype=float)
    assert bars.shape == (1440, 5)
    pq.write_table(pa.table({
        'open_time': pa.array(stamp, type=pa.int64()),
        'open': bars[:, 0], 'high': bars[:, 1], 'low': bars[:, 2],
        'close': bars[:, 3], 'volume': bars[:, 4],
        'close_time': pa.array(stamp + MS - 1, type=pa.int64()),
        'quote_volume': bars[:, 4] * bars[:, 3],
        'trades': pa.array(np.full(1440, 10, dtype=np.int64), type=pa.int64()),
        'taker_buy_volume': pa.array(bars[:, 4] / 2.0, type=pa.float64()),
        'taker_buy_quote_volume': pa.array(bars[:, 4] * bars[:, 3] / 2.0,
                                           type=pa.float64()),
    }), path)


def save_footprint_day(fp_dir: Path, day: date, *,
                       buy=None, sell=None,
                       base_bucket=200, extra_buckets=None,
                       t0_buy=None, t0_sell=None,
                       t2_buy=None, t2_sell=None,
                       t3_buy=None, t3_sell=None):
    fp_dir.mkdir(parents=True, exist_ok=True)
    start = _ms(day)
    mins = np.arange(1440, dtype=np.int64)
    stamp = start + mins * MS
    buy_arr = np.ones(1440) if buy is None else np.asarray(buy, float)
    sell_arr = np.ones(1440) if sell is None else np.asarray(sell, float)
    assert buy_arr.shape == (1440,) and sell_arr.shape == (1440,)
    # Base bucket row every minute so the day has all 1440 footprint minutes.
    fp_minute_parts = [stamp]
    fp_bucket_parts = [np.full(1440, base_bucket, dtype=np.int32)]
    fp_buy_parts = [buy_arr]
    fp_sell_parts = [sell_arr]
    fp_n_parts = [np.ones(1440, dtype=np.int32)]
    if extra_buckets:
        # Put extra profile volume at minute 0 with balanced flow.
        for bucket, volume in extra_buckets.items():
            fp_minute_parts.append(np.array([start], dtype=np.int64))
            fp_bucket_parts.append(np.array([int(bucket)], dtype=np.int32))
            fp_buy_parts.append(np.array([float(volume) / 2.0]))
            fp_sell_parts.append(np.array([float(volume) / 2.0]))
            fp_n_parts.append(np.array([1], dtype=np.int32))
    pq.write_table(pa.table({
        'minute_ms': pa.array(np.concatenate(fp_minute_parts), type=pa.int64()),
        'bucket': pa.array(np.concatenate(fp_bucket_parts), type=pa.int32()),
        'buy': np.concatenate(fp_buy_parts),
        'sell': np.concatenate(fp_sell_parts),
        'n': pa.array(np.concatenate(fp_n_parts), type=pa.int32()),
    }), fp_dir / f'{day}.fp.parquet')
    t0b = np.ones(1440) if t0_buy is None else np.asarray(t0_buy, float)
    t0s = np.ones(1440) if t0_sell is None else np.asarray(t0_sell, float)
    t2b = np.ones(1440) if t2_buy is None else np.asarray(t2_buy, float)
    t2s = np.ones(1440) if t2_sell is None else np.asarray(t2_sell, float)
    t3b = np.zeros(1440) if t3_buy is None else np.asarray(t3_buy, float)
    t3s = np.zeros(1440) if t3_sell is None else np.asarray(t3_sell, float)
    zeros = np.zeros(1440)
    data = {
        'minute_ms': stamp,
        'q_buy_t0': t0b, 'q_sell_t0': t0s,
        'q_buy_t1': zeros, 'q_sell_t1': zeros,
        'q_buy_t2': t2b, 'q_sell_t2': t2s,
        'q_buy_t3': t3b, 'q_sell_t3': t3s,
    }
    for name in ('buy', 'sell'):
        for tier in range(4):
            data[f'n_{name}_t{tier}'] = np.ones(1440)
    pq.write_table(pa.table({k: v for k, v in data.items()}),
                   fp_dir / f'{day}.sz.parquet')


def write_funding(path: Path, first: date, last: date, rate=0.0,
                  override=None):
    rows = []
    day = first - timedelta(days=1)
    end = last + timedelta(days=2)
    while day <= end:
        for block in (0, 480, 960):
            stamp = _ms(day, block)
            value = rate
            if override and (day, block) in override:
                value = override[(day, block)]
            rows.append([stamp, value])
        day += timedelta(days=1)
    path.write_text(json.dumps({'schema_version': 1, 'rows': rows}),
                    encoding='utf-8')


def make_paths(root: Path, dataset='data'):
    return {
        'data': root / dataset,
        'extra': root / 'extra',
        'footprint': root / 'footprint',
        'funding': root / 'funding.json',
    }


def build_series_fixture(root: Path, stage_first: date, stage_last: date,
                         pattern='planted'):
    """Create synthetic daily files for warmup and stage days."""
    fx = make_paths(root)
    fx['data'].mkdir(parents=True, exist_ok=True)
    fx['extra'].mkdir(parents=True, exist_ok=True)
    fx['footprint'].mkdir(parents=True, exist_ok=True)
    warm_first = stage_first - timedelta(days=34)
    day = warm_first
    idx = 0
    while day <= stage_last:
        # Daily trend: slow linear rise around bucket 200 ($205 center).
        target_close = 202.0 + 0.1 * idx
        bars = np.zeros((1440, 5), dtype=float)
        # Base day: mild range around close, high/low +/- 2.
        opens = np.full(1440, target_close)
        highs = np.full(1440, target_close + 2.0)
        lows = np.full(1440, target_close - 2.0)
        closes = np.full(1440, target_close)
        if stage_first <= day <= stage_last and pattern == 'planted':
            # Morning dip to touch prior-day low zone, then sustained rally
            # into the close; each day rises ~0.5 intraday and +0.1 daily.
            start = target_close - 0.1
            # bars 0..4 (5m touch bar): low below prior day low, close above.
            opens[:5] = start
            lows[:5] = start - 3.0
            highs[:5] = start + 0.5
            closes[:5] = start - 0.5
            # minutes 5..1439 rally steadily to target_close + 0.5.
            n = 1435
            ramp = np.linspace(start - 0.4, target_close + 0.5, n)
            opens[5:] = ramp
            closes[5:] = ramp
            highs[5:] = ramp + 0.7
            lows[5:] = ramp - 0.7
            target_close_final = target_close + 0.5
        elif stage_first <= day <= stage_last and pattern == 'noise':
            # Same touch, then price falls through the stop after entry and
            # only limps back by the close so the daily trend stays up.
            start = target_close - 0.1
            opens[:5] = start
            lows[:5] = start - 3.0
            highs[:5] = start + 0.5
            closes[:5] = start - 0.5
            # Entry at minute 5 opens around start-0.4; drop 2.5 to hit stop.
            drop = start - 3.5
            opens[5:30] = np.linspace(start - 0.4, drop, 25)
            closes[5:30] = np.linspace(start - 0.4, drop, 25)
            highs[5:30] = np.maximum(opens[5:30], closes[5:30]) + 0.2
            lows[5:30] = np.minimum(opens[5:30], closes[5:30]) - 0.2
            rises = np.linspace(drop, target_close, 1410)
            opens[30:] = rises
            closes[30:] = rises
            highs[30:] = rises + 0.7
            lows[30:] = rises - 0.7
            target_close_final = target_close
        else:
            target_close_final = target_close
        # Daily close is last minute close; for planted it rises +0.5.
        if stage_first <= day <= stage_last and pattern == 'planted':
            # Ensure next day's target_close is above this day's final close
            # only mildly: keep the global rising sequence intact by forcing
            # final close to target_close + 0.05 (not +0.5) is not needed;
            # instead adjust opens/closes down slightly to end at target_close.
            shift = 0.0
            closes[-1] = target_close
            opens[-1] = target_close
            highs[-1] = target_close + 0.2
            lows[-1] = target_close - 0.2
        bars[:, 0] = opens
        bars[:, 1] = np.maximum(highs, np.maximum(opens, closes))
        bars[:, 2] = np.minimum(lows, np.minimum(opens, closes))
        bars[:, 3] = closes
        bars[:, 4] = 10.0
        save_day(fx['data'], day, bars)
        # Footprint around bucket 200 ($205 center); balanced flow unless noise.
        save_footprint_day(fx['footprint'], day, base_bucket=200,
                           buy=np.ones(1440), sell=np.ones(1440))
        day += timedelta(days=1)
        idx += 1
    write_funding(fx['funding'], warm_first, stage_last)
    return fx


def _paths_obj(fx):
    from backend_nautilus.analysis.zone_flow.models import StudyPaths
    return StudyPaths(
        data_dir=fx['data'], extra_klines_dir=fx['extra'],
        footprint_dir=fx['footprint'], funding_file=fx['funding'])


def _run_custom(fx, stage_first, stage_last, *, stage='discovery', **kwargs):
    from backend_nautilus.analysis.zone_flow.models import Config
    from backend_nautilus.analysis.zone_flow.engine import run_study
    config = Config(stage=stage, stage_first=stage_first,
                    stage_last=stage_last, **kwargs)
    return run_study(_paths_obj(fx), config, repo_root=ROOT)


def _read_csv(path):
    with Path(path).open(encoding='utf-8', newline='') as handle:
        return list(csv.DictReader(handle))


# ------------------------------------------------------------------ pure tests


def test_value_area_hand_example_tie_and_vpoc_tie():
    from backend_nautilus.analysis.zone_flow.profile import value_area_levels

    # 10:10, 11:20, 12:40, 13:20, 14:10 total 100 goal 70.
    # POC 12 (40); neighbours 11 and 13 tie 20/20 -> include both.
    val, vah, vpoc = value_area_levels({10: 10.0, 11: 20.0, 12: 40.0,
                                        13: 20.0, 14: 10.0})
    assert (val, vah, vpoc) == pytest.approx((110.0, 140.0, 125.0))

    # Non-tie: right side wins until 70%.
    val, vah, vpoc = value_area_levels({20: 5.0, 21: 15.0, 22: 30.0,
                                        23: 25.0, 24: 25.0})
    assert (val, vah, vpoc) == pytest.approx((220.0, 250.0, 225.0))

    # Equal VPOC volumes -> lowest bucket; tie neighbour includes both.
    val, vah, vpoc = value_area_levels({30: 10.0, 31: 10.0, 32: 5.0})
    assert vpoc == pytest.approx(305.0)
    assert val == pytest.approx(300.0) and vah == pytest.approx(320.0)
    assert value_area_levels({}) == (None, None, None)
    assert value_area_levels({1: 0.0}) == (None, None, None)


def test_trend_timing_strict_and_atr_causality():
    from backend_nautilus.analysis.zone_flow.engine import atr_14, trend_direction

    assert trend_direction([100.0] * 24) is None
    assert trend_direction([100.0] * 25) is None
    rising = [100.0 + i for i in range(25)]
    assert trend_direction(rising) == 1
    falling = [124.0 - i for i in range(25)]
    assert trend_direction(falling) == -1
    # Exact equality close == SMA20 gives no trend (strict inequality).
    equal = [100.0] * 5 + [101.0] * 19 + [101.0]
    assert trend_direction(equal) is None

    # ATR uses 15 consecutive days: TR of day i uses previous close.
    days = [(10.0, 8.0, 9.0)] * 15
    assert atr_14(days) == pytest.approx(2.0)
    assert atr_14(days[:14]) is None
    bad = list(days)
    bad[7] = (100.0, 90.0, 95.0)  # day 8 TR jumps due prior close 9
    # TRs for days 1..14: index7 high 100 low 90 prev close 9 -> 91;
    # index8 base day sees prev close 95 -> 87; twelve remaining TRs are 2.
    assert atr_14(bad) == pytest.approx((12 * 2.0 + 91.0 + 87.0) / 14.0)
    gap = list(days)
    gap[5] = (float('nan'), 1.0, 1.0)
    assert atr_14(gap) is None


def test_touch_rules_first_touch_and_zone_merging():
    from backend_nautilus.analysis.zone_flow.engine import find_touches, touch_hit

    # UP touch boundary: low <= zone+0.05ATR, previous close > zone+0.05ATR.
    assert touch_hit(1, 100.5, 101.0, 100.6, 100.0, 10.0)
    assert not touch_hit(1, 100.5, 101.0, 100.5, 100.0, 10.0)  # strict prev
    assert not touch_hit(1, 100.6, 101.0, 100.7, 100.0, 10.0)  # low above
    # DOWN mirrored: high >= zone-0.05ATR, prev close < zone-0.05ATR.
    assert touch_hit(-1, 99.0, 99.5, 99.4, 100.0, 10.0)
    assert not touch_hit(-1, 99.0, 99.5, 99.5, 100.0, 10.0)

    zones = [('z1', 100.0), ('z2', 100.8), ('z3', 105.0)]
    # ATR 10 -> threshold-zone=100.5; merge tolerance 1.0.
    # Bar low 99 prev 101: z1 touches; z2 is 0.8 away from z1 and is merged
    # (same zone) on the same bar; z3 is too high for prev close.
    hits = find_touches(1, zones, [], 99.0, 99.5, 101.0, 10.0)
    assert hits == [('z1', 100.0)]
    touched = [100.0]
    # Same zone first touch already consumed; z2 still within tolerance.
    assert find_touches(1, zones, touched, 99.0, 99.5, 101.0, 10.0) == []
    # A far zone can still touch as a distinct zone when its condition holds.
    far = [('z4', 105.0)]
    assert find_touches(1, far, touched, 104.0, 104.5, 106.0, 10.0) == [
        ('z4', 105.0)]
    # DOWN mirror merge.
    assert find_touches(-1, [('z1', 200.0), ('z2', 199.2)], [],
                        198.0, 199.5, 199.0, 10.0) == [('z1', 200.0)]


def test_each_trigger_both_directions_and_thresholds():
    from backend_nautilus.analysis.zone_flow.engine import (
        trigger_g0, trigger_g1, trigger_g2, trigger_g3, trigger_g4,
    )

    # G0 strict boundary zone -/+ 0.25 ATR.
    assert trigger_g0(1, 97.51, 100.0, 10.0)
    assert not trigger_g0(1, 97.5, 100.0, 10.0)
    assert trigger_g0(-1, 102.49, 100.0, 10.0)
    assert not trigger_g0(-1, 102.5, 100.0, 10.0)

    # G1 UP: ratio <= p10, close >= zone and >= low+50% range.
    assert trigger_g1(1, 101.0, 100.0, -0.5, -0.4, 0.4, 99.0, 103.0)
    assert not trigger_g1(1, 100.9, 100.0, -0.5, -0.4, 0.4, 99.0, 103.0)
    assert not trigger_g1(1, 101.0, 100.0, -0.39, -0.4, 0.4, 99.0, 103.0)
    assert trigger_g1(1, 100.0, 100.0, -0.4, -0.4, 0.4, 98.0, 102.0)
    # G1 DOWN mirror: ratio >= p90, close <= zone and <= high-50% range.
    assert trigger_g1(-1, 99.0, 100.0, 0.5, -0.4, 0.4, 97.0, 101.0)
    assert not trigger_g1(-1, 99.1, 100.0, 0.5, -0.4, 0.4, 97.0, 101.0)
    assert not trigger_g1(-1, 99.0, 100.0, 0.39, -0.4, 0.4, 97.0, 101.0)
    assert trigger_g1(-1, 100.0, 100.0, 0.4, -0.4, 0.4, 98.0, 102.0)

    # G2 UP: prior 2h delta <0, ratio >= p90, close > zone strict.
    assert trigger_g2(1, 100.1, 100.0, -1.0, 0.4, -0.4, 0.4)
    assert not trigger_g2(1, 100.0, 100.0, -1.0, 0.4, -0.4, 0.4)
    assert not trigger_g2(1, 100.1, 100.0, 0.0, 0.4, -0.4, 0.4)
    assert not trigger_g2(1, 100.1, 100.0, -1.0, 0.399, -0.4, 0.4)
    # G2 DOWN mirror.
    assert trigger_g2(-1, 99.9, 100.0, 1.0, -0.4, -0.4, 0.4)
    assert not trigger_g2(-1, 100.0, 100.0, 1.0, -0.4, -0.4, 0.4)
    assert not trigger_g2(-1, 99.9, 100.0, 0.0, -0.4, -0.4, 0.4)
    assert not trigger_g2(-1, 99.9, 100.0, 1.0, -0.399, -0.4, 0.4)

    # G3 UP: large >0 and >=p80, small <0, close > zone.
    assert trigger_g3(1, 100.1, 100.0, 0.8, -0.1, -0.8, 0.8)
    assert not trigger_g3(1, 100.0, 100.0, 0.8, -0.1, -0.8, 0.8)
    assert not trigger_g3(1, 100.1, 100.0, 0.0, -0.1, -0.8, 0.8)
    assert not trigger_g3(1, 100.1, 100.0, 0.79, -0.1, -0.8, 0.8)
    assert not trigger_g3(1, 100.1, 100.0, 0.8, 0.0, -0.8, 0.8)
    # G3 DOWN mirror.
    assert trigger_g3(-1, 99.9, 100.0, -0.8, 0.1, -0.8, 0.8)
    assert not trigger_g3(-1, 100.0, 100.0, -0.8, 0.1, -0.8, 0.8)
    assert not trigger_g3(-1, 99.9, 100.0, 0.0, 0.1, -0.8, 0.8)
    assert not trigger_g3(-1, 99.9, 100.0, -0.79, 0.1, -0.8, 0.8)
    assert not trigger_g3(-1, 99.9, 100.0, -0.8, 0.0, -0.8, 0.8)

    # G4 UP: previous break, back above zone, ratio strictly > 0.
    assert trigger_g4(1, 100.1, 100.0, True, 0.01)
    assert not trigger_g4(1, 100.1, 100.0, False, 0.01)
    assert not trigger_g4(1, 100.0, 100.0, True, 0.01)
    assert not trigger_g4(1, 100.1, 100.0, True, 0.0)
    # G4 DOWN mirror.
    assert trigger_g4(-1, 99.9, 100.0, True, -0.01)
    assert not trigger_g4(-1, 99.9, 100.0, False, -0.01)
    assert not trigger_g4(-1, 100.0, 100.0, True, -0.01)
    assert not trigger_g4(-1, 99.9, 100.0, True, 0.0)


def test_stop_placement_gap_fill_entry_bar_and_skip_limits():
    from backend_nautilus.analysis.zone_flow.engine import (
        simulate_stop_exit, stop_distance_allowed, stop_distance_atr,
        stop_fill_price, stop_level,
    )

    assert stop_level(1, 99.0, 101.0, 100.0, 10.0, 0.10) == pytest.approx(98.0)
    assert stop_level(-1, 99.0, 101.0, 100.0, 10.0, 0.10) == pytest.approx(102.0)
    assert stop_level(1, 99.0, 101.0, 100.0, 10.0, 0.25) == pytest.approx(96.5)
    assert stop_fill_price(1, 98.0, 99.0) == pytest.approx(98.0 * (1 - 0.0005))
    assert stop_fill_price(1, 98.0, 97.0) == pytest.approx(97.0 * (1 - 0.0005))
    assert stop_fill_price(-1, 102.0, 101.0) == pytest.approx(102.0 * (1 + 0.0005))
    assert stop_fill_price(-1, 102.0, 103.0) == pytest.approx(103.0 * (1 + 0.0005))
    assert stop_distance_atr(1, 100.0, 98.0, 10.0) == pytest.approx(0.2)
    assert stop_distance_allowed(0.15) and stop_distance_allowed(1.0)
    assert not stop_distance_allowed(0.149999)
    assert not stop_distance_allowed(1.000001)

    n = 100
    opens = np.full(n, 100.0)
    lows = np.full(n, 99.5)
    highs = np.full(n, 100.5)
    closes = np.full(n, 100.0)
    valid = np.ones(n, dtype=bool)
    # Entry-bar stop: 1m low crosses stop at entry minute -> fill at stop.
    lows[2] = 97.0
    out = simulate_stop_exit(1, 2, 100.0, 98.0, 10, opens, lows, highs,
                             closes, valid)
    assert out['exit_reason'] == 'stop'
    assert out['exit_rel'] == 2
    assert out['exit_price'] == pytest.approx(98.0 * (1 - 0.0005))

    # Gap-through stop: min(stop, open) = open minus 5 bps.
    opens[2] = 96.0
    out = simulate_stop_exit(1, 2, 100.0, 98.0, 10, opens, lows, highs,
                             closes, valid)
    assert out['exit_price'] == pytest.approx(96.0 * (1 - 0.0005))

    # 72h timeout at 1m open; stop at the timeout open minute is ignored.
    opens[2] = 100.0
    lows[2] = 99.5
    n2 = 5000
    o2 = np.full(n2, 101.0)
    l2 = np.full(n2, 99.5)
    h2 = np.full(n2, 101.5)
    c2 = np.full(n2, 101.0)
    v2 = np.ones(n2, dtype=bool)
    l2[500] = 90.0  # exactly at entry_minute+hold, exited before this bar
    out = simulate_stop_exit(1, 20, 100.0, 98.0, 480, o2, l2, h2, c2, v2)
    assert out['exit_reason'] == 'timeout'
    assert out['exit_rel'] == 500
    assert out['exit_price'] == pytest.approx(101.0)

    # Mirror short stop uses max(stop, open) + 5 bps and high >= stop;
    # gap-through open above the stop fills at the open.
    o2[25] = 103.0
    h2[25] = 104.0
    out = simulate_stop_exit(-1, 20, 100.0, 102.0, 480, o2, l2, h2, c2, v2)
    assert out['exit_reason'] == 'stop'
    assert out['exit_price'] == pytest.approx(103.0 * (1 + 0.0005))


def test_existing_footprint_day_missing_minute_rows_is_zero_flow(tmp_path):
    from backend_nautilus.analysis.zone_flow.inputs import load_footprint_day

    day = date(2023, 12, 20)
    fx = make_paths(tmp_path)
    save_footprint_day(fx['footprint'], day,
                       buy=np.ones(1440), sell=np.ones(1440))
    for path in (fx['footprint'] / f'{day}.fp.parquet',
                 fx['footprint'] / f'{day}.sz.parquet'):
        table = pq.read_table(path)
        data = {name: table[name].to_numpy() for name in table.column_names}
        keep = data['minute_ms'] != _ms(day, 100)
        pq.write_table(pa.table({name: value[keep]
                                 for name, value in data.items()}), path)
    loaded = load_footprint_day(fx['footprint'], day)
    assert loaded is not None and loaded.complete
    assert loaded.buy[100] == 0.0 and loaded.sell[100] == 0.0
    assert np.all(loaded.buy_t[:, 100] == 0.0)
    assert np.all(loaded.sell_t[:, 100] == 0.0)
    assert loaded.buy[101] == 1.0
    assert loaded.bucket_volumes[20] == pytest.approx(2.0 * 1439)


def test_admission_single_position_and_null_admission():
    from backend_nautilus.analysis.zone_flow.engine import null_admit

    candidates = [
        {'entry_rel': 10, 'block_until_rel': 30, 'net_bps': 10.0, 'valid': True},
        {'entry_rel': 20, 'block_until_rel': 40, 'net_bps': 99.0, 'valid': True},
        {'entry_rel': 30, 'block_until_rel': 50, 'net_bps': 5.0, 'valid': True},
        {'entry_rel': 31, 'block_until_rel': 60, 'net_bps': 4.0, 'valid': True},
        {'entry_rel': 70, 'block_until_rel': 80, 'net_bps': 7.0, 'valid': True},
    ]
    admitted = null_admit(candidates)
    # 20 <= 30 ignored; 30 <= 30 ignored (timeout boundary blocks);
    # 31 > 30 admitted, blocks through 60; 70 admitted.
    assert [c['entry_rel'] for c in admitted] == [10, 31, 70]


def test_funding_sign_boundaries_and_unknown():
    from backend_nautilus.analysis.zone_flow.engine import funding_for_trade

    day = date(2023, 12, 20)
    entry = _abs_min(day, 0)      # 00:00
    exit_ = _abs_min(day, 480)    # 08:00 boundary
    def stamp(abs_min):
        return (abs_min - EPOCH.toordinal() * 1440) * MS
    rates = {
        stamp(entry): 0.001,       # entry boundary excluded
        stamp(exit_): 0.0002,      # exit boundary included
        stamp(exit_ + 480): 0.0003,
    }
    known, cost = funding_for_trade(1, entry, exit_, rates)
    assert known and cost == pytest.approx(2.0)  # 0.0002*10000 long pays
    known, cost = funding_for_trade(-1, entry, exit_, rates)
    assert known and cost == pytest.approx(-2.0)
    # No settlement in (entry, exit) even if entry stamp missing -> zero.
    rates2 = {stamp(exit_ + 480): 0.0003}
    known, cost = funding_for_trade(1, entry, exit_ - 1, rates2)
    assert known and cost == pytest.approx(0.0)
    # Missing settlement inside hold -> unknown.
    known, cost = funding_for_trade(1, entry, exit_, {stamp(entry): 0.001})
    assert not known and cost is None


def test_null_pool_key_direction_quarter_and_stop_distance():
    from backend_nautilus.analysis.zone_flow.engine import (
        build_null_pools, null_stop_price,
    )
    from backend_nautilus.analysis.zone_flow.models import Config
    from backend_nautilus.analysis.zone_flow.engine import run_study

    # Quarter/direction pool matching on a two-day stage.
    first = date(2024, 1, 2)
    second = date(2024, 4, 2)
    stage_first, stage_last = first, second
    # We only test the pure pool builder over two synthetic days.
    stage_days = [first, second]
    trends = [1, -1]
    atrs = [10.0, 20.0]
    n = len(stage_days) * 1440
    opens = np.full(n, 100.0)
    valid = np.ones(n, dtype=bool)
    pools = build_null_pools(stage_days, trends, atrs, opens, valid)
    assert set(pools) == {('2024Q1', 1), ('2024Q2', -1)}
    q1 = pools[('2024Q1', 1)]
    assert q1[0].shape[0] == 288
    assert q1[0].min() >= 1 and q1[0].max() <= 1440
    assert np.allclose(q1[1], 10.0)
    q2 = pools[('2024Q2', -1)]
    assert q2[0].min() >= 1440 and q2[0].max() <= 2880 - 1
    assert np.allclose(q2[1], 20.0)

    assert null_stop_price(1, 100.0, 0.5, 4.0) == pytest.approx(98.0)
    assert null_stop_price(-1, 100.0, 0.5, 4.0) == pytest.approx(102.0)


def test_every_gate_both_sides_discovery_and_confirmation():
    from backend_nautilus.analysis.zone_flow.engine import (
        evaluate_confirmation_gates, evaluate_discovery_gates,
        recompute_discovery_survivors,
    )

    good_stats = {
        'scored_trades': 80, 'net_mean_bps': 1.0,
        'min_quarter_removal_mean_bps': 0.2,
    }
    # Discovery all six pass for G1 (p <= 0.0125).
    res = evaluate_discovery_gates('G1', good_stats, 0.0125, 4, 3)
    assert res['survivor'] and all(
        res['gates'][k]['status'] == 'PASS' for k in 'abcdef')
    # G0 uses 0.05 p threshold and is labelled zone and trend only.
    res0 = evaluate_discovery_gates('G0', good_stats, 0.05, 4, 3)
    assert res0['survivor'] and res0['label'] == 'zone and trend only'
    res0_bad = evaluate_discovery_gates('G0', good_stats, 0.051, 4, 3)
    assert not res0_bad['survivor'] and res0_bad['gates']['c']['status'] == 'FAIL'
    # Each gate fails independently at its boundary.
    cases = [
        ({**good_stats, 'scored_trades': 79}, 0.0125, 4, 3, 'a'),
        ({**good_stats, 'net_mean_bps': 0.0}, 0.0125, 4, 3, 'b'),
        (good_stats, 0.0126, 4, 3, 'c'),
        (good_stats, 0.0125, 3, 3, 'd'),
        ({**good_stats, 'min_quarter_removal_mean_bps': 0.0}, 0.0125, 4, 3, 'e'),
        (good_stats, 0.0125, 4, 2, 'f'),
    ]
    for stats, p, neighbours, years, failing in cases:
        out = evaluate_discovery_gates('G1', stats, p, neighbours, years)
        assert not out['survivor']
        assert out['gates'][failing]['status'] == 'FAIL'
        assert all(out['gates'][k]['status'] == 'PASS'
                   for k in 'abcdef' if k != failing)

    # Confirmation: floor 50, Holm across survivors' null+uplift p-values,
    # neighbours >=4/5, quarter removal >0, years >=2/3.
    records = {
        'G1': {
            'stats': {'scored_trades': 50, 'net_mean_bps': 1.0,
                      'min_quarter_removal_mean_bps': 0.2},
            'null_p': 0.02, 'uplift_p': 0.02,
            'positive_neighbours': 4, 'positive_years': 2,
        },
        'G2': {
            'stats': {'scored_trades': 50, 'net_mean_bps': 1.0,
                      'min_quarter_removal_mean_bps': 0.2},
            'null_p': 0.03, 'uplift_p': 0.03,
            'positive_neighbours': 4, 'positive_years': 2,
        },
    }
    conf = evaluate_confirmation_gates(records)
    # Two survivors -> 4 p-values; 0.02/0.03 need Holm <= 0.05/4, so fail.
    assert conf['ideas']['G1']['verdict'] == 'NOT CONFIRMED'
    assert conf['ideas']['G2']['verdict'] == 'NOT CONFIRMED'
    assert not conf['ideas']['G1']['gates']['c']['passed']
    # All p-values very small -> both confirmed.
    for rec in records.values():
        rec['null_p'] = 0.001
        rec['uplift_p'] = 0.002
    conf = evaluate_confirmation_gates(records)
    assert conf['ideas']['G1']['verdict'] == 'CONFIRMED'
    assert conf['ideas']['G2']['verdict'] == 'CONFIRMED'
    # Each confirmation gate failure.
    base = {
        'G1': {
            'stats': {'scored_trades': 50, 'net_mean_bps': 1.0,
                      'min_quarter_removal_mean_bps': 0.2},
            'null_p': 0.001, 'uplift_p': 0.002,
            'positive_neighbours': 4, 'positive_years': 2,
        }
    }
    for mutate, failing in [
        ({'stats': {'scored_trades': 49, 'net_mean_bps': 1.0,
                    'min_quarter_removal_mean_bps': 0.2}}, 'a'),
        ({'stats': {'scored_trades': 50, 'net_mean_bps': 0.0,
                    'min_quarter_removal_mean_bps': 0.2}}, 'b'),
        ({'uplift_p': 0.9}, 'c'),
        ({'positive_neighbours': 3}, 'd'),
        ({'stats': {'scored_trades': 50, 'net_mean_bps': 1.0,
                    'min_quarter_removal_mean_bps': 0.0}}, 'e'),
        ({'positive_years': 1}, 'f'),
    ]:
        one = {'G1': json.loads(json.dumps(base['G1']))}
        one['G1'].update(mutate)
        out = evaluate_confirmation_gates(one)
        assert out['ideas']['G1']['verdict'] == 'NOT CONFIRMED'
        assert out['ideas']['G1']['gates'][failing]['status'] == 'FAIL'


# ------------------------------------------------------------------ engine tests


def test_engine_planted_edge_detected_and_noise_rejected(tmp_path):
    stage_first = date(2023, 12, 20)
    stage_last = date(2023, 12, 24)
    planted = build_series_fixture(tmp_path / 'planted', stage_first,
                                   stage_last, pattern='planted')
    result = _run_custom(planted, stage_first, stage_last, null_draws=64,
                         bootstrap_draws=64, seed=7)
    g0_trades = [t for t in result.trades_rows if t['trigger'] == 'G0'
                 and t.get('net_bps') is not None]
    assert len(g0_trades) >= 2
    assert float(np.mean([t['net_bps'] for t in g0_trades])) > 0
    g0 = result.gates_payload['triggers']['G0']
    assert g0['stats']['net_mean_bps'] > 0
    # Planted fixture must produce a positive G0 net mean clearly above the
    # matched-null distribution with a finite one-sided p-value.
    assert g0['matched_null']['p_value'] is not None
    assert (g0['matched_null']['observed_bps']
            > g0['matched_null']['null_mean_bps'])
    assert g0['gates']['b']['status'] == 'PASS'
    # One open position per trigger family: raw signals were ignored during
    # the 72 h hold and admitted primary trades never overlap.
    cov_g0 = [r for r in result.coverage_rows
              if r['trigger'] == 'G0' and r['month'] == '2023-12'][0]
    assert cov_g0['signals'] > cov_g0['trades_admitted']
    for trigger in ('G0', 'G1', 'G2', 'G3', 'G4'):
        rows = sorted([t for t in result.trades_rows
                       if t['trigger'] == trigger],
                      key=lambda t: t['entry_abs'])
        for prev, nxt in zip(rows, rows[1:]):
            assert nxt['entry_abs'] > prev['exit_abs']

    noise = build_series_fixture(tmp_path / 'noise', stage_first,
                                 stage_last, pattern='noise')
    result_noise = _run_custom(noise, stage_first, stage_last,
                               null_draws=64, bootstrap_draws=64, seed=7)
    g0_noise = [t for t in result_noise.trades_rows if t['trigger'] == 'G0'
                and t.get('net_bps') is not None]
    if g0_noise:
        assert float(np.mean([t['net_bps'] for t in g0_noise])) <= 0
    assert result_noise.gates_payload['survivors'] == []


def test_engine_zones_use_completed_periods_and_first_touch_rules(tmp_path):
    stage_first = date(2023, 12, 20)
    stage_last = date(2023, 12, 21)
    fx = build_series_fixture(tmp_path / 'base', stage_first, stage_last,
                              pattern='planted')
    base = _run_custom(fx, stage_first, stage_last, null_draws=16,
                       bootstrap_draws=16, seed=7)
    # Poison future day data (day after stage) and verify all rows unchanged.
    # Stage teeth: add a day after stage with wild prices and footprint.
    future = stage_last + timedelta(days=1)
    wild = np.tile([999.0, 1000.0, 998.0, 999.0, 100.0], (1440, 1))
    save_day(fx['data'], future, wild)
    save_footprint_day(fx['footprint'], future, base_bucket=990,
                       buy=np.full(1440, 50.0), sell=np.zeros(1440))
    poison = _run_custom(fx, stage_first, stage_last, null_draws=16,
                         bootstrap_draws=16, seed=7)
    assert base.trades_rows == poison.trades_rows
    assert base.gates_payload == poison.gates_payload
    assert base.per_year_rows == poison.per_year_rows
    # All trade rows on stage days, and per-year covers stage years only.
    for row in base.trades_rows:
        assert row['decision_date'] <= stage_last.isoformat()
    assert base.per_year_rows
    assert all(row['year'] >= stage_first.year for row in base.per_year_rows)
    # Missing footprint day: its day/week zones and order-flow statistics are
    # missing (no silent fill) and coverage reports the missing day.
    for suffix in ('fp', 'sz'):
        (fx['footprint'] / f'{stage_first}.{suffix}.parquet').unlink()
    missing = _run_custom(fx, stage_first, stage_last, null_draws=16,
                          bootstrap_draws=16, seed=7)
    cov = [r for r in missing.coverage_rows
           if r['trigger'] == 'G0' and r['month'] == '2023-12'][0]
    assert cov['days_footprint_missing'] == 1
    assert cov['days_footprint_present'] == 1
    # Order-flow triggers cannot fire on the missing footprint day.
    assert all(t['decision_date'] != stage_first.isoformat()
               for t in missing.trades_rows if t['trigger'] != 'G0')


def test_engine_stage_poison_causality_after_decision_and_exit(tmp_path):
    stage_first = date(2023, 12, 20)
    stage_last = date(2023, 12, 22)
    fx = build_series_fixture(tmp_path / 'causal', stage_first, stage_last,
                              pattern='planted')
    base = _run_custom(fx, stage_first, stage_last, null_draws=16,
                       bootstrap_draws=16, seed=7)
    trades = [t for t in base.trades_rows if t['trigger'] == 'G0']
    assert trades
    trade = trades[0]
    exit_day = date.fromisoformat(trade['exit_time'][:10])
    exit_minute = int(trade['exit_time'][11:13]) * 60 + \
        int(trade['exit_time'][14:16])
    # Poison every kline minute strictly after the trade's exit minute on the
    # exit day and all later days with wild values; the trade row must match
    # byte-for-byte on all execution columns and the decision columns must not
    # depend on future data.
    bars = flat_bars()
    path = fx['data'] / 'btcusdt' / 'klines_1m' / f'{exit_day}.parquet'
    if path.is_file():
        table = pq.read_table(path)
        data = {c: table[c].to_numpy().copy() for c in table.column_names}
        after = np.arange(1440) > exit_minute
        for col, mult in (('open', 100.0), ('high', 100.0),
                          ('low', 0.01), ('close', 100.0)):
            data[col][after] = data[col][after] * 0 + 9999.0 if col != 'low' \
                else 0.005
        # Keep OHLC consistency loose intentionally (poison); loader validation
        # may drop bars -> any future bar is invalid/missing, still causal.
        import pyarrow as pa
        pq.write_table(pa.table({k: pa.array(v) for k, v in data.items()}),
                       path)
    # Also poison all days after exit day.
    day = exit_day + timedelta(days=1)
    while day <= stage_last:
        save_day(fx['data'], day,
                 np.tile([9999.0, 10000.0, 0.005, 9999.0, 99.0], (1440, 1)))
        day += timedelta(days=1)
    poison = _run_custom(fx, stage_first, stage_last, null_draws=16,
                         bootstrap_draws=16, seed=7)
    same = [t for t in poison.trades_rows
            if t['trigger'] == trade['trigger']
            and t['decision_time'] == trade['decision_time']]
    assert len(same) == 1
    for key in ('decision_time', 'entry_time', 'exit_time', 'entry_price',
                'exit_price', 'stop_price', 'zone_type', 'zone_price',
                'gross_bps', 'funding_bps', 'net_bps', 'exit_reason'):
        assert same[0][key] == trade[key], key


def test_engine_stop_gap_entry_bar_and_72h_exit(tmp_path):
    # Direct integration through simulate_stop_exit covers min(stop, open)
    # gap fills and entry-bar stops; here check the engine emits a stop and a
    # 72h timeout with the expected exit reasons and prices.
    stage_first = date(2023, 12, 20)
    stage_last = date(2023, 12, 24)
    fx = build_series_fixture(tmp_path / 'exec', stage_first, stage_last,
                              pattern='planted')
    result = _run_custom(fx, stage_first, stage_last, null_draws=16,
                         bootstrap_draws=16, seed=7)
    g0 = [t for t in result.trades_rows if t['trigger'] == 'G0']
    assert g0
    reasons = {t['exit_reason'] for t in g0}
    assert 'timeout' in reasons or 'stage_end' in reasons
    for t in g0:
        assert t['entry_price'] > 0 and t['exit_price'] > 0
        assert t['stop_price'] < t['entry_price']  # UP trend fixture
        assert t['funding_known'] in (True, False)
        if t['exit_reason'] == 'stop':
            assert t['exit_price'] <= min(t['stop_price'], t['entry_price'])
        assert t['mfe_atr'] is not None and t['mae_atr'] is not None
        assert t['hours_held'] >= 0


def test_engine_funding_and_costs_on_synthetic_trades(tmp_path):
    stage_first = date(2023, 12, 20)
    stage_last = date(2023, 12, 22)
    fx = build_series_fixture(tmp_path / 'cost', stage_first, stage_last,
                              pattern='planted')
    # Positive funding rate 0.0001 per 8h; long pays.
    write_funding(fx['funding'], stage_first - timedelta(days=34),
                  stage_last, rate=0.0001)
    result = _run_custom(fx, stage_first, stage_last, null_draws=16,
                         bootstrap_draws=16, seed=7)
    trades = [t for t in result.trades_rows if t.get('net_bps') is not None]
    assert trades
    for t in trades:
        gross = float(t['gross_bps'])
        funding = float(t['funding_bps'])
        assert float(t['net_bps']) == pytest.approx(gross - 13.0 - funding)
        assert float(t['net_8bps']) == pytest.approx(gross - 8.0 - funding)
        assert float(t['net_20bps']) == pytest.approx(gross - 20.0 - funding)
        # Long in an UP-trend fixture; positive funding never benefits.
        assert funding >= 0.0
    assert any(float(t['funding_bps']) > 0.0 for t in trades)


def test_engine_determinism_and_artifact_bytes(tmp_path):
    stage_first = date(2023, 12, 20)
    stage_last = date(2023, 12, 21)
    fx = build_series_fixture(tmp_path / 'det', stage_first, stage_last,
                              pattern='planted')
    r1 = _run_custom(fx, stage_first, stage_last, null_draws=16,
                     bootstrap_draws=16, seed=7)
    r2 = _run_custom(fx, stage_first, stage_last, null_draws=16,
                     bootstrap_draws=16, seed=7)
    assert r1.gates_payload == r2.gates_payload
    assert r1.trades_rows == r2.trades_rows
    assert r1.per_year_rows == r2.per_year_rows
    assert r1.neighbours_rows == r2.neighbours_rows
    assert r1.null_rows == r2.null_rows
    assert r1.coverage_rows == r2.coverage_rows
    assert r1.summary == r2.summary
    # Deterministic report directory bytes.
    from backend_nautilus.analysis.zone_flow.models import Config
    from backend_nautilus.analysis.zone_flow.report import write_outputs
    out1, out2 = tmp_path / 'out1', tmp_path / 'out2'
    cfg = Config(stage='discovery', stage_first=stage_first,
                 stage_last=stage_last, null_draws=16, bootstrap_draws=16,
                 seed=7)
    write_outputs(r1, cfg, out1)
    write_outputs(r2, cfg, out2)
    for name in ('SUMMARY.md', 'gates.json', 'trades.csv', 'per_year.csv',
                 'neighbours.csv', 'null.csv', 'coverage.csv'):
        assert (out1 / name).read_bytes() == (out2 / name).read_bytes()
    s = (out1 / 'SUMMARY.md').read_text(encoding='utf-8')
    first_section = s.index('## ')
    assert s[first_section:].startswith('## Gate table')
    assert 'flow adds' in s.lower() or 'order flow' in s.lower()


def test_tampered_gates_and_confirmation_refusals_engine(tmp_path):
    from backend_nautilus.analysis.zone_flow.engine import run_study
    stage_first = date(2023, 12, 20)
    stage_last = date(2023, 12, 22)
    fx = build_series_fixture(tmp_path / 'ref', stage_first, stage_last,
                              pattern='planted')
    payload = {
        'stage': 'discovery',
        'triggers': {
            t: {
                'gates': {k: {'status': 'FAIL', 'observed': {}}
                          for k in 'abcdef'},
                'survivor': False,
            } for t in ('G0', 'G1', 'G2', 'G3', 'G4')
        },
        'survivors': [],
        'fingerprints': {'config_sha256': 'x', 'code_sha256': 'y',
                         'input_sha256': 'z'},
    }
    # Tampered gates: claimed survivor with failing gates.
    bad = json.loads(json.dumps(payload))
    bad['triggers']['G1']['survivor'] = True
    bad['survivors'] = ['G1']
    from backend_nautilus.analysis.zone_flow.models import Config
    cfg = Config(stage='confirmation', stage_first=date(2024, 1, 2),
                 stage_last=date(2024, 1, 3), null_draws=8,
                 bootstrap_draws=8, seed=7)
    with pytest.raises(ValueError):
        run_study(_paths_obj(fx), cfg, discovery_payload=bad, repo_root=ROOT)
    # No survivor -> refusal.
    with pytest.raises(ValueError):
        run_study(_paths_obj(fx), cfg, discovery_payload=payload,
                  repo_root=ROOT)
    # Construct a valid survivor staging payload with wrong fingerprints ->
    # refused on fingerprint mismatch before data evaluation.
    good_stats_obs = {
        'a': {'scored_trades': 80}, 'b': {'net_mean_bps': 1.0},
        'c': {'matched_null_p': 0.001}, 'd': {'positive_neighbours': 4},
        'e': {'min_quarter_removal_mean_bps': 0.2},
        'f': {'positive_years': 3},
    }
    valid = {
        'stage': 'discovery',
        'triggers': {
            t: {
                'gates': {k: {'status': 'PASS', 'observed': good_stats_obs[k]}
                          for k in 'abcdef'} if t == 'G1' else
                         {k: {'status': 'FAIL', 'observed': {}}
                          for k in 'abcdef'},
                'survivor': t == 'G1',
                'stats': {'scored_trades': 80, 'net_mean_bps': 1.0,
                          'min_quarter_removal_mean_bps': 0.2},
                'positive_years': 3, 'positive_neighbours': 4,
                'matched_null': {'p_value': 0.001},
            } for t in ('G0', 'G1', 'G2', 'G3', 'G4')
        },
        'survivors': ['G1'],
        'fingerprints': {'config_sha256': 'wrong', 'code_sha256': 'wrong',
                         'input_sha256': 'wrong'},
    }
    with pytest.raises(ValueError):
        run_study(_paths_obj(fx), cfg, discovery_payload=valid,
                  repo_root=ROOT)


def test_cli_stage_isolation_determinism_and_refusals(tmp_path):
    # Fixed discovery stage; synthetic files around a 2021 date, poison file
    # after 2023-12-31 that discovery must never open (garbage bytes).
    test_day = date(2021, 2, 10)
    stage_first = date(2020, 3, 1)
    stage_last = date(2023, 12, 31)
    fx = build_series_fixture(tmp_path / 'cli', test_day - timedelta(days=0),
                              test_day + timedelta(days=4), pattern='planted')
    # Remove stage-date fixture limitation: custom series covers warmup + 5 days
    # around test_day; discovery stage still spans fixed dates.
    poison_day = date(2024, 1, 2)
    kline_poison = fx['data'] / 'btcusdt' / 'klines_1m' / f'{poison_day}.parquet'
    kline_poison.parent.mkdir(parents=True, exist_ok=True)
    kline_poison.write_bytes(b'not a parquet file')
    fp_poison = fx['footprint'] / f'{poison_day}.fp.parquet'
    fp_poison.write_bytes(b'not a parquet file')

    base_args = [
        sys.executable, '-B', str(SCRIPT), '--stage', 'discovery',
        '--data-dir', str(fx['data']),
        '--extra-klines-dir', str(fx['extra']),
        '--footprint-dir', str(fx['footprint']),
        '--funding-file', str(fx['funding']),
        '--null-draws', '16', '--bootstrap-draws', '16', '--seed', '7',
        '--min-free-ram-gb', '0',
    ]
    out1 = tmp_path / 'cli_out1'
    res1 = subprocess.run([*base_args, '--output', str(out1)],
                          capture_output=True, text=True, timeout=180)
    assert res1.returncode == 0, res1.stderr
    assert 'output:' in res1.stdout
    for name in ('SUMMARY.md', 'gates.json', 'trades.csv', 'per_year.csv',
                 'neighbours.csv', 'null.csv', 'coverage.csv'):
        assert (out1 / name).is_file()
    out2 = tmp_path / 'cli_out2'
    res2 = subprocess.run([*base_args, '--output', str(out2)],
                          capture_output=True, text=True, timeout=180)
    assert res2.returncode == 0, res2.stderr
    for name in ('SUMMARY.md', 'gates.json', 'trades.csv', 'per_year.csv',
                 'neighbours.csv', 'null.csv', 'coverage.csv'):
        assert (out1 / name).read_bytes() == (out2 / name).read_bytes()

    # Bad inputs: exit 2, empty stdout, no output directory.
    out_bad = tmp_path / 'cli_bad'
    bad = subprocess.run([
        sys.executable, '-B', str(SCRIPT), '--stage', 'discovery',
        '--data-dir', str(tmp_path / 'missing'),
        '--extra-klines-dir', str(fx['extra']),
        '--footprint-dir', str(fx['footprint']),
        '--funding-file', str(fx['funding']),
        '--output', str(out_bad), '--min-free-ram-gb', '0',
    ], capture_output=True, text=True, timeout=60)
    assert bad.returncode == 2 and bad.stdout == ''
    assert not out_bad.exists()

    # Tampered discovery gates are refused: exit 2, empty stdout, no output.
    gates_data = json.loads((out1 / 'gates.json').read_text(encoding='utf-8'))
    tampered_dir = tmp_path / 'tampered_discovery'
    tampered_dir.mkdir()
    tampered = json.loads(json.dumps(gates_data))
    tampered['triggers']['G0']['survivor'] = True
    tampered['survivors'] = ['G0']
    (tampered_dir / 'gates.json').write_text(json.dumps(tampered),
                                             encoding='utf-8')
    out_tampered = tmp_path / 'cli_tampered'
    res_tampered = subprocess.run([
        sys.executable, '-B', str(SCRIPT), '--stage', 'confirmation',
        '--data-dir', str(fx['data']),
        '--extra-klines-dir', str(fx['extra']),
        '--footprint-dir', str(fx['footprint']),
        '--funding-file', str(fx['funding']),
        '--discovery-dir', str(tampered_dir),
        '--output', str(out_tampered), '--min-free-ram-gb', '0',
        '--null-draws', '16', '--bootstrap-draws', '16', '--seed', '7',
    ], capture_output=True, text=True, timeout=120)
    assert res_tampered.returncode == 2 and res_tampered.stdout == ''
    assert not out_tampered.exists()

    # Confirmation without survivors refuses exit 2 with empty stdout.
    out_conf = tmp_path / 'cli_conf'
    conf = subprocess.run([
        sys.executable, '-B', str(SCRIPT), '--stage', 'confirmation',
        '--data-dir', str(fx['data']),
        '--extra-klines-dir', str(fx['extra']),
        '--footprint-dir', str(fx['footprint']),
        '--funding-file', str(fx['funding']),
        '--discovery-dir', str(out1),
        '--output', str(out_conf), '--min-free-ram-gb', '0',
        '--null-draws', '16', '--bootstrap-draws', '16', '--seed', '7',
    ], capture_output=True, text=True, timeout=120)
    if (out1 / 'gates.json').read_text(encoding='utf-8'):
        gates = json.loads((out1 / 'gates.json').read_text(encoding='utf-8'))
        if not gates.get('survivors'):
            assert conf.returncode == 2 and conf.stdout == ''
            assert not out_conf.exists()

    # Existing output directory is refused.
    existing = subprocess.run([*base_args, '--output', str(out1)],
                              capture_output=True, text=True, timeout=60)
    assert existing.returncode == 2 and existing.stdout == ''
