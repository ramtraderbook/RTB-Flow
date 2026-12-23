"""Causal L2 zone-trigger events and variants for the Setup Lab research family."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
import math
from pathlib import Path
from typing import Iterator

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
from pyarrow import types as arrow_types
import pyarrow.parquet as pq

from .source import (
    AGG_COLUMNS, FOOTPRINT_BATCH_SIZE, MINUTES, MINUTE_MS, MarketSource, start_ms,
)
from .volume_profile import complete_bars, profile_levels

FAMILY = 'l2_zone_trigger'
ZONES = ('val', 'vah', 'vpoc')
TRIGGERS = ('none', 'absorb', 'pull', 'stack', 'imbalance', 'absorb_pull')
VARIANTS = tuple(f'{zone}_{trigger}' for zone in ZONES for trigger in TRIGGERS)
DAY = timedelta(days=1)

HISTORY_MS = 120_000
REQUIRED_SECONDS = 60
ABSORB_QUANTILE = 0.8
OWN_DEPTH_KEEP_MIN = 0.70
PULL_DEPTH_KEEP_MAX = 0.70
STACK_DEPTH_RATIO_MIN = 1.30
IMBALANCE_MIN = 0.30
BPS = 10_000.0
DECISION_TOLERANCE_MS = 1000
ZONE_SIDES = (('val', 1), ('vah', -1), ('vpoc', 1), ('vpoc', -1))

TRIGGER_COLUMNS = (
    'ts_ms', 'usable', 'mid', 'spread_bps',
    'bid_depth_10bps', 'ask_depth_10bps', 'imbalance_10bps',
    'bid_depth_10bps_change_60s', 'ask_depth_10bps_change_60s',
)


@dataclass(frozen=True, slots=True)
class L2ZoneThresholds:
    absorb_volume: float


def _days(first: date, last: date) -> Iterator[date]:
    for offset in range((last - first).days + 1):
        yield first + timedelta(days=offset)


def decision_ms(day: date, minute: int) -> int:
    """S5 decision cutoff T: exclusive end of the 1m bar."""
    return start_ms(day) + minute * MINUTE_MS


def sampling_ms(day: date, minute: int) -> int:
    """Last whole-second L2 sample at or before T - 1 s."""
    return decision_ms(day, minute) - DECISION_TOLERANCE_MS


def zone_events(previous_bars: np.ndarray,
                day_bars: np.ndarray) -> list[tuple[int, str, int]]:
    """S5 zone events from the prior complete UTC day's VAH/VAL/VPOC."""
    if not complete_bars(previous_bars, MINUTES):
        return []
    vah, val, vpoc = profile_levels(previous_bars)
    bars = np.asarray(day_bars, dtype=float)
    events: list[tuple[int, str, int]] = []
    for index in range(min(len(bars), MINUTES)):
        row = bars[index]
        if not np.isfinite(row[:4]).all():
            continue
        bar_open, high, low = float(row[0]), float(row[1]), float(row[2])
        minute = index + 1
        if math.isfinite(val) and low <= val <= high:
            events.append((minute, 'val', 1))
        if math.isfinite(vah) and low <= vah <= high:
            events.append((minute, 'vah', -1))
        if math.isfinite(vpoc) and low <= vpoc <= high:
            if bar_open > vpoc:
                events.append((minute, 'vpoc', 1))
            elif bar_open < vpoc:
                events.append((minute, 'vpoc', -1))
    return events


def merge_windows(windows: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge inclusive [start, end] windows that overlap or are adjacent seconds."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(windows):
        if merged and start <= merged[-1][1] + 1000:
            left, right = merged[-1]
            merged[-1] = (left, max(right, end))
        else:
            merged.append((start, end))
    return merged


def event_windows(previous_bars: np.ndarray, day_bars: np.ndarray,
                  day: date) -> list[tuple[int, int]]:
    """S7 merged feature windows: 120 s history before each decision second."""
    windows = [(sampling_ms(day, minute) - HISTORY_MS, sampling_ms(day, minute))
               for minute, _zone, _side in zone_events(previous_bars, day_bars)]
    return merge_windows(windows)


def load_l2_day(l2_dir: Path, day: date) -> dict[int, dict] | None:
    """Load one day's S7 feature rows keyed by ts_ms; missing day returns None."""
    path = Path(l2_dir) / f'{day.isoformat()}.parquet'
    if not path.is_file():
        return None
    with pq.ParquetFile(path) as reader:
        names = set(reader.schema_arrow.names)
        missing = set(TRIGGER_COLUMNS) - names
        if missing:
            raise ValueError(f'{path}: missing L2 feature columns {sorted(missing)}')
        table = reader.read(columns=list(TRIGGER_COLUMNS), use_threads=False)
    rows: dict[int, dict] = {}
    for record in table.to_pylist():
        ts_ms = int(record['ts_ms'])
        record['ts_ms'] = ts_ms
        record['usable'] = bool(record['usable'])
        rows[ts_ms] = record
    return rows


def _admitted(rows: dict[int, dict] | None, decision_ts_ms: int) -> bool:
    if rows is None:
        return False
    for offset in range(REQUIRED_SECONDS):
        row = rows.get(decision_ts_ms - offset * 1000)
        if row is None or not row['usable']:
            return False
    return True


@dataclass(frozen=True, slots=True)
class _AggDay:
    volumes: tuple[np.ndarray, np.ndarray] | None
    first_invalid_ms: int | None


def _aggressive_day(source: MarketSource, day: date) -> _AggDay:
    """Stream one day of aggTrades with causal per-row validation.

    Rows before the day's first invalid row still contribute per-second
    aggressive BUY/SELL quantity. Invalid rows are located by timestamp so a
    malformed row only affects events whose decision cutoff reaches or follows
    it. Structural/schema errors leave the day's volume unknown.
    """
    cache = getattr(source, '_l2_agg_cache', None)
    if cache is None:
        cache = {}
        setattr(source, '_l2_agg_cache', cache)
    if day in cache:
        return cache[day]
    result = _AggDay(None, None)
    path = source.footprint_path(day)
    if path.is_file():
        try:
            with pq.ParquetFile(path) as reader:
                schema = reader.schema_arrow
                if not set(AGG_COLUMNS).issubset(schema.names):
                    raise ValueError('missing aggTrades columns')
                for name in ('price', 'quantity'):
                    kind = schema.field(name).type
                    if not (arrow_types.is_integer(kind) or arrow_types.is_floating(kind)):
                        raise ValueError('invalid aggTrades numeric column')
                if not arrow_types.is_integer(schema.field('timestamp').type):
                    raise ValueError('invalid aggTrades timestamp column')
                if not arrow_types.is_boolean(schema.field('is_buyer_maker').type):
                    raise ValueError('invalid aggTrades maker column')
                length = MINUTES * 60
                buy = np.zeros(length, dtype=np.float64)
                sell = np.zeros(length, dtype=np.float64)
                start = start_ms(day)
                end = start + MINUTES * MINUTE_MS
                first_invalid = None
                for batch in reader.iter_batches(
                        batch_size=FOOTPRINT_BATCH_SIZE, columns=list(AGG_COLUMNS),
                        use_threads=False):
                    if batch.num_rows == 0:
                        continue
                    columns = {name: batch.column(batch.schema.get_field_index(name))
                               for name in AGG_COLUMNS}
                    valid_rows = np.ones(batch.num_rows, dtype=bool)
                    for column in columns.values():
                        if column.null_count:
                            valid_rows &= pc.is_valid(column).to_numpy(zero_copy_only=False)
                    price_col = columns['price']
                    quantity_col = columns['quantity']
                    timestamp_col = columns['timestamp']
                    maker_col = columns['is_buyer_maker']
                    if price_col.null_count:
                        price_col = pc.fill_null(price_col, 0)
                    if quantity_col.null_count:
                        quantity_col = pc.fill_null(quantity_col, 0)
                    if timestamp_col.null_count:
                        timestamp_col = pc.fill_null(timestamp_col, 0)
                    if maker_col.null_count:
                        maker_col = pc.fill_null(maker_col, False)
                    price = np.asarray(price_col.to_numpy(zero_copy_only=False),
                                       dtype=np.float64)
                    quantity = np.asarray(quantity_col.to_numpy(zero_copy_only=False),
                                          dtype=np.float64)
                    timestamp = np.asarray(timestamp_col.to_numpy(zero_copy_only=False),
                                           dtype=np.int64)
                    buyer_maker = np.asarray(maker_col.to_numpy(zero_copy_only=False),
                                             dtype=bool)
                    row_valid = (
                        valid_rows & np.isfinite(price) & (price > 0) &
                        (price < 10_000_000) & np.isfinite(quantity) &
                        (quantity > 0) & (timestamp >= start) & (timestamp < end))
                    if not bool(row_valid.all()):
                        bad = timestamp[~row_valid]
                        bad_min = int(bad.min())
                        first_invalid = (bad_min if first_invalid is None
                                         else min(first_invalid, bad_min))
                    if bool(row_valid.any()):
                        seconds = ((timestamp[row_valid] - start) // 1000).astype(np.int64)
                        is_buy = ~buyer_maker[row_valid]
                        is_sell = buyer_maker[row_valid]
                        if bool(is_buy.any()):
                            buy += np.bincount(seconds[is_buy], weights=quantity[row_valid][is_buy],
                                               minlength=length)
                        if bool(is_sell.any()):
                            sell += np.bincount(seconds[is_sell],
                                                weights=quantity[row_valid][is_sell],
                                                minlength=length)
                result = _AggDay((buy, sell), first_invalid)
        except (OSError, ValueError, pa.ArrowException):
            result = _AggDay(None, None)
    if len(cache) >= 2:
        cache.pop(next(iter(cache)))
    cache[day] = result
    return result


def _against_volume(volumes, day: date, minute: int, side: int) -> float:
    """Aggressive quantity in [T - 60 s, T), T = decision_ms(day, minute)."""
    if volumes is None:
        return math.nan
    buy, sell = volumes
    day_start = start_ms(day)
    cutoff = decision_ms(day, minute)
    start = (cutoff - MINUTE_MS - day_start) // 1000
    end = (cutoff - day_start) // 1000
    side_volume = sell if side == 1 else buy
    return float(side_volume[start:end].sum())


def _ratio(current: float, change: float) -> float:
    if not (math.isfinite(current) and math.isfinite(change)):
        return math.nan
    earlier = current - change
    if not math.isfinite(earlier) or earlier <= 0 or current < 0:
        return math.nan
    return current / earlier


def _side_ratios(row: dict, side: int) -> tuple[float, float]:
    """(own-side depth ratio, opposite-side depth ratio) vs 60 s earlier."""
    bid_ratio = _ratio(row['bid_depth_10bps'], row['bid_depth_10bps_change_60s'])
    ask_ratio = _ratio(row['ask_depth_10bps'], row['ask_depth_10bps_change_60s'])
    return (bid_ratio, ask_ratio) if side == 1 else (ask_ratio, bid_ratio)


def _trigger_ok(trigger: str, row: dict, side: int, against: float,
                absorb_threshold: float, missing: Counter | None) -> bool:
    if trigger == 'none':
        return True
    if trigger == 'imbalance':
        imbalance = float(row['imbalance_10bps'])
        return math.isfinite(imbalance) and side * imbalance >= IMBALANCE_MIN
    own_ratio, opposite_ratio = _side_ratios(row, side)
    if trigger in ('absorb', 'absorb_pull'):
        if not math.isfinite(absorb_threshold):
            if missing is not None:
                missing['l2_zone_absorb_threshold_unknown'] += 1
            absorb = False
        elif not math.isfinite(against):
            if missing is not None:
                missing['l2_zone_agg_unknown'] += 1
            absorb = False
        else:
            absorb = (against >= absorb_threshold and
                      math.isfinite(own_ratio) and own_ratio >= OWN_DEPTH_KEEP_MIN)
    if trigger == 'absorb':
        return absorb
    if trigger == 'pull':
        return (math.isfinite(opposite_ratio) and
                opposite_ratio <= PULL_DEPTH_KEEP_MAX)
    if trigger == 'stack':
        return math.isfinite(own_ratio) and own_ratio >= STACK_DEPTH_RATIO_MIN
    if trigger == 'absorb_pull':
        return (absorb and math.isfinite(opposite_ratio) and
                opposite_ratio <= PULL_DEPTH_KEEP_MAX)
    return False


def day_event_signals(source: MarketSource, day: date, l2_dir: Path,
                      thresholds: L2ZoneThresholds, *, missing: Counter | None = None,
                      stats: dict[str, int] | None = None
                      ) -> Iterator[tuple[int, str, int, tuple[str, ...]]]:
    """Yield (entry minute, zone, side, triggered variants) per admitted event."""
    if stats is not None:
        stats.setdefault('admitted', 0)
        stats.setdefault('excluded', 0)
        stats.setdefault('excluded_l2_rows', 0)
        stats.setdefault('excluded_agg_invalid', 0)
    previous = source.day(day - DAY).bars
    market = source.day(day).bars
    events = zone_events(previous, market)
    if not events:
        return
    rows = load_l2_day(Path(l2_dir), day)
    agg = _aggressive_day(source, day)
    threshold = thresholds.absorb_volume if thresholds is not None else math.nan
    for minute, zone, side in events:
        cutoff = decision_ms(day, minute)
        if agg.first_invalid_ms is not None and agg.first_invalid_ms < cutoff:
            if stats is not None:
                stats['excluded'] += 1
                stats['excluded_agg_invalid'] += 1
            continue
        sample_ts = sampling_ms(day, minute)
        if not _admitted(rows, sample_ts):
            if stats is not None:
                stats['excluded'] += 1
                stats['excluded_l2_rows'] += 1
            continue
        if stats is not None:
            stats['admitted'] += 1
        if agg.volumes is None and missing is not None:
            missing['l2_zone_agg_unknown'] += 1
        against = _against_volume(agg.volumes, day, minute, side)
        row = rows[sample_ts]
        triggers = tuple(trigger for trigger in TRIGGERS
                         if _trigger_ok(trigger, row, side, against, threshold, missing))
        yield minute, zone, side, triggers


def day_signals(source: MarketSource, day: date, l2_dir: Path,
                thresholds: L2ZoneThresholds, *, missing: Counter | None = None,
                stats: dict[str, int] | None = None
                ) -> Iterator[tuple[int, str, int]]:
    """Yield (entry minute, variant, side) for admitted 1m zone events."""
    for minute, zone, side, triggers in day_event_signals(
            source, day, l2_dir, thresholds, missing=missing, stats=stats):
        for trigger in triggers:
            yield minute, f'{zone}_{trigger}', side


def fit_l2_zone_thresholds(source: MarketSource, first: date, last: date,
                           l2_dir: Path, safety_check=lambda: None
                           ) -> L2ZoneThresholds:
    """Fit the design-only top quintile of 60 s aggressive volume against the side."""
    values: list[float] = []
    for day in _days(first, last):
        safety_check()
        previous = source.day(day - DAY).bars
        market = source.day(day).bars
        events = zone_events(previous, market)
        if not events:
            continue
        rows = load_l2_day(Path(l2_dir), day)
        agg = _aggressive_day(source, day)
        for minute, _zone, side in events:
            if agg.first_invalid_ms is not None and agg.first_invalid_ms < decision_ms(day, minute):
                continue
            if not _admitted(rows, sampling_ms(day, minute)):
                continue
            against = _against_volume(agg.volumes, day, minute, side)
            if math.isfinite(against):
                values.append(against)
    if not values:
        return L2ZoneThresholds(math.nan)
    threshold = float(np.quantile(np.asarray(values, dtype=float), ABSORB_QUANTILE))
    return L2ZoneThresholds(threshold if math.isfinite(threshold) else math.nan)



@lru_cache(maxsize=32)
def _bootstrap_weights(days: int, resamples: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.multinomial(days, np.full(days, 1 / days),
                           size=resamples).astype(float)


def summarize_event_uplift(admitted: list[tuple[int, float]],
                           triggered: list[tuple[int, float]], *,
                           resamples: int, seed: int) -> dict:
    """Mean gross uplift of triggered events over all admitted events."""
    def mean(items):
        return sum(gross for _day, gross in items) / len(items) if items else None

    admitted_mean = mean(admitted)
    triggered_mean = mean(triggered)
    difference = (triggered_mean - admitted_mean
                  if admitted_mean is not None and triggered_mean is not None else None)
    ci_low = ci_high = None
    days = sorted({day for day, _gross in admitted})
    if days and admitted and triggered and difference is not None and resamples >= 2:
        index = {day: i for i, day in enumerate(days)}
        counts_a = np.zeros(len(days))
        sums_a = np.zeros(len(days))
        counts_t = np.zeros(len(days))
        sums_t = np.zeros(len(days))
        for day, gross in admitted:
            pos = index[day]
            counts_a[pos] += 1
            sums_a[pos] += gross
        for day, gross in triggered:
            pos = index[day]
            counts_t[pos] += 1
            sums_t[pos] += gross
        weights = _bootstrap_weights(len(days), resamples, seed)
        weighted_counts_t = weights @ counts_t
        weighted_counts_a = weights @ counts_a
        valid = (weighted_counts_t > 0) & (weighted_counts_a > 0)
        if valid.any():
            weighted_sums_t = weights @ sums_t
            weighted_sums_a = weights @ sums_a
            replicas = (weighted_sums_t[valid] / weighted_counts_t[valid] -
                        weighted_sums_a[valid] / weighted_counts_a[valid])
            ci_low, ci_high = map(float, np.quantile(replicas, [0.025, 0.975]))
    return {
        'triggered_n': len(triggered),
        'triggered_mean_gross_bps': triggered_mean,
        'admitted_n': len(admitted),
        'admitted_mean_gross_bps': admitted_mean,
        'difference_bps': difference,
        'ci_low_bps': ci_low,
        'ci_high_bps': ci_high,
    }


def build_event_uplift_rows(base: dict, triggered: dict, exit_configs, *,
                            window: str, resamples: int, seed: int) -> list[dict]:
    """Independent event-level table per zone, side, exit, variant and window."""
    rows: list[dict] = []
    for zone, side in ZONE_SIDES:
        for cfg_index, cfg in enumerate(exit_configs):
            admitted = base.get((zone, side, cfg_index), [])
            for trigger in TRIGGERS:
                stats = summarize_event_uplift(
                    admitted,
                    triggered.get((zone, side, cfg_index, trigger), []),
                    resamples=resamples, seed=seed)
                rows.append({
                    'window': window,
                    'zone': zone,
                    'side': 'LONG' if side == 1 else 'SHORT',
                    'variant': f'{zone}_{trigger}',
                    'stop_bps': float(cfg.stop_atr),
                    'target_bps': float(cfg.target_r),
                    'timeout_minutes': int(cfg.timeout_minutes),
                    **stats,
                })
    return rows


__all__ = [
    'ABSORB_QUANTILE', 'FAMILY', 'HISTORY_MS', 'L2ZoneThresholds', 'TRIGGERS',
    'VARIANTS', 'ZONES', 'build_event_uplift_rows', 'day_event_signals',
    'day_signals', 'decision_ms', 'event_windows',
    'fit_l2_zone_thresholds', 'load_l2_day', 'merge_windows', 'sampling_ms',
    'summarize_event_uplift', 'zone_events',
]
