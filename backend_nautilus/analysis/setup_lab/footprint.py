"""Causal aggTrades footprint features, events and predeclared variants."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import math

import numpy as np
import pyarrow as pa

from .source import (
    FOOTPRINT_TFS as TFS, MINUTES, MINUTE_MS, MarketSource, start_ms,
)
from .volume_profile import BUCKET_WIDTH, complete_bars
from .market_profile import fit_mp_thresholds

FAMILY = 'footprint'
NAN = float('nan')
DAY = timedelta(days=1)
REL_VOLUME_DAYS = 20
LARGE_TRADE_PERCENTILE = 99.9
TAPE_PERCENTILE = 95.0
LOG_BIN_BASE = 1.0001
STACK_RATIO = 3.0
STACK_MIN_RUN = 3
ABSORB_ZONE_SHARE = 0.40
ABSORB_DELTA_SHARE = 0.20
ABSORB_CLOSE_OFF_EXTREME = 0.25
THIN_EXTREME_SHARE = 0.10
HEAVY_EXTREME_SHARE = 0.30
EXHAUST_MIN_RECLAIM = 0.25
LARGE_CLUSTER_MIN_COUNT = 3
PRIOR_VA_ATR_TOLERANCE = 0.5

FP_FILTERS = ('none', 'prior_va', 'vwap_side', 'vol_low', 'vol_high')
FP_EVENT_DEFS = (
    'absorb',
    'exhaust_thin',
    'exhaust_heavy',
    'exhaust_delta_dec',
    'unfinished_retest',
    'stacked_cont',
    'stacked_retest',
    'large_order_cont',
    'large_order_fade',
    'tape_accel_cont',
)


@dataclass(frozen=True, slots=True)
class FootprintThresholds:
    large_notional: float
    tps_p95: dict[int, float]
    rv_low: float
    rv_high: float


@dataclass(frozen=True, slots=True)
class FootprintVariant:
    name: str
    base: str
    filter: str


FP_VARIANTS = tuple(
    FootprintVariant(f'{base}_{flt}', base, flt)
    for base in FP_EVENT_DEFS for flt in FP_FILTERS
)
FP_BY_NAME = {variant.name: variant for variant in FP_VARIANTS}


def days(first: date, last: date):
    for i in range((last - first).days + 1):
        yield first + timedelta(days=i)


def stacked_centers(buckets: dict[int, tuple[float, float]] | dict[int, list[float]],
                    close: float = NAN, width: float = BUCKET_WIDTH,
                    ratio: float = STACK_RATIO,
                    min_run: int = STACK_MIN_RUN) -> tuple[float, float]:
    """Longest >=3-bucket diagonal imbalance run centers (buy, sell).

    Buy imbalance at bucket i: buy_i >= ratio * sell_{i-1} with sell_{i-1} > 0.
    Sell imbalance at bucket i: sell_i >= ratio * buy_{i+1} with buy_{i+1} > 0.
    Ties in run length choose the center nearest the bar close, then the lower center.
    """
    if not buckets:
        return NAN, NAN

    def center_of(run: list[int]) -> float:
        return (run[0] + run[-1] + 1) / 2.0 * width

    def pick(candidates: list[int]) -> float:
        if not candidates:
            return NAN
        runs: list[list[int]] = []
        for key in sorted(candidates):
            if runs and key == runs[-1][-1] + 1:
                runs[-1].append(key)
            else:
                runs.append([key])
        runs = [run for run in runs if len(run) >= min_run]
        if not runs:
            return NAN
        def rank(run: list[int]):
            center = center_of(run)
            dist = abs(center - close) if math.isfinite(close) else 0.0
            return -len(run), dist, center
        return center_of(min(runs, key=rank))

    buy_candidates: list[int] = []
    sell_candidates: list[int] = []
    for key in buckets:
        buy, sell = buckets[key]
        lower = buckets.get(key - 1)
        sell_below = lower[1] if lower is not None else 0.
        if buy > 0 and sell_below > 0 and buy >= ratio * sell_below:
            buy_candidates.append(int(key))
        upper = buckets.get(key + 1)
        buy_above = upper[0] if upper is not None else 0.
        if sell > 0 and buy_above > 0 and sell >= ratio * buy_above:
            sell_candidates.append(int(key))
    return pick(buy_candidates), pick(sell_candidates)


class FootprintState:
    """Trailing daily realized-vol history plus per-TF footprint bar state."""
    __slots__ = ('daily', 'history', 'prev_stack', 'prev_thin')

    def __init__(self, daily: list[tuple[float, float]] | None = None):
        self.daily = list(daily or [])
        self.history: dict[int, list[tuple[float, float, float]]] = {}
        self.prev_stack: dict[int, tuple[float, float]] = {}
        self.prev_thin: dict[int, tuple[float, float]] = {}
        self.reset_bars()

    def reset_bars(self) -> None:
        self.history = {tf: [] for tf in TFS}
        self.prev_stack = {tf: (NAN, NAN) for tf in TFS}
        self.prev_thin = {tf: (NAN, NAN) for tf in TFS}

    def rv_percentile(self) -> float:
        if len(self.daily) < REL_VOLUME_DAYS:
            return NAN
        ranges = [item[1] for item in self.daily[-REL_VOLUME_DAYS:]]
        if not all(math.isfinite(value) for value in ranges):
            return NAN
        latest = ranges[-1]
        return sum(1 for value in ranges if value <= latest) / float(len(ranges))

    def append_day(self, bars: np.ndarray) -> None:
        if complete_bars(bars, MINUTES):
            arr = np.asarray(bars, dtype=float)
            close = float(arr[-1, 3])
            high = float(arr[:, 1].max())
            low = float(arr[:, 2].min())
            range_rel = (high - low) / close if close > 0 else NAN
        else:
            close = NAN
            range_rel = NAN
        self.daily = (self.daily + [(close, range_rel)])[-REL_VOLUME_DAYS:]


def init_fp_state(source: MarketSource, first: date, safety_check=lambda: None) -> FootprintState:
    state = FootprintState([])
    for prior_day in days(first - timedelta(days=REL_VOLUME_DAYS), first - DAY):
        safety_check()
        state.append_day(source.day(prior_day).bars)
    return state


def _batched_arrays(source: MarketSource, day: date):
    batches = list(source.iter_agg_trade_batches(day))
    if not batches:
        return None
    price = np.concatenate([item[0] for item in batches])
    quantity = np.concatenate([item[1] for item in batches])
    timestamp = np.concatenate([item[2] for item in batches])
    buyer_maker = np.concatenate([item[3] for item in batches])
    return price, quantity, timestamp, buyer_maker


def fit_footprint_thresholds(source: MarketSource, first: date, last: date,
                             safety_check=lambda: None) -> FootprintThresholds:
    """Fit design-only large-trade notional, tape speed and volatility thresholds."""
    histogram: dict[int, int] = {}
    tape_counts: dict[int, list[float]] = {tf: [] for tf in TFS}
    log_base = math.log(LOG_BIN_BASE)
    for day in days(first, last):
        safety_check()
        path = source.footprint_path(day)
        if not path.is_file():
            source.record_footprint_status(day, 'missing')
            continue
        try:
            arrays = _batched_arrays(source, day)
        except (OSError, ValueError, pa.ArrowException):
            source.record_footprint_status(day, 'invalid')
            continue
        if arrays is None:
            price = quantity = timestamp = None
        else:
            price, quantity, timestamp, buyer_maker = arrays
        start = start_ms(day)
        day_hist: dict[int, int] = {}
        if price is not None and len(price):
            notional = price * quantity
            bins = np.floor(np.log(notional) / log_base).astype(np.int64)
            unique_bins, counts = np.unique(bins, return_counts=True)
            for key, count in zip(unique_bins.tolist(), counts.tolist()):
                day_hist[int(key)] = day_hist.get(int(key), 0) + int(count)
            for key, count in day_hist.items():
                histogram[key] = histogram.get(key, 0) + count
            minute = ((timestamp - start) // MINUTE_MS).astype(np.int64)
            for tf in TFS:
                bar = minute // tf
                counts_tf = np.bincount(bar, minlength=MINUTES // tf)
                tape_counts[tf].extend((counts_tf / (tf * 60.0)).tolist())
        else:
            for tf in TFS:
                tape_counts[tf].extend([0.0] * (MINUTES // tf))
        source.record_footprint_status(day, 'ok')

    large_notional = NAN
    total = sum(histogram.values())
    if total > 0:
        rank = max(1, int(math.ceil(LARGE_TRADE_PERCENTILE / 100.0 * total)))
        cumulative = 0
        for key in sorted(histogram):
            cumulative += histogram[key]
            if cumulative >= rank:
                large_notional = math.exp((key + 1) * log_base)
                break
    tps_p95: dict[int, float] = {}
    for tf in TFS:
        values = tape_counts[tf]
        if len(values) >= 2:
            quantile = float(np.quantile(np.asarray(values, dtype=float), TAPE_PERCENTILE / 100.0))
            tps_p95[tf] = quantile if math.isfinite(quantile) else NAN
        else:
            tps_p95[tf] = NAN
    mp = fit_mp_thresholds(source, first, last, safety_check)
    return FootprintThresholds(large_notional, tps_p95, mp.rv_low, mp.rv_high)


def unknown_bar_fields() -> tuple:
    """Frame footprint defaults for an unavailable day."""
    return (False, 0, NAN, NAN, NAN, NAN, 0, 0, NAN, NAN,
            NAN, NAN, NAN, NAN, NAN, NAN, NAN, NAN, NAN, NAN,
            False, False, NAN, NAN, NAN)


def footprint_bar_fields(fpday, tf: int, idx: int, high: float, low: float,
                         close: float, state: FootprintState,
                         rv: float) -> tuple:
    """Derive causal per-bar footprint fields and update per-TF history."""
    counts = int(fpday.counts[tf][idx])
    max_notional = float(fpday.max_notional[tf][idx])
    large_buy_count = int(fpday.large_buy_count[tf][idx])
    large_sell_count = int(fpday.large_sell_count[tf][idx])
    large_buy_notional = float(fpday.large_buy_notional[tf][idx])
    large_sell_notional = float(fpday.large_sell_notional[tf][idx])
    buckets = fpday.buckets[tf][idx]
    buy_total = sum(value[0] for value in buckets.values())
    sell_total = sum(value[1] for value in buckets.values())
    volume = buy_total + sell_total
    delta = buy_total - sell_total
    tps = counts / (tf * 60.0)

    if not (math.isfinite(high) and math.isfinite(low) and math.isfinite(close)) or high < low:
        state.history[tf] = []
        state.prev_stack[tf] = (NAN, NAN)
        state.prev_thin[tf] = (NAN, NAN)
        return (True, counts, volume, delta, tps, max_notional,
                large_buy_count, large_sell_count, large_buy_notional,
                large_sell_notional, NAN, NAN, NAN, NAN, NAN, NAN,
                NAN, NAN, NAN, NAN, False, False, NAN, NAN, rv)

    high_bucket = int(math.floor(high / BUCKET_WIDTH))
    low_bucket = int(math.floor(low / BUCKET_WIDTH))
    high_buy, high_sell = buckets.get(high_bucket, (0., 0.))
    low_buy, low_sell = buckets.get(low_bucket, (0., 0.))
    high_vol = high_buy + high_sell
    low_vol = low_buy + low_sell
    high_below_buy = buckets.get(high_bucket - 1, (0., 0.))[0]
    low_above_sell = buckets.get(low_bucket + 1, (0., 0.))[1]
    buy_high_zone = high_buy + high_below_buy
    sell_low_zone = low_sell + low_above_sell
    stack_buy, stack_sell = stacked_centers(buckets, close)

    prior_stack_buy, prior_stack_sell = state.prev_stack[tf]
    prior_thin_high, prior_thin_low = state.prev_thin[tf]
    history = state.history[tf]
    high_push = False
    low_push = False
    if len(history) >= 2 and all(math.isfinite(value) for value in
                                 (high, low, delta, *history[-1], *history[-2])):
        prev1, prev2 = history[-1], history[-2]
        high_push = (high > prev1[0] > prev2[0] and delta < prev1[2] < prev2[2])
        low_push = (low < prev1[1] < prev2[1] and delta > prev1[2] > prev2[2])

    thin_high = volume > 0 and high_vol <= THIN_EXTREME_SHARE * volume
    thin_low = volume > 0 and low_vol <= THIN_EXTREME_SHARE * volume
    state.prev_stack[tf] = (stack_buy, stack_sell)
    state.prev_thin[tf] = (high if thin_high else NAN, low if thin_low else NAN)
    if math.isfinite(delta):
        state.history[tf] = (history + [(float(high), float(low), float(delta))])[-2:]
    else:
        state.history[tf] = []
    return (True, counts, volume, delta, tps, max_notional,
            large_buy_count, large_sell_count, large_buy_notional,
            large_sell_notional, high_vol, low_vol,
            high_buy - high_sell, low_buy - low_sell,
            buy_high_zone, sell_low_zone,
            stack_buy, stack_sell,
            prior_stack_buy, prior_stack_sell,
            high_push, low_push, prior_thin_high, prior_thin_low, rv)


def _filter_ok(f, name: str, side: int, thresholds: FootprintThresholds | None,
               missing) -> bool:
    def unknown(label: str) -> bool:
        if missing is not None:
            missing[label] += 1
        return False

    if name == 'none':
        return True
    if name == 'prior_va':
        levels = (f.prior_vah, f.prior_val, f.prior_vpoc)
        if not (all(map(math.isfinite, (f.close, f.atr, *levels))) and f.atr > 0):
            return unknown(f'{FAMILY}_prior_va_unknown')
        return min(abs(f.close - level) for level in levels) <= PRIOR_VA_ATR_TOLERANCE * f.atr
    if name == 'vwap_side':
        if not (math.isfinite(f.day_vwap) and math.isfinite(f.close)):
            return unknown(f'{FAMILY}_vwap_unknown')
        return side * (f.close - f.day_vwap) > 0
    if name in ('vol_low', 'vol_high'):
        if (thresholds is None or not math.isfinite(thresholds.rv_low) or
                not math.isfinite(thresholds.rv_high) or
                not math.isfinite(f.fp_rv_percentile)):
            return unknown(f'{FAMILY}_rv_unknown')
        if name == 'vol_low':
            return f.fp_rv_percentile <= thresholds.rv_low
        return f.fp_rv_percentile >= thresholds.rv_high
    return False


def fp_raw_signals(f, thresholds: FootprintThresholds | None, missing=None):
    """Yield (variant_name, side, structural_cap, trigger_level) causally."""
    if not f.fp_valid:
        if missing is not None:
            missing[f'{FAMILY}_unknown'] += 1
        return
    required = (f.high, f.low, f.close, f.bar_open, f.fp_volume, f.fp_delta,
                f.fp_tps, f.fp_high_bucket_vol, f.fp_low_bucket_vol,
                f.fp_buy_high_zone, f.fp_sell_low_zone)
    if not all(map(math.isfinite, required)):
        if missing is not None:
            missing[f'{FAMILY}_bar_unknown'] += 1
        return
    volume = f.fp_volume
    delta = f.fp_delta
    rng = f.high - f.low
    base: list[tuple[str, int]] = []
    if volume > 0:
        if rng > 0:
            if (f.bar_open > f.close and delta <= -ABSORB_DELTA_SHARE * volume and
                    f.fp_sell_low_zone >= ABSORB_ZONE_SHARE * volume and
                    f.close - f.low >= ABSORB_CLOSE_OFF_EXTREME * rng):
                base.append(('absorb', 1))
            if (f.bar_open < f.close and delta >= ABSORB_DELTA_SHARE * volume and
                    f.fp_buy_high_zone >= ABSORB_ZONE_SHARE * volume and
                    f.high - f.close >= ABSORB_CLOSE_OFF_EXTREME * rng):
                base.append(('absorb', -1))
            if (f.fp_high_bucket_vol <= THIN_EXTREME_SHARE * volume and
                    f.high - f.close >= EXHAUST_MIN_RECLAIM * rng):
                base.append(('exhaust_thin', -1))
            if (f.fp_low_bucket_vol <= THIN_EXTREME_SHARE * volume and
                    f.close - f.low >= EXHAUST_MIN_RECLAIM * rng):
                base.append(('exhaust_thin', 1))
            if (f.fp_high_bucket_vol >= HEAVY_EXTREME_SHARE * volume and
                    f.high - f.close >= EXHAUST_MIN_RECLAIM * rng):
                base.append(('exhaust_heavy', -1))
            if (f.fp_low_bucket_vol >= HEAVY_EXTREME_SHARE * volume and
                    f.close - f.low >= EXHAUST_MIN_RECLAIM * rng):
                base.append(('exhaust_heavy', 1))
        if f.fp_exhaust_high_push:
            base.append(('exhaust_delta_dec', -1))
        if f.fp_exhaust_low_push:
            base.append(('exhaust_delta_dec', 1))
        if (math.isfinite(f.fp_prior_thin_high) and
                f.high >= f.fp_prior_thin_high and f.close < f.fp_prior_thin_high):
            base.append(('unfinished_retest', -1))
        if (math.isfinite(f.fp_prior_thin_low) and
                f.low <= f.fp_prior_thin_low and f.close > f.fp_prior_thin_low):
            base.append(('unfinished_retest', 1))
        if math.isfinite(f.fp_stack_buy_center):
            base.append(('stacked_cont', 1))
        if math.isfinite(f.fp_stack_sell_center):
            base.append(('stacked_cont', -1))
        if (math.isfinite(f.fp_prior_stack_buy_center) and
                f.low <= f.fp_prior_stack_buy_center and
                f.close > f.fp_prior_stack_buy_center):
            base.append(('stacked_retest', 1))
        if (math.isfinite(f.fp_prior_stack_sell_center) and
                f.high >= f.fp_prior_stack_sell_center and
                f.close < f.fp_prior_stack_sell_center):
            base.append(('stacked_retest', -1))
        buy_cluster = (f.fp_large_buy_count >= LARGE_CLUSTER_MIN_COUNT and
                       f.fp_large_buy_notional > f.fp_large_sell_notional)
        sell_cluster = (f.fp_large_sell_count >= LARGE_CLUSTER_MIN_COUNT and
                        f.fp_large_sell_notional > f.fp_large_buy_notional)
        if buy_cluster:
            base.append(('large_order_cont', 1))
            base.append(('large_order_fade', -1))
        if sell_cluster:
            base.append(('large_order_cont', -1))
            base.append(('large_order_fade', 1))
        if thresholds is None or not math.isfinite(thresholds.tps_p95.get(f.tf, NAN)):
            if missing is not None:
                missing[f'{FAMILY}_tape_threshold_unknown'] += 1
        elif f.fp_tps > thresholds.tps_p95[f.tf] and delta != 0:
            base.append(('tape_accel_cont', 1 if delta > 0 else -1))

    seen = set()
    for event, side in base:
        if (event, side) in seen:
            continue
        seen.add((event, side))
        cap = f.close + side * rng if rng > 0 else NAN
        trigger = f.low if side == 1 else f.high
        for variant in FP_VARIANTS:
            if variant.base != event:
                continue
            if not _filter_ok(f, variant.filter, side, thresholds, missing):
                continue
            yield variant.name, side, cap, trigger
