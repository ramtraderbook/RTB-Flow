"""Predeclared event families and design-only positioning calibration."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
import math
from typing import Iterable, Iterator

import numpy as np

from .features import Frame, SESSIONS, TFS, NAN
from .liquidations import (
    CascadeThreshold, CONTEXT_FAMILY, CONTEXT_VARIANTS, ContextThresholds,
    FAMILY as LIQUIDATION_FAMILY, HYPOTHESES, PERCENTILES,
)

_RANGES = tuple(f'{name}_{width}' for name, _ in SESSIONS for width in (30,60))
_QUADRANTS = tuple(f'{hours}h_price_{price}_oi_{oi}' for hours in (1,4)
                   for price in ('up','down') for oi in ('up','down'))
FAMILIES = {
    'prior_sweep': ('reclaim',),
    'prior_breakout': ('breakout',),
    'opening_range': tuple(f'{r}_{event}' for r in _RANGES for event in ('breakout','failure')),
    'session_vwap': ('reversion','continuation'),
    'value_area': ('reentry',),
    'quarter_hour': ('continuation','reversal'),
    'funding_clock': ('continuation','reversal'),
    'oi_quadrant': _QUADRANTS,
    'oi_spike': ('1h',),
    'funding_extreme': ('pre','post'),
    'ratio_extreme': ('decile',),
    LIQUIDATION_FAMILY: tuple(f'{mode}_{tail}' for mode in HYPOTHESES for tail, _ in PERCENTILES),
    CONTEXT_FAMILY: tuple(variant.name for variant in CONTEXT_VARIANTS),
}
_CLOCKS = {'quarter_hour', 'funding_clock'}


@dataclass(frozen=True, slots=True)
class Key:
    family: str
    variant: str
    tf: int
    side: int


def keys(selected: set[str]) -> Iterator[Key]:
    for family, variants in FAMILIES.items():
        if family not in selected:
            continue
        for variant in variants:
            sides = (1,) if '_price_up_' in variant else (-1,) if '_price_down_' in variant else (1,-1)
            for tf in TFS[:2] if family in _CLOCKS else TFS:
                for side in sides:
                    yield Key(family, variant, tf, side)


@dataclass(frozen=True, slots=True)
class Thresholds:
    oi: dict[tuple[int,int], tuple[float,float]]
    oi_z: dict[int, tuple[float,float]]
    ratio: dict[int, tuple[float,float]]
    funding: tuple[float,float]
    cascades: dict[tuple[int, str], CascadeThreshold] = field(default_factory=dict)
    context: ContextThresholds | None = None


def _tails(values, probability):
    if len(values) < 2:
        return NAN, NAN
    low, high = map(float, np.quantile(values, [probability, 1-probability]))
    return (low, high) if low < high else (NAN, NAN)


def fit_thresholds(frames: Iterable[Frame]) -> Thresholds:
    """Store compact positioning scalars only, not the candle or trade history."""
    oi = defaultdict(list)
    ratio = defaultdict(list)
    funding = []
    for f in frames:
        for lookback, (_, change) in zip((1,4), f.positioning):
            if math.isfinite(change):
                oi[f.tf, lookback].append(change)
        if math.isfinite(f.ratio):
            ratio[f.tf].append(f.ratio)
        if f.tf == 5 and f.minute in (5,485,965) and math.isfinite(f.funding_rate):
            funding.append(f.funding_rate)
    return Thresholds(
        {k: _tails(v, .2) for k, v in oi.items()},
        {tf: (float(np.mean(oi[tf,1])), float(np.std(oi[tf,1])))
         for tf in TFS if len(oi[tf,1]) >= 2},
        {tf: _tails(v, .1) for tf, v in ratio.items()}, _tails(funding, .1))


def signals(f: Frame, fit: Thresholds, selected: set[str], missing: Counter | None = None
            ) -> Iterator[tuple[Key, float | None]]:
    """Emit frozen setup events and optional structural target, without looking ahead."""
    def key(family, variant, side, cap=None):
        return Key(family, variant, f.tf, side), cap

    def ready(family, *values):
        valid = all(map(math.isfinite, (f.close, *values)))
        if not valid and missing is not None:
            missing[family] += 1
        return valid

    if 'prior_sweep' in selected and ready('prior_sweep', f.prior_high, f.prior_low):
        if f.low < f.prior_low <= f.close <= f.prior_high:
            yield key('prior_sweep', 'reclaim', 1)
        if f.high > f.prior_high >= f.close >= f.prior_low:
            yield key('prior_sweep', 'reclaim', -1)
    if 'prior_breakout' in selected and ready('prior_breakout', f.prior_high, f.prior_low, f.prev_close):
        if f.prev_close <= f.prior_high < f.close:
            yield key('prior_breakout', 'breakout', 1)
        if f.prev_close >= f.prior_low > f.close:
            yield key('prior_breakout', 'breakout', -1)
    if 'opening_range' in selected:
        for name, high, low in f.opening_ranges:
            if not ready('opening_range', high, low, f.prev_close):
                continue
            if f.prev_close <= high < f.close:
                yield key('opening_range', f'{name}_breakout', 1)
            if f.prev_close >= low > f.close:
                yield key('opening_range', f'{name}_breakout', -1)
            if f.low < low <= f.close <= high:
                yield key('opening_range', f'{name}_failure', 1)
            if f.high > high >= f.close >= low:
                yield key('opening_range', f'{name}_failure', -1)
    if 'session_vwap' in selected and ready('session_vwap', f.vwap, f.sigma) and f.sigma > 0:
        low, high = f.vwap-2*f.sigma, f.vwap+2*f.sigma
        if f.low <= low <= f.close <= high:
            yield key('session_vwap', 'reversion', 1)
        if f.high >= high >= f.close >= low:
            yield key('session_vwap', 'reversion', -1)
        if f.close > high:
            yield key('session_vwap', 'continuation', 1)
        if f.close < low:
            yield key('session_vwap', 'continuation', -1)
    if 'value_area' in selected and ready('value_area', f.vah, f.val, f.day_open) and f.value_reentry:
        if f.day_open > f.vah:
            yield key('value_area', 'reentry', -1, f.val)
        else:
            yield key('value_area', 'reentry', 1, f.vah)
    for name, eligible in (('quarter_hour', f.quarter_mark), ('funding_clock', f.funding_mark)):
        if name in selected and eligible and ready(name, f.previous_move, f.post_mark_move):
            if f.previous_move != 0 and f.post_mark_move != 0:
                variant = 'continuation' if f.previous_move*f.post_mark_move > 0 else 'reversal'
                yield key(name, variant, 1 if f.post_mark_move > 0 else -1)
    if 'oi_quadrant' in selected:
        for lookback, (price, oi) in zip((1,4), f.positioning):
            low, high = fit.oi.get((f.tf,lookback), (NAN,NAN))
            if not ready('oi_quadrant', price, oi, low, high) or price == 0:
                continue
            if (oi > 0 and oi >= high) or (oi < 0 and oi <= low):
                price_name, oi_name = ('up' if price > 0 else 'down'), ('up' if oi > 0 else 'down')
                yield key('oi_quadrant', f'{lookback}h_price_{price_name}_oi_{oi_name}', 1 if price > 0 else -1)
    if 'oi_spike' in selected:
        price, oi = f.positioning[0]
        mean, sd = fit.oi_z.get(f.tf, (NAN,NAN))
        if ready('oi_spike', price, oi, mean, sd) and sd > 0 and (oi-mean)/sd > 2 and price != 0:
            yield key('oi_spike', '1h', 1 if price > 0 else -1)
    if 'funding_extreme' in selected and f.funding_window is not None:
        low, high = fit.funding
        if ready('funding_extreme', f.funding_rate, low, high):
            if f.funding_rate <= low:
                yield key('funding_extreme', f.funding_window, 1)
            if f.funding_rate >= high:
                yield key('funding_extreme', f.funding_window, -1)
    if 'ratio_extreme' in selected:
        low, high = fit.ratio.get(f.tf, (NAN,NAN))
        if ready('ratio_extreme', f.ratio, low, high):
            if f.ratio <= low:
                yield key('ratio_extreme', 'decile', 1)
            if f.ratio >= high:
                yield key('ratio_extreme', 'decile', -1)