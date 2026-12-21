"""Causal signal-bar features constructed from completed minute slots."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import math
from typing import Iterator

import numpy as np

from .source import MarketDay, MarketSource, MINUTES, MINUTE_MS, start_ms
from .volume_profile import (
    BUCKET_WIDTH, NAKED_DAYS, REL_VOLUME_DAYS, VPState, complete_bars,
    first_touch_index, levels_from_bucket_volumes, profile_levels, taker_delta,
)
from .market_profile import (
    IB_MINUTES, MP_SESSIONS, MPState, SESSION_END, SESSION_START,
    bucket_volumes, day_type as mp_day_type, init_mp_state, poor_extremes,
    profile_shape, session_at, smoothed_extrema, value_area_migration,
)
from .footprint import (
    FootprintState, footprint_bar_fields, init_fp_state, unknown_bar_fields,
)

FP_FIELD_NAMES = (
    'fp_valid', 'fp_trades', 'fp_volume', 'fp_delta', 'fp_tps', 'fp_max_notional',
    'fp_large_buy_count', 'fp_large_sell_count', 'fp_large_buy_notional',
    'fp_large_sell_notional', 'fp_high_bucket_vol', 'fp_low_bucket_vol',
    'fp_delta_high', 'fp_delta_low', 'fp_buy_high_zone', 'fp_sell_low_zone',
    'fp_stack_buy_center', 'fp_stack_sell_center', 'fp_prior_stack_buy_center',
    'fp_prior_stack_sell_center', 'fp_exhaust_high_push', 'fp_exhaust_low_push',
    'fp_prior_thin_high', 'fp_prior_thin_low', 'fp_rv_percentile',
)

TFS = (5, 15, 60)
SESSIONS = (('asia', 0), ('europe', 480), ('us', 810))
DAY = timedelta(days=1)
NAN = float('nan')


def days(first: date, last: date) -> Iterator[date]:
    for i in range((last-first).days+1):
        yield first + timedelta(days=i)


@dataclass(slots=True)
class _ATR:
    count: int = 0
    atr: float = 0.
    close: float = NAN

    def update(self, high: float, low: float, close: float) -> float:
        if not math.isfinite(close):
            self.count, self.atr, self.close = 0, 0., NAN
            return NAN
        tr = high-low if not self.count else max(high-low, high-self.close, self.close-low)
        self.close = close
        self.count += 1
        self.atr += (tr-self.atr) / min(14, self.count)
        return self.atr if self.count >= 14 else NAN


@dataclass(frozen=True, slots=True)
class Frame:
    day: date
    minute: int
    tf: int
    high: float
    low: float
    close: float
    prev_close: float
    atr: float
    day_open: float
    prior_high: float
    prior_low: float
    vah: float
    val: float
    value_reentry: bool
    opening_ranges: tuple[tuple[str, float, float], ...]
    vwap: float
    sigma: float
    previous_move: float
    post_mark_move: float
    quarter_mark: bool
    funding_mark: bool
    # (price change, OI fractional change) at 1h and 4h.
    positioning: tuple[tuple[float, float], ...]
    ratio: float
    funding_window: str | None
    funding_rate: float
    bar_open: float
    prior_vah: float
    prior_val: float
    prior_vpoc: float
    dev_vah: float
    dev_val: float
    dev_vpoc: float
    naked_vpocs: tuple[float, ...]
    day_vwap: float
    bar_delta: float
    bar_rel_volume: float
    cvd_div_long: float
    cvd_div_short: float
    recent_closes: tuple[float, ...]
    mp_session: str = ''
    mp_session_end: int = 0
    mp_ib_high: float = NAN
    mp_ib_low: float = NAN
    mp_ib_ext1_high: float = NAN
    mp_ib_ext15_high: float = NAN
    mp_ib_ext1_low: float = NAN
    mp_ib_ext15_low: float = NAN
    mp_prior_day_type: str = ''
    mp_prior_day_shape: str = ''
    mp_prior_day_vah: float = NAN
    mp_prior_day_val: float = NAN
    mp_prior_day_vpoc: float = NAN
    mp_dev_vah: float = NAN
    mp_dev_val: float = NAN
    mp_dev_vpoc: float = NAN
    mp_va_migration: str = ''
    mp_prior_lvns: tuple[float, ...] = ()
    mp_prior_hvns: tuple[float, ...] = ()
    mp_prior_poor_high: float = NAN
    mp_prior_poor_low: float = NAN
    mp_weekly_vah: float = NAN
    mp_weekly_val: float = NAN
    mp_weekly_vpoc: float = NAN
    mp_prior_session_name: str = ''
    mp_prior_session_vah: float = NAN
    mp_prior_session_val: float = NAN
    mp_prior_session_vpoc: float = NAN
    mp_rv_percentile: float = NAN
    mp_daily_trend: float = NAN
    fp_valid: bool = False
    fp_trades: int = 0
    fp_volume: float = NAN
    fp_delta: float = NAN
    fp_tps: float = NAN
    fp_max_notional: float = NAN
    fp_large_buy_count: int = 0
    fp_large_sell_count: int = 0
    fp_large_buy_notional: float = NAN
    fp_large_sell_notional: float = NAN
    fp_high_bucket_vol: float = NAN
    fp_low_bucket_vol: float = NAN
    fp_delta_high: float = NAN
    fp_delta_low: float = NAN
    fp_buy_high_zone: float = NAN
    fp_sell_low_zone: float = NAN
    fp_stack_buy_center: float = NAN
    fp_stack_sell_center: float = NAN
    fp_prior_stack_buy_center: float = NAN
    fp_prior_stack_sell_center: float = NAN
    fp_exhaust_high_push: bool = False
    fp_exhaust_low_push: bool = False
    fp_prior_thin_high: float = NAN
    fp_prior_thin_low: float = NAN
    fp_rv_percentile: float = NAN


def value_area(bars: np.ndarray) -> tuple[float, float]:
    """Approximate prior-day 70% VP on $25 bins; allocate minute volume at HLC/3."""
    if len(bars) != MINUTES or not np.isfinite(bars[:, 0]).all() or bars[:, 4].sum() <= 0:
        return NAN, NAN
    indexes = np.floor(bars[:, 1:4].mean(axis=1)/25).astype(np.int64)
    # Sparse bins avoid allocating memory proportional to an input price outlier.
    volumes = {}
    for index, volume in zip(indexes, bars[:, 4]):
        volumes[index] = volumes.get(index, 0.) + volume
    low = high = min(volumes, key=lambda k: (-volumes[k], k))
    total, goal = volumes[low], .7 * float(bars[:, 4].sum())
    positive = sorted(k for k, v in volumes.items() if v > 0)
    center = positive.index(low)
    left, right = center-1, center+1
    while total < goal:
        l = volumes[positive[left]] if left >= 0 and positive[left] == low-1 else 0.
        r = volumes[positive[right]] if right < len(positive) and positive[right] == high+1 else 0.
        if l > 0 and l >= r:
            low = positive[left]
            total += l
            left -= 1
        elif r > 0:
            high = positive[right]
            total += r
            right += 1
        elif left >= 0:
            low = positive[left]
            total += volumes[low]
            left -= 1
        elif right < len(positive):
            high = positive[right]
            total += volumes[high]
            right += 1
        else:
            break
    return (high+1)*25., low*25.


def _positioning(t, u, bars, oi, good_prices, good_oi) -> tuple[tuple[float, float], ...]:
    result = []
    for minutes in (60, 240):
        back = t-minutes-1
        oldest_oi = u-minutes//5
        price_move = (float(bars[t-1, 3]-bars[back, 3])
                      if good_prices[t]-good_prices[back] == minutes+1 else NAN)
        oi_move = (float(oi[u]/oi[oldest_oi]-1)
                   if good_oi[u+1]-good_oi[oldest_oi] == minutes//5+1 else NAN)
        result.append((price_move, oi_move))
    return tuple(result)


def _ohlc(bars: np.ndarray, tf: int) -> tuple[np.ndarray, ...]:
    return (bars[:, 1].reshape(-1, tf).max(axis=1), bars[:, 2].reshape(-1, tf).min(axis=1),
            bars[tf-1::tf, 3])


def session_moments(bars):
    """VWAP moments and opening ranges for the active UTC sessions."""
    moments = np.full((MINUTES, 2), np.nan)
    ranges = {}
    for idx, (name, start) in enumerate(SESSIONS):
        end = SESSIONS[idx+1][1] if idx+1 < len(SESSIONS) else MINUTES
        values = bars[start:end]
        # Center prices to keep the second moment numerically stable.
        center = values[0, 0]
        price = values[:, 1:4].mean(axis=1)-center
        weights = values[:, 4].cumsum()
        with np.errstate(divide='ignore', invalid='ignore'):
            mean = (price*values[:, 4]).cumsum()/weights
            var = ((price**2*values[:, 4]).cumsum()/weights-mean**2).clip(min=0)
        moments[start:end, 0] = mean+center
        moments[start:end, 1] = var**.5
        for width in (30, 60):
            opening = values[:width]
            ranges[(name, start, end, width)] = (float(opening[:, 1].max()), float(opening[:, 2].min()))
    return moments, ranges


def _trailing_volume_averages(volume_days: list[np.ndarray], tf: int) -> np.ndarray:
    """Trailing 20-day mean of the same UTC clock slot TF-bar volume."""
    full = np.full(MINUTES, math.nan)
    if len(volume_days) < REL_VOLUME_DAYS:
        return full
    total = np.zeros(MINUTES - tf + 1)
    for arr in volume_days[-REL_VOLUME_DAYS:]:
        arr = np.asarray(arr, dtype=float)
        if len(arr) != MINUTES:
            return full
        finite = np.isfinite(arr)
        bad = np.r_[0, np.cumsum(~finite)]
        csum = np.r_[0, np.cumsum(np.where(finite, arr, 0.))]
        rolling = csum[tf:] - csum[:-tf]
        bad_count = bad[tf:] - bad[:-tf]
        rolling = np.where(bad_count == 0, rolling, np.nan)
        total = total + rolling
    avg = total / len(volume_days)
    avg = np.where(np.isfinite(avg) & (avg > 0), avg, np.nan)
    full[tf-1:] = avg
    return full


def _init_vp_state(source: MarketSource, first: date, safety_check) -> VPState:
    """Preload 20 prior days of volume and reconcile naked VPOCs causally."""
    volume_days = []
    candidates: list[list] = []
    for prior_day in days(first-timedelta(days=REL_VOLUME_DAYS), first-DAY):
        safety_check()
        market = source.day(prior_day)
        bars = market.bars
        volume_days.append(bars[:, 4].copy())
        day_abs = prior_day.toordinal() * MINUTES
        candidates = [c for c in candidates
                      if c[0] >= prior_day - timedelta(days=NAKED_DAYS) and
                      c[0] < prior_day and c[2] is None]
        for candidate in candidates:
            idx = first_touch_index(bars[:, 2], bars[:, 1], candidate[1])
            if idx is not None:
                candidate[2] = day_abs + idx
        if complete_bars(bars, MINUTES):
            _, _, vpoc = profile_levels(bars)
            if math.isfinite(vpoc):
                candidates.append([prior_day, vpoc, None])
    candidates = [c for c in candidates
                  if c[0] >= first - timedelta(days=NAKED_DAYS) and
                  c[0] < first and c[2] is None]
    return VPState(volume_days[-REL_VOLUME_DAYS:], candidates)


def iter_features(source: MarketSource, first: date, last: date, *, safety_check=lambda: None,
                  vp_levels: bool = False, mp_structure: bool = False,
                  footprint: bool = False, footprint_thresholds=None) -> Iterator[Frame]:
    """Yield features in chronological close order; previous UTC day seeds ATR."""
    atr_states = {tf: _ATR() for tf in TFS}
    previous = source.day(first-DAY)
    for tf, state in atr_states.items():
        for high, low, close in zip(*_ohlc(previous.bars, tf)):
            state.update(float(high), float(low), float(close) if math.isfinite(high) else NAN)
    use_vp = vp_levels or footprint
    vp_state = _init_vp_state(source, first, safety_check) if use_vp else None
    mp_state = init_mp_state(source, first, safety_check) if mp_structure else None
    fp_state = init_fp_state(source, first, safety_check) if footprint else None
    fp_large = None
    if (footprint and footprint_thresholds is not None and
            math.isfinite(getattr(footprint_thresholds, 'large_notional', NAN))):
        fp_large = float(footprint_thresholds.large_notional)
    for day in days(first, last):
        safety_check()
        market = source.day(day)
        if vp_state is not None:
            vp_state.candidates = [c for c in vp_state.candidates
                                   if c[0] >= day - timedelta(days=NAKED_DAYS) and
                                   c[0] < day and c[2] is None]
        yield from _day_frames(source, day, previous, market, atr_states, vp_state,
                               mp_state, fp_state, footprint, fp_large)
        if vp_state is not None:
            if complete_bars(market.bars, MINUTES):
                _, _, vpoc = profile_levels(market.bars)
                if math.isfinite(vpoc):
                    vp_state.candidates.append([day, vpoc, None])
            vp_state.volume_days = (vp_state.volume_days + [market.bars[:, 4].copy()])[-REL_VOLUME_DAYS:]
        if mp_state is not None:
            mp_state.append_day(market.bars)
        if fp_state is not None:
            fp_state.append_day(market.bars)
        previous = market


def _day_frames(source: MarketSource, day: date, previous: MarketDay, market: MarketDay,
                atr_states: dict[int, _ATR], vp_state: VPState | None = None,
                mp_state: MPState | None = None, fp_state: FootprintState | None = None,
                footprint: bool = False,
                fp_large: float | None = None) -> Iterator[Frame]:
    bars = np.concatenate((previous.bars, market.bars))
    oi = np.concatenate((previous.oi, market.oi))
    good_prices = np.r_[0, np.cumsum(np.isfinite(bars[:, 0]))]
    good_oi = np.r_[0, np.cumsum(np.isfinite(oi))]
    prior_high, prior_low = float(previous.bars[:, 1].max()), float(previous.bars[:, 2].min())
    vah, val = value_area(previous.bars)
    moments, ranges = session_moments(market.bars)
    day_open = float(market.bars[0, 0])
    seen_reentry = set()
    stamp = start_ms(day)
    vp = vp_state is not None
    mp = mp_state is not None
    fp = footprint
    if fp:
        fp_day = source.footprint(day, fp_large)
        fp_rv = fp_state.rv_percentile()
        if fp_day is None:
            fp_state.reset_bars()
    if mp:
        bars_day = market.bars
        if complete_bars(previous.bars, MINUTES):
            mp_prior_vah, mp_prior_val, mp_prior_vpoc = profile_levels(previous.bars)
            prior_buckets = bucket_volumes(previous.bars)
            mp_prior_lvns, mp_prior_hvns = smoothed_extrema(prior_buckets)
            mp_prior_poor_high, mp_prior_poor_low = poor_extremes(previous.bars)
            mp_prior_day_type = mp_day_type(previous.bars)
            prev_high = float(previous.bars[:, 1].max())
            prev_low = float(previous.bars[:, 2].min())
            mp_prior_day_shape = profile_shape(mp_prior_vpoc, prev_low, prev_high)
        else:
            mp_prior_vah = mp_prior_val = mp_prior_vpoc = NAN
            mp_prior_lvns = mp_prior_hvns = ()
            mp_prior_poor_high = mp_prior_poor_low = NAN
            mp_prior_day_type = mp_prior_day_shape = ''
        mp_weekly_vah, mp_weekly_val, mp_weekly_vpoc = mp_state.weekly_levels()
        mp_rv = mp_state.rv_percentile()
        mp_trend = mp_state.trend_sign()
        prev_us = profile_levels(previous.bars[780:1260])
        cur_asia = profile_levels(market.bars[0:480])
        cur_europe = profile_levels(market.bars[480:780])
        prior_session_levels = {'asia': prev_us, 'europe': cur_asia, 'us': cur_europe}
        ib_levels: dict[str, tuple[float, float, float, float, float, float]] = {}
        for name, start, _end in MP_SESSIONS:
            ib = market.bars[start:start + IB_MINUTES]
            if (len(ib) == IB_MINUTES and np.isfinite(ib[:, :4]).all() and
                    float(ib[:, 1].max()) > float(ib[:, 2].min())):
                ib_hi = float(ib[:, 1].max())
                ib_lo = float(ib[:, 2].min())
                span = ib_hi - ib_lo
                ib_levels[name] = (ib_hi, ib_lo, ib_hi + span, ib_hi + 1.5 * span,
                                   ib_lo - span, ib_lo - 1.5 * span)
            else:
                ib_levels[name] = (NAN, NAN, NAN, NAN, NAN, NAN)
        mp_dev_buckets: dict[int, float] = {}
        mp_dev_total = 0.
        mp_dev_invalid = False
        mp_dev_vah = mp_dev_val = mp_dev_vpoc = NAN
        mp_va_migration = ''
    if vp or mp:
        close_history = {tf: [] for tf in TFS}
    if vp:
        bars_day = market.bars
        if complete_bars(previous.bars, MINUTES):
            prior_vah, prior_val, prior_vpoc = profile_levels(previous.bars)
        else:
            prior_vah = prior_val = prior_vpoc = NAN
        rel_avgs = {tf: _trailing_volume_averages(vp_state.volume_days, tf) for tf in TFS}
        volumes = bars_day[:, 4]
        deltas = taker_delta(volumes, market.taker_buy)
        finite_delta = np.isfinite(deltas)
        bad_delta_prefix = np.cumsum(~finite_delta)
        cvd_cum = np.cumsum(np.where(finite_delta, deltas, 0.))
        highs, lows = bars_day[:, 1], bars_day[:, 2]
        price_ok = np.isfinite(bars_day[:, :4]).all(axis=1)
        bad_price_prefix = np.cumsum(~price_ok)
        high_cum = np.maximum.accumulate(np.where(np.isfinite(highs), highs, 0.))
        low_cum = np.minimum.accumulate(np.where(np.isfinite(lows), lows, 0.))
        cvd_min_cum = np.minimum.accumulate(cvd_cum)
        cvd_max_cum = np.maximum.accumulate(cvd_cum)
        bar_ok = np.isfinite(bars_day[:, :5]).all(axis=1)
        bad_bar_prefix = np.cumsum(~bar_ok)
        typical = np.where(bar_ok, (highs + lows + bars_day[:, 3]) / 3., 0.)
        cum_vol = np.cumsum(np.where(bar_ok, volumes, 0.))
        cum_pv = np.cumsum(np.where(bar_ok, volumes * typical, 0.))
        dev_buckets: dict[int, float] = {}
        dev_total = 0.
        dev_invalid = False
        day_abs = day.toordinal() * MINUTES
    for minute in range(5, MINUTES+1, 5):
        if mp:
            for idx in range(minute - 5, minute):
                row = bars_day[idx]
                if not np.isfinite(row[:5]).all() or row[4] < 0:
                    mp_dev_invalid = True
                else:
                    volume = float(row[4])
                    typical_price = float((row[1] + row[2] + row[3]) / 3.)
                    bucket = int(math.floor(typical_price / BUCKET_WIDTH))
                    mp_dev_buckets[bucket] = mp_dev_buckets.get(bucket, 0.) + volume
                    mp_dev_total += volume
            if mp_dev_invalid or mp_dev_total <= 0:
                mp_dev_vah = mp_dev_val = mp_dev_vpoc = NAN
                mp_va_migration = ''
            else:
                mp_dev_vah, mp_dev_val, mp_dev_vpoc = levels_from_bucket_volumes(
                    mp_dev_buckets, BUCKET_WIDTH)
                mp_va_migration = value_area_migration(
                    mp_dev_val, mp_dev_vah, mp_prior_val, mp_prior_vah)
        if vp:
            for idx in range(minute-5, minute):
                row = bars_day[idx]
                if not np.isfinite(row[:5]).all() or row[4] < 0:
                    dev_invalid = True
                else:
                    volume = float(row[4])
                    typical_price = float((row[1] + row[2] + row[3]) / 3.)
                    bucket = int(math.floor(typical_price / BUCKET_WIDTH))
                    dev_buckets[bucket] = dev_buckets.get(bucket, 0.) + volume
                    dev_total += volume
            if dev_invalid or dev_total <= 0:
                dev_vah = dev_val = dev_vpoc = NAN
            else:
                dev_vah, dev_val, dev_vpoc = levels_from_bucket_volumes(dev_buckets, BUCKET_WIDTH)
            block_lows = bars_day[minute-5:minute, 2]
            block_highs = bars_day[minute-5:minute, 1]
            for candidate in vp_state.candidates:
                if candidate[2] is None:
                    hits = np.flatnonzero(
                        np.isfinite(block_lows) & np.isfinite(block_highs) &
                        (block_lows <= candidate[1]) & (candidate[1] <= block_highs))
                    if len(hits):
                        candidate[2] = day_abs + (minute-5 + int(hits[0]))
        t = MINUTES + minute
        # Observe positioning strictly before the next 1m open, never a later sample.
        u = (t-1)//5
        ratio = float(market.ratio[(minute-1)//5])
        positioning = _positioning(t, u, bars, oi, good_prices, good_oi)
        settlement = (minute//480)*480
        since = minute-settlement
        if 0 < since <= 60:
            phase, known_mark = 'post', settlement
        elif since == 0 or since >= 420:
            phase, known_mark = 'pre', settlement-480 if since == 0 else settlement
        else:
            phase, known_mark = None, None
        funding = NAN if known_mark is None else source.funding.get(stamp+known_mark*MINUTE_MS, NAN)
        for tf in TFS:
            if minute % tf:
                continue
            arr = bars[t-tf:t]
            high, low = float(arr[:, 1].max()), float(arr[:, 2].min())
            close = float(arr[-1, 3]) if math.isfinite(high) else NAN
            atr = atr_states[tf].update(high, low, close)
            prev = float(bars[t-tf-1, 3])
            reentry = (tf not in seen_reentry and (day_open > vah or day_open < val) and
                       val <= close <= vah and good_prices[t]-good_prices[MINUTES] == minute)
            if reentry:
                seen_reentry.add(tf)
            session_ranges = tuple((f'{name}_{width}', hi, lo)
                                   for (name, a, b, width), (hi, lo) in ranges.items()
                                   if minute > a+width and minute <= b)
            prev_move = (float(prev-bars[t-2*tf, 0])
                         if good_prices[t-tf]-good_prices[t-2*tf] == tf else NAN)
            if vp:
                p = minute - tf
                bar_open = float(arr[0, 0])
                naked_vpocs = tuple(sorted({
                    float(c[1]) for c in vp_state.candidates
                    if c[2] is None or c[2] >= day_abs + p}))
                delta_slice = deltas[p:minute]
                if len(delta_slice) == tf and np.isfinite(delta_slice).all():
                    bar_delta = float(delta_slice.sum())
                else:
                    bar_delta = NAN
                volume_slice = volumes[p:minute]
                rel_avg = rel_avgs[tf][minute-1]
                if (len(volume_slice) == tf and np.isfinite(volume_slice).all() and
                        math.isfinite(rel_avg) and rel_avg > 0):
                    bar_rel_volume = float(volume_slice.sum()) / float(rel_avg)
                else:
                    bar_rel_volume = NAN
                if (bad_bar_prefix[minute-1] == 0 and cum_vol[minute-1] > 0 and
                        math.isfinite(cum_pv[minute-1])):
                    day_vwap = float(cum_pv[minute-1] / cum_vol[minute-1])
                else:
                    day_vwap = NAN
                if (p >= 1 and bad_price_prefix[minute-1] == 0 and
                        bad_delta_prefix[minute-1] == 0):
                    prior_high_cvd = float(high_cum[p-1])
                    prior_low_cvd = float(low_cum[p-1])
                    cvd_end = float(cvd_cum[minute-1])
                    prior_cvd_min = float(cvd_min_cum[p-1])
                    prior_cvd_max = float(cvd_max_cum[p-1])
                    cvd_div_long = 1. if low < prior_low_cvd and cvd_end >= prior_cvd_min else 0.
                    cvd_div_short = 1. if high > prior_high_cvd and cvd_end <= prior_cvd_max else 0.
                else:
                    cvd_div_long = cvd_div_short = NAN
            else:
                bar_open = float(arr[0, 0]) if mp else NAN
                prior_vah = prior_val = prior_vpoc = NAN
                dev_vah = dev_val = dev_vpoc = NAN
                naked_vpocs = ()
                day_vwap = bar_delta = bar_rel_volume = NAN
                cvd_div_long = cvd_div_short = NAN
            if vp or mp:
                recent_closes = tuple(close_history[tf][-3:])
                close_history[tf].append(close)
            else:
                recent_closes = ()
            if mp:
                mp_session = session_at(minute)
                mp_session_end = SESSION_END.get(mp_session, 0)
                if mp_session and minute >= SESSION_START[mp_session] + IB_MINUTES:
                    (mp_ib_high, mp_ib_low, mp_ib_ext1_high, mp_ib_ext15_high,
                     mp_ib_ext1_low, mp_ib_ext15_low) = ib_levels[mp_session]
                else:
                    mp_ib_high = mp_ib_low = mp_ib_ext1_high = mp_ib_ext15_high = NAN
                    mp_ib_ext1_low = mp_ib_ext15_low = NAN
                if mp_session:
                    ps_name = {'asia': 'us', 'europe': 'asia', 'us': 'europe'}[mp_session]
                    mp_prior_session_name = ps_name
                    mp_prior_session_vah, mp_prior_session_val, mp_prior_session_vpoc = (
                        prior_session_levels[mp_session])
                else:
                    mp_prior_session_name = ''
                    mp_prior_session_vah = mp_prior_session_val = mp_prior_session_vpoc = NAN
                mp_fields = (mp_session, mp_session_end, mp_ib_high, mp_ib_low,
                             mp_ib_ext1_high, mp_ib_ext15_high, mp_ib_ext1_low, mp_ib_ext15_low,
                             mp_prior_day_type, mp_prior_day_shape, mp_prior_vah, mp_prior_val,
                             mp_prior_vpoc, mp_dev_vah, mp_dev_val, mp_dev_vpoc,
                             mp_va_migration, mp_prior_lvns, mp_prior_hvns,
                             mp_prior_poor_high, mp_prior_poor_low, mp_weekly_vah,
                             mp_weekly_val, mp_weekly_vpoc, mp_prior_session_name,
                             mp_prior_session_vah, mp_prior_session_val,
                             mp_prior_session_vpoc, mp_rv, mp_trend)
            else:
                mp_fields = ()
            if fp:
                if fp_day is None:
                    fp_fields = unknown_bar_fields()
                else:
                    fp_fields = footprint_bar_fields(
                        fp_day, tf, minute // tf - 1, high, low, close, fp_state, fp_rv)
                fp_kwargs = dict(zip(FP_FIELD_NAMES, fp_fields))
            else:
                fp_kwargs = {}
            yield Frame(day, minute, tf, high, low, close, prev, atr, day_open, prior_high,
                        prior_low, vah, val, reentry, session_ranges, *map(float, moments[minute-1]),
                        prev_move, close-float(arr[0, 0]), tf < 60 and (minute-tf)%15 == 0,
                        tf < 60 and (minute-tf)%480 == 0, positioning, ratio, phase, funding,
                        bar_open, prior_vah, prior_val, prior_vpoc, dev_vah, dev_val, dev_vpoc,
                        naked_vpocs, day_vwap, bar_delta, bar_rel_volume, cvd_div_long,
                        cvd_div_short, recent_closes, *mp_fields, **fp_kwargs)