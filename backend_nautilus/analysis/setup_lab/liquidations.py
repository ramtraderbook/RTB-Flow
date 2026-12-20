"""Causal rolling forceOrder notional and design-frozen cascade events."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import math
from typing import Callable

import numpy as np

from .features import TFS, days
from .source import LIQUIDATION_SIDES, MINUTES, MarketSource

FAMILY = 'liquidation_cascade'
PERCENTILES = (('p95', 95), ('p99', 99), ('p99_5', 99.5))
HYPOTHESES = ('fade', 'continuation')


@dataclass(frozen=True, slots=True)
class CascadeThreshold:
    n: int
    levels: tuple[float, ...]


def rolling_notionals(previous: np.ndarray | None, current: np.ndarray | None) -> dict[int, np.ndarray]:
    """Minute-close totals per side; any unknown minute invalidates the window."""
    if current is None:
        return {tf: np.full((MINUTES, len(LIQUIDATION_SIDES)), np.nan) for tf in TFS}
    result = {}
    for tf in TFS:
        prefix = previous[-(tf-1):] if previous is not None else np.full((tf-1, current.shape[1]), np.nan)
        values = np.concatenate((prefix, current))
        with np.errstate(over='ignore'):
            rolling = np.lib.stride_tricks.sliding_window_view(values, tf, axis=0).sum(axis=-1)
        if np.isinf(rolling).any():
            raise ValueError('liquidation rolling notional overflow')
        result[tf] = rolling
    return result


def fit_cascades(source: MarketSource, first: date, last: date, *, safety_check) -> dict[tuple[int, str], CascadeThreshold]:
    """Fit each side and horizon on known design minutes only, including known zeros."""
    batches = {tf: [] for tf in TFS}
    previous = None
    for day in days(first, last):
        safety_check()
        current = source.liquidations(day)
        if current is not None:
            for tf, rolling in rolling_notionals(previous, current).items():
                batches[tf].append(rolling[np.isfinite(rolling[:, 0])])
        previous = current
    result = {}
    for tf, daily in batches.items():
        safety_check()
        values = np.concatenate(daily) if daily else np.empty((0, len(LIQUIDATION_SIDES)))
        for col, side in enumerate(LIQUIDATION_SIDES):
            series = values[:, col]
            levels = (tuple(map(float, np.percentile(series, [p for _, p in PERCENTILES])))
                      if len(series) >= 2 and series.min() < series.max()
                      else (float('nan'),) * len(PERCENTILES))
            result[tf, side] = CascadeThreshold(len(series), levels)
    return result


@dataclass(frozen=True, slots=True, order=True)
class Cascade:
    minute: int
    tf: int
    percentile: str
    fade_side: int


class CascadeEvents:
    """One event per burst per horizon/side/tail, persisting cooldown across days."""
    def __init__(self, fit: dict[tuple[int, str], CascadeThreshold]):
        self.fit = fit
        self.last_active: dict[tuple[int, str, str], int] = {}

    def day(self, rolling: dict[int, np.ndarray], offset: int) -> list[Cascade]:
        events = []
        for (tf, side), threshold in self.fit.items():
            totals = rolling[tf][:, LIQUIDATION_SIDES.index(side)]
            for (tail, _), level in zip(PERCENTILES, threshold.levels):
                active = np.flatnonzero(totals > level) + 1
                if not len(active):
                    continue
                key = tf, side, tail
                previous = self.last_active.get(key, offset-tf)
                starts = active[np.diff(active, prepend=previous-offset) >= tf]
                self.last_active[key] = offset + int(active[-1])
                events.extend(Cascade(int(m), tf, tail, 1 if side == 'SELL' else -1) for m in starts)
        return sorted(events)


CONTEXT_FAMILY = 'liquidation_context'
VWAP_DISTANCE_ATR = 1.0
EXHAUSTION_MAX_WAIT = 30


@dataclass(frozen=True, slots=True)
class ContextVariant:
    name: str
    mode: str
    entry: str
    trigger: str
    displacement: float
    context: str


CONTEXT_VARIANTS = (
    ContextVariant('fade_next_ratio99_d1_none', 'fade', 'next', 'ratio99', 1., 'none'),
    ContextVariant('fade_exh1_ratio99_d1_none', 'fade', 'exh1', 'ratio99', 1., 'none'),
    ContextVariant('fade_exh3_ratio99_d1_none', 'fade', 'exh3', 'ratio99', 1., 'none'),
    ContextVariant('fade_exh1_raw99_d1_none', 'fade', 'exh1', 'raw99', 1., 'none'),
    ContextVariant('fade_exh1_ratio95_d1_none', 'fade', 'exh1', 'ratio95', 1., 'none'),
    ContextVariant('fade_exh1_ratio99_d2_none', 'fade', 'exh1', 'ratio99', 2., 'none'),
    ContextVariant('fade_exh1_ratio99_d1_trend', 'fade', 'exh1', 'ratio99', 1., 'trend'),
    ContextVariant('fade_exh1_ratio99_d1_vwap', 'fade', 'exh1', 'ratio99', 1., 'vwap'),
    ContextVariant('fade_exh1_ratio99_d1_vwapdist', 'fade', 'exh1', 'ratio99', 1., 'vwapdist'),
    ContextVariant('fade_exh1_ratio99_d1_oi', 'fade', 'exh1', 'ratio99', 1., 'oi'),
    ContextVariant('fade_exh1_ratio99_d2_oi', 'fade', 'exh1', 'ratio99', 2., 'oi'),
    ContextVariant('continuation_exh1_ratio99_d1_none', 'continuation', 'exh1', 'ratio99', 1., 'none'),
    ContextVariant('continuation_exh1_ratio99_d1_trend', 'continuation', 'exh1', 'ratio99', 1., 'trend'),
)


@dataclass(frozen=True, slots=True)
class ContextThresholds:
    raw_p99: dict[tuple[int, str], tuple[int, float]]
    ratio: dict[tuple[int, str], tuple[int, float, float]]
    median: dict[str, tuple[int, float]]


@dataclass(frozen=True, slots=True, order=True)
class ContextCascade:
    minute: int
    tf: int
    trigger: str
    forced_dir: int


def rolling_quote_volumes(previous: np.ndarray | None, current: np.ndarray | None) -> dict[int, np.ndarray]:
    """Minute-close quote volume totals; any unknown minute invalidates the window."""
    if current is None:
        return {tf: np.full(MINUTES, np.nan) for tf in TFS}
    result = {}
    for tf in TFS:
        prefix = previous[-(tf-1):] if previous is not None else np.full(tf-1, np.nan)
        values = np.concatenate((prefix, current))
        with np.errstate(over='ignore', invalid='ignore'):
            rolling = np.lib.stride_tricks.sliding_window_view(values, tf, axis=0).sum(axis=-1)
        if np.isinf(rolling).any():
            raise ValueError('quote volume rolling overflow')
        result[tf] = rolling
    return result


def fit_context(source: MarketSource, first: date, last: date, *, safety_check) -> ContextThresholds:
    """Fit design-only relative intensity, raw p99 and per-minute exhaustion medians."""
    raw_batches = {tf: [] for tf in TFS}
    ratio_batches = {tf: [] for tf in TFS}
    minute_batches = {side: [] for side in LIQUIDATION_SIDES}
    previous_liq = None
    previous_quote = None
    for day in days(first, last):
        safety_check()
        current = source.liquidations(day)
        quote = source.day(day).quote_volume
        if current is not None:
            for col, side in enumerate(LIQUIDATION_SIDES):
                minute_batches[side].append(current[:, col])
            rolling = rolling_notionals(previous_liq, current)
            quotes = rolling_quote_volumes(previous_quote, quote)
            for tf in TFS:
                raw_batches[tf].append(rolling[tf][np.isfinite(rolling[tf][:, 0])])
                denom = quotes[tf][:, None]
                with np.errstate(divide='ignore', invalid='ignore'):
                    ratio = np.where(np.isfinite(denom) & (denom > 0) & np.isfinite(rolling[tf]),
                                     rolling[tf] / denom, np.nan)
                ratio_batches[tf].append(ratio)
        previous_liq = current
        previous_quote = quote
    raw_p99 = {}
    ratio_levels = {}
    for tf in TFS:
        safety_check()
        values = np.concatenate(raw_batches[tf]) if raw_batches[tf] else np.empty((0, len(LIQUIDATION_SIDES)))
        ratios = np.concatenate(ratio_batches[tf]) if ratio_batches[tf] else np.empty((0, len(LIQUIDATION_SIDES)))
        for col, side in enumerate(LIQUIDATION_SIDES):
            series = values[:, col]
            n = len(series)
            level = (float(np.percentile(series, 99))
                     if n >= 2 and series.min() < series.max() else float('nan'))
            raw_p99[tf, side] = (n, level)
            rseries = ratios[:, col]
            rseries = rseries[np.isfinite(rseries)]
            rn = len(rseries)
            if rn >= 2 and rseries.min() < rseries.max():
                levels = (float(np.percentile(rseries, 95)), float(np.percentile(rseries, 99)))
            else:
                levels = (float('nan'), float('nan'))
            ratio_levels[tf, side] = (rn, *levels)
    medians = {}
    for side in LIQUIDATION_SIDES:
        safety_check()
        series = np.concatenate(minute_batches[side]) if minute_batches[side] else np.empty(0)
        # Sparse forceOrder minutes are mostly zero; calibrate the exhaustion
        # level on active (positive) minutes so zero post-cascade minutes fall below it.
        active = series[series > 0]
        n = len(active)
        median = float(np.median(active)) if n >= 2 and active.min() < active.max() else float('nan')
        medians[side] = (n, median)
    return ContextThresholds(raw_p99, ratio_levels, medians)


class ContextEvents:
    """Causal context cascade starts with independent burst cooldown per trigger."""
    def __init__(self, fit: ContextThresholds):
        self.fit = fit
        self.last_active: dict[tuple[int, str, str], int] = {}

    def _starts(self, tf: int, side: str, trigger: str, active: np.ndarray, offset: int) -> np.ndarray:
        if not len(active):
            return active
        key = tf, side, trigger
        previous = self.last_active.get(key, offset-tf)
        starts = active[np.diff(active, prepend=previous-offset) >= tf]
        self.last_active[key] = offset + int(active[-1])
        return starts

    def day(self, rolling: dict[int, np.ndarray], quotes: dict[int, np.ndarray], offset: int) -> list[ContextCascade]:
        events = []
        for tf in TFS:
            for col, side in enumerate(LIQUIDATION_SIDES):
                forced = -1 if side == 'SELL' else 1
                _, raw_level = self.fit.raw_p99[tf, side]
                if math.isfinite(raw_level):
                    active = np.flatnonzero(rolling[tf][:, col] > raw_level) + 1
                    for minute in self._starts(tf, side, 'raw99', active, offset):
                        events.append(ContextCascade(int(minute), tf, 'raw99', forced))
                denom = quotes[tf]
                with np.errstate(divide='ignore', invalid='ignore'):
                    ratio = np.where(np.isfinite(denom) & (denom > 0) & np.isfinite(rolling[tf][:, col]),
                                     rolling[tf][:, col] / denom, np.nan)
                _, p95, p99 = self.fit.ratio[tf, side]
                for trigger, level in (('ratio95', p95), ('ratio99', p99)):
                    if not math.isfinite(level):
                        continue
                    active = np.flatnonzero(ratio > level) + 1
                    for minute in self._starts(tf, side, trigger, active, offset):
                        events.append(ContextCascade(int(minute), tf, trigger, forced))
        return sorted(events)


def context_displacement(previous: np.ndarray, current: np.ndarray, minute: int, tf: int,
                         atr: float, forced_dir: int) -> float:
    """Open-to-close move during the completed cascade window, in ATR, for forced flow."""
    if not (math.isfinite(atr) and atr > 0):
        return float('nan')
    bars = np.concatenate((previous, current))
    start = MINUTES + minute - tf
    end = MINUTES + minute - 1
    if start < 0 or end >= len(bars):
        return float('nan')
    open_start = float(bars[start, 0])
    close_end = float(bars[end, 3])
    if not (math.isfinite(open_start) and math.isfinite(close_end)):
        return float('nan')
    return forced_dir * (close_end - open_start) / atr


def context_trend_return(previous: np.ndarray, current: np.ndarray, minute: int) -> float:
    """Close-to-close return over the trailing 24h, same UTC minute."""
    previous_close = float(previous[minute-1, 3])
    close = float(current[minute-1, 3])
    if not (math.isfinite(previous_close) and math.isfinite(close)):
        return float('nan')
    return close - previous_close


def context_vwap_features(moments: np.ndarray, bars: np.ndarray, minute: int,
                          atr: float) -> tuple[float, float, float]:
    """Session VWAP, signed distance and absolute distance in ATR at the event close."""
    vwap = float(moments[minute-1, 0])
    close = float(bars[minute-1, 3])
    if not (math.isfinite(vwap) and math.isfinite(close) and math.isfinite(atr) and atr > 0):
        return vwap, float('nan'), float('nan')
    signed = (close - vwap) / atr
    return vwap, signed, abs(signed)


def context_oi_change(previous_oi: np.ndarray, current_oi: np.ndarray,
                      minute: int, tf: int) -> float:
    """OI fractional change over the cascade window; any missing sample is unknown."""
    end_slot = (minute-1) // 5
    start_slot = (minute-tf-1) // 5
    values = np.concatenate((previous_oi, current_oi))
    first = 288 + start_slot
    last = 288 + end_slot
    if first < 0 or last >= len(values) or last <= first:
        return float('nan')
    window = values[first:last+1]
    if not np.isfinite(window).all():
        return float('nan')
    old = float(values[first])
    new = float(values[last])
    if old <= 0:
        return float('nan')
    return new / old - 1


def exhaustion_entry(current: np.ndarray, next_day: np.ndarray | None, minute: int, k: int,
                     median: float, *, max_wait: int = EXHAUSTION_MAX_WAIT,
                     close_known: Callable[[int], bool] | None = None) -> tuple[int | None, str]:
    """First post-cascade close with k consecutive below-median liquidation minutes."""
    if not math.isfinite(median):
        return None, 'unknown'
    consecutive = 0
    for step in range(1, max_wait+1):
        candidate = minute + step
        if candidate <= MINUTES:
            value = float(current[candidate-1])
        else:
            index = candidate - MINUTES - 1
            if next_day is None or index >= len(next_day):
                return None, 'unknown'
            value = float(next_day[index])
        if not math.isfinite(value):
            return None, 'unknown'
        if close_known is not None and not close_known(candidate):
            return None, 'unknown'
        if value < median:
            consecutive += 1
            if consecutive >= k:
                return candidate, 'ok'
        else:
            consecutive = 0
    return None, 'max_wait'
