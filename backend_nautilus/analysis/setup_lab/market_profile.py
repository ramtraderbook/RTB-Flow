"""Causal Market Profile structure features, events and predeclared variants."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import math

import numpy as np

from .volume_profile import (
    BUCKET_WIDTH, NAN, complete_bars, levels_from_bucket_volumes, profile_levels,
)
from .source import MINUTES

FAMILY = 'mp_structure'
# Spec S2 sessions (UTC): Asia 00-08, Europe 08-13, US 13-21.
MP_SESSIONS = (('asia', 0, 480), ('europe', 480, 780), ('us', 780, 1260))
SESSION_START = {name: start for name, start, _ in MP_SESSIONS}
SESSION_END = {name: end for name, _, end in MP_SESSIONS}
SESSION_NAMES = tuple(name for name, _, _ in MP_SESSIONS)
DAY = timedelta(days=1)
REL_VOLUME_DAYS = 20
WEEKLY_DAYS = 5
IB_MINUTES = 60
IB_EXT_MULTIPLIERS = (1.0, 1.5)
TREND_RANGE_MULT = 1.5
SHAPE_UPPER = 2.0 / 3.0
SHAPE_LOWER = 1.0 / 3.0
SMOOTH_WINDOW = 3
LVN_MAX_RATIO = 0.5
HVN_MIN_RATIO = 1.5
EXTREMA_CAP = 16
POOR_MINUTES = 3
EXCESS_TAIL_FRACTION = 0.10
POOR_VOLUME_MULTIPLIER = 1.5
MAGNET_MIN_ATR = 1.0
MP_FILTERS = ('none', 'vol_low', 'vol_high', 'trend_up', 'trend_down',
              'prior_balance', 'prior_trend', 'va_align', 'va_against')
MP_EVENT_DEFS = (
    ('ib_accept_ext1', 'ib_accept', 'ib', 'ext1'),
    ('ib_accept_ext15', 'ib_accept', 'ib', 'ext15'),
    ('ib_fail', 'ib_fail', 'ib', 'ib_opposite'),
    ('lvn_traverse', 'lvn_traverse', 'lvn', 'next_hvn'),
    ('hvn_reject', 'hvn_reject', 'hvn', 'prior_va_opposite'),
    ('poor_retest', 'poor_retest', 'poor_extreme', 'extreme'),
    ('weekly_va_reject', 'weekly_va_reject', 'weekly_va', 'weekly_opposite'),
    ('session_va_reject', 'session_va_reject', 'prior_session_va', 'session_opposite'),
)
MANAGEMENT_MODES = ('atr', 'structural', 'invalidation', 'trail_1r', 'session_close')


@dataclass(frozen=True, slots=True)
class MPThresholds:
    rv_low: float
    rv_high: float


@dataclass(frozen=True, slots=True)
class MPVariant:
    name: str
    base: str
    event: str
    level: str
    filter: str
    structural: str


MP_VARIANTS = tuple(
    MPVariant(f'{name}_{flt}', name, event, level, flt, structural)
    for name, event, level, structural in MP_EVENT_DEFS
    for flt in MP_FILTERS
)
MP_BY_NAME = {variant.name: variant for variant in MP_VARIANTS}


def days(first: date, last: date):
    for i in range((last - first).days + 1):
        yield first + timedelta(days=i)


def session_at(minute_end: int) -> str:
    """Session containing the last minute of a signal bar ending at minute_end."""
    idx = minute_end - 1
    for name, start, end in MP_SESSIONS:
        if start <= idx < end:
            return name
    return ''


def bucket_volumes(bars: np.ndarray, width: float = BUCKET_WIDTH) -> dict[int, float] | None:
    arr = np.asarray(bars, dtype=float)
    if arr.ndim != 2 or len(arr) == 0 or arr.shape[1] < 5:
        return None
    if not np.isfinite(arr[:, :5]).all():
        return None
    volume = arr[:, 4]
    if np.any(volume < 0) or not np.isfinite(volume.sum()) or volume.sum() <= 0:
        return None
    typical = arr[:, 1:4].mean(axis=1)
    indexes = np.floor(typical / width).astype(np.int64)
    volumes: dict[int, float] = {}
    for index, value in zip(indexes, volume):
        key = int(index)
        volumes[key] = volumes.get(key, 0.) + float(value)
    return volumes


def smoothed_extrema(volumes: dict[int, float] | None,
                     width: float = BUCKET_WIDTH) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """LVN/HVN from a 3-bucket centred moving average of the prior-day histogram."""
    if not volumes:
        return (), ()
    keys = sorted(volumes)
    low_key, high_key = keys[0], keys[-1]
    n = high_key - low_key + 1
    if n < SMOOTH_WINDOW + 2:
        return (), ()
    raw = np.zeros(n, dtype=float)
    for key, value in volumes.items():
        raw[key - low_key] = value
    smoothed = (raw[:-2] + raw[1:-1] + raw[2:]) / 3.0
    mean = float(smoothed.mean())
    if not math.isfinite(mean) or mean <= 0:
        return (), ()
    lvn_candidates = []
    hvn_candidates = []
    for i in range(1, len(smoothed) - 1):
        value = float(smoothed[i])
        if value < smoothed[i - 1] and value < smoothed[i + 1] and value <= LVN_MAX_RATIO * mean:
            lvn_candidates.append((abs(value - mean), (low_key + i + 1 + .5) * width))
        if value > smoothed[i - 1] and value > smoothed[i + 1] and value >= HVN_MIN_RATIO * mean:
            hvn_candidates.append((abs(value - mean), (low_key + i + 1 + .5) * width))
    lvns = tuple(sorted(level for _, level in sorted(lvn_candidates, reverse=True)[:EXTREMA_CAP]))
    hvns = tuple(sorted(level for _, level in sorted(hvn_candidates, reverse=True)[:EXTREMA_CAP]))
    return lvns, hvns


def poor_extremes(bars: np.ndarray) -> tuple[float, float]:
    """Prior-day poor high/low: no excess tail and high volume at the extreme."""
    if not complete_bars(bars, MINUTES):
        return NAN, NAN
    bars = np.asarray(bars, dtype=float)
    high = float(bars[:, 1].max())
    low = float(bars[:, 2].min())
    span = high - low
    mean_volume = float(bars[:, 4].mean())
    if span <= 0 or mean_volume <= 0:
        return NAN, NAN

    def poor_high() -> float:
        i = int(np.flatnonzero(bars[:, 1] == high)[0])
        tail = high - max(float(bars[i, 0]), float(bars[i, 3]))
        volume = float(bars[max(0, i - POOR_MINUTES + 1):i + 1, 4].sum())
        if tail < EXCESS_TAIL_FRACTION * span and volume >= POOR_VOLUME_MULTIPLIER * mean_volume:
            return high
        return NAN

    def poor_low() -> float:
        i = int(np.flatnonzero(bars[:, 2] == low)[0])
        tail = min(float(bars[i, 0]), float(bars[i, 3])) - low
        volume = float(bars[max(0, i - POOR_MINUTES + 1):i + 1, 4].sum())
        if tail < EXCESS_TAIL_FRACTION * span and volume >= POOR_VOLUME_MULTIPLIER * mean_volume:
            return low
        return NAN

    return poor_high(), poor_low()


def day_type(bars: np.ndarray) -> str:
    """Completed day/session balance vs trend by range relative to the 60m IB."""
    arr = np.asarray(bars, dtype=float)
    if arr.ndim != 2 or len(arr) < IB_MINUTES or not np.isfinite(arr[:, :4]).all():
        return ''
    ib = arr[:IB_MINUTES]
    ib_range = float(ib[:, 1].max() - ib[:, 2].min())
    full_range = float(arr[:, 1].max() - arr[:, 2].min())
    if ib_range <= 0 or full_range <= 0:
        return ''
    return 'trend' if full_range >= TREND_RANGE_MULT * ib_range else 'balance'


def profile_shape(vpoc: float, low: float, high: float) -> str:
    if not all(map(math.isfinite, (vpoc, low, high))) or high <= low:
        return ''
    position = (vpoc - low) / (high - low)
    if position >= SHAPE_UPPER:
        return 'P'
    if position <= SHAPE_LOWER:
        return 'b'
    return 'D'


def value_area_migration(dev_val: float, dev_vah: float,
                         prior_val: float, prior_vah: float) -> str:
    if not all(map(math.isfinite, (dev_val, dev_vah, prior_val, prior_vah))):
        return ''
    if dev_val > prior_val and dev_vah > prior_vah:
        return 'higher'
    if dev_val < prior_val and dev_vah < prior_vah:
        return 'lower'
    return 'overlapping'


class MPState:
    """Bounded daily summaries and last five completed daily bucket histograms."""
    __slots__ = ('daily', 'weekly_buckets')

    def __init__(self, daily: list[tuple[float, float]], weekly_buckets: list[dict | None]):
        self.daily = daily
        self.weekly_buckets = weekly_buckets

    def rv_percentile(self) -> float:
        if len(self.daily) < REL_VOLUME_DAYS:
            return NAN
        ranges = [item[1] for item in self.daily[-REL_VOLUME_DAYS:]]
        if not all(math.isfinite(value) for value in ranges):
            return NAN
        latest = ranges[-1]
        return sum(1 for value in ranges if value <= latest) / float(len(ranges))

    def trend_sign(self) -> float:
        if len(self.daily) < 6:
            return NAN
        closes = [item[0] for item in self.daily[-6:]]
        if not all(math.isfinite(value) and value > 0 for value in closes):
            return NAN
        change = closes[-1] / closes[-6] - 1.0
        return 1. if change > 0 else (-1. if change < 0 else 0.)

    def weekly_levels(self) -> tuple[float, float, float]:
        if len(self.weekly_buckets) < WEEKLY_DAYS:
            return NAN, NAN, NAN
        last = self.weekly_buckets[-WEEKLY_DAYS:]
        if any(bucket is None for bucket in last):
            return NAN, NAN, NAN
        merged: dict[int, float] = {}
        for bucket in last:
            for key, value in bucket.items():
                merged[key] = merged.get(key, 0.) + value
        return levels_from_bucket_volumes(merged, BUCKET_WIDTH)

    def append_day(self, bars: np.ndarray) -> None:
        if complete_bars(bars, MINUTES):
            arr = np.asarray(bars, dtype=float)
            close = float(arr[-1, 3])
            high = float(arr[:, 1].max())
            low = float(arr[:, 2].min())
            range_rel = (high - low) / close if close > 0 else NAN
            buckets = bucket_volumes(arr)
        else:
            close = NAN
            range_rel = NAN
            buckets = None
        self.daily = (self.daily + [(close, range_rel)])[-REL_VOLUME_DAYS:]
        self.weekly_buckets = (self.weekly_buckets + [buckets])[-WEEKLY_DAYS:]


def init_mp_state(source, first: date, safety_check=lambda: None) -> MPState:
    state = MPState([], [])
    for prior_day in days(first - timedelta(days=REL_VOLUME_DAYS), first - DAY):
        safety_check()
        state.append_day(source.day(prior_day).bars)
    return state


def fit_mp_thresholds(source, first: date, last: date, safety_check=lambda: None) -> MPThresholds:
    state = init_mp_state(source, first, safety_check)
    values = []
    for day in days(first, last):
        safety_check()
        rv = state.rv_percentile()
        if math.isfinite(rv):
            values.append(rv)
        state.append_day(source.day(day).bars)
    if len(values) < 2:
        return MPThresholds(NAN, NAN)
    low, high = map(float, np.quantile(values, [1.0 / 3.0, 2.0 / 3.0]))
    if not (math.isfinite(low) and math.isfinite(high) and low < high):
        return MPThresholds(NAN, NAN)
    return MPThresholds(low, high)


def _accepted(f, level: float, n: int, direction: int) -> bool:
    recent = f.recent_closes
    if not math.isfinite(level) or len(recent) < n + 1:
        return False
    streak = recent[-n:]
    before = recent[-n - 1]
    values = (f.close, *streak, before)
    if not all(math.isfinite(value) for value in values):
        return False
    if direction > 0:
        return f.close > level and all(value > level for value in streak) and before <= level
    return f.close < level and all(value < level for value in streak) and before >= level


def _failed(f, level: float, n: int, direction: int) -> bool:
    recent = f.recent_closes
    if not math.isfinite(level) or not math.isfinite(f.close) or len(recent) < n:
        return False
    streak = recent[-n:]
    if not all(math.isfinite(value) for value in streak):
        return False
    if direction > 0:
        return f.close < level and all(value > level for value in streak)
    return f.close > level and all(value < level for value in streak)


def _filter_ok(f, name: str, side: int, thresholds: MPThresholds | None,
               missing) -> bool:
    def unknown(label: str) -> bool:
        if missing is not None:
            missing[label] += 1
        return False

    if name == 'none':
        return True
    if name in ('vol_low', 'vol_high'):
        if (thresholds is None or not math.isfinite(thresholds.rv_low) or
                not math.isfinite(thresholds.rv_high) or not math.isfinite(f.mp_rv_percentile)):
            return unknown(f'{FAMILY}_rv_unknown')
        if name == 'vol_low':
            return f.mp_rv_percentile <= thresholds.rv_low
        return f.mp_rv_percentile >= thresholds.rv_high
    if name in ('trend_up', 'trend_down'):
        if not math.isfinite(f.mp_daily_trend):
            return unknown(f'{FAMILY}_trend_unknown')
        return f.mp_daily_trend == (1. if name == 'trend_up' else -1.)
    if name in ('prior_balance', 'prior_trend'):
        if f.mp_prior_day_type not in ('balance', 'trend'):
            return unknown(f'{FAMILY}_day_type_unknown')
        return f.mp_prior_day_type == ('balance' if name == 'prior_balance' else 'trend')
    if name in ('va_align', 'va_against'):
        migration = f.mp_va_migration
        if migration not in ('higher', 'lower'):
            return unknown(f'{FAMILY}_va_migration_unknown')
        aligned = ((side > 0 and migration == 'higher') or
                   (side < 0 and migration == 'lower'))
        return aligned if name == 'va_align' else not aligned
    return False


def mp_raw_signals(f, thresholds: MPThresholds | None, missing=None):
    """Yield (variant_name, side, structural_cap, trigger_level) causally."""
    def ready(label: str, *values) -> bool:
        valid = all(map(math.isfinite, values))
        if not valid and missing is not None:
            missing[label] += 1
        return valid

    base: list[tuple[str, int, float | None, float | None]] = []
    session = f.mp_session
    in_session = bool(session) and f.minute < f.mp_session_end
    if in_session:
        start = SESSION_START[session]
        if f.minute > start + IB_MINUTES:
            if ready(f'{FAMILY}_ib_unknown', f.mp_ib_high, f.mp_ib_low,
                     f.mp_ib_ext1_high, f.mp_ib_ext15_high,
                     f.mp_ib_ext1_low, f.mp_ib_ext15_low):
                if _accepted(f, f.mp_ib_high, 1, 1):
                    base.append(('ib_accept_ext1', 1, f.mp_ib_ext1_high, f.mp_ib_high))
                    base.append(('ib_accept_ext15', 1, f.mp_ib_ext15_high, f.mp_ib_high))
                if _accepted(f, f.mp_ib_low, 1, -1):
                    base.append(('ib_accept_ext1', -1, f.mp_ib_ext1_low, f.mp_ib_low))
                    base.append(('ib_accept_ext15', -1, f.mp_ib_ext15_low, f.mp_ib_low))
                if _failed(f, f.mp_ib_high, 1, 1):
                    base.append(('ib_fail', -1, f.mp_ib_low, f.mp_ib_high))
                if _failed(f, f.mp_ib_low, 1, -1):
                    base.append(('ib_fail', 1, f.mp_ib_high, f.mp_ib_low))

    if not in_session:
        return

    if (f.mp_prior_lvns or f.mp_prior_hvns) and ready(
            f'{FAMILY}_lvn_unknown', f.close, f.prev_close):
        crossed_up = [level for level in f.mp_prior_lvns if f.prev_close <= level < f.close]
        if crossed_up:
            lvn = max(crossed_up)
            targets = [level for level in f.mp_prior_hvns if level > f.close]
            if targets:
                # Nearest HVN ahead of the close (the next high-volume node).
                target = min(targets)
                base.append(('lvn_traverse', 1, target, lvn))
        crossed_down = [level for level in f.mp_prior_lvns if f.prev_close >= level > f.close]
        if crossed_down:
            lvn = min(crossed_down)
            targets = [level for level in f.mp_prior_hvns if level < f.close]
            if targets:
                target = max(targets)
                base.append(('lvn_traverse', -1, target, lvn))

    if f.mp_prior_hvns and ready(f'{FAMILY}_hvn_unknown', f.bar_open, f.high, f.low,
                                 f.close, f.mp_prior_day_vah, f.mp_prior_day_val):
        choices: dict[int, tuple[float, float]] = {}
        for level in f.mp_prior_hvns:
            if not math.isfinite(level):
                continue
            if f.bar_open > level and f.low <= level <= f.high and f.close > level:
                if 1 not in choices or abs(level - f.close) < abs(choices[1][0] - f.close):
                    choices[1] = (level, f.mp_prior_day_vah)
            if f.bar_open < level and f.low <= level <= f.high and f.close < level:
                if -1 not in choices or abs(level - f.close) < abs(choices[-1][0] - f.close):
                    choices[-1] = (level, f.mp_prior_day_val)
        for side, (level, cap) in choices.items():
            base.append(('hvn_reject', side, cap, level))

    if ready(f'{FAMILY}_poor_unknown', f.close, f.atr) and f.atr > 0:
        if (math.isfinite(f.mp_prior_poor_high) and f.high >= f.mp_prior_poor_high and
                f.close < f.mp_prior_poor_high and
                f.mp_prior_poor_high - f.close >= MAGNET_MIN_ATR * f.atr):
            base.append(('poor_retest', 1, f.mp_prior_poor_high, f.low))
        if (math.isfinite(f.mp_prior_poor_low) and f.low <= f.mp_prior_poor_low and
                f.close > f.mp_prior_poor_low and
                f.close - f.mp_prior_poor_low >= MAGNET_MIN_ATR * f.atr):
            base.append(('poor_retest', -1, f.mp_prior_poor_low, f.high))

    if ready(f'{FAMILY}_weekly_va_unknown', f.bar_open, f.high, f.low, f.close,
             f.mp_weekly_vah, f.mp_weekly_val):
        if f.bar_open < f.mp_weekly_vah <= f.high and f.close < f.mp_weekly_vah:
            base.append(('weekly_va_reject', -1, f.mp_weekly_val, f.mp_weekly_vah))
        if f.low <= f.mp_weekly_val < f.bar_open and f.close > f.mp_weekly_val:
            base.append(('weekly_va_reject', 1, f.mp_weekly_vah, f.mp_weekly_val))

    if ready(f'{FAMILY}_session_va_unknown', f.bar_open, f.high, f.low, f.close,
             f.mp_prior_session_vah, f.mp_prior_session_val):
        if f.bar_open < f.mp_prior_session_vah <= f.high and f.close < f.mp_prior_session_vah:
            base.append(('session_va_reject', -1, f.mp_prior_session_val,
                         f.mp_prior_session_vah))
        if f.low <= f.mp_prior_session_val < f.bar_open and f.close > f.mp_prior_session_val:
            base.append(('session_va_reject', 1, f.mp_prior_session_vah,
                         f.mp_prior_session_val))

    for event, side, cap, trigger in base:
        for variant in MP_VARIANTS:
            if variant.base != event:
                continue
            if not _filter_ok(f, variant.filter, side, thresholds, missing):
                continue
            yield variant.name, side, cap, trigger
