"""Causal rolling forceOrder notional and design-frozen cascade events."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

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
