"""Research-only walk over two disjoint UTC windows."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date
import math
from typing import Callable

import numpy as np

from .features import DAY, iter_features
from .setups import Thresholds, fit_thresholds, keys, signals
from .simulation import PositionBook, exit_grid
from .source import MarketSource, MINUTES, MINUTE_MS, start_ms
from .statistics import TradeStats, adjust_pvalues, is_survivor


@dataclass(frozen=True, slots=True)
class Config:
    design: tuple[date,date]
    holdout: tuple[date,date]
    selected: set[str]
    cost_bps: float = 13.
    min_n: int = 60
    bh_q: float = .05
    resamples: int = 1000
    seed: int = 12345


@dataclass(frozen=True, slots=True)
class Result:
    rows: list[dict]
    coverage: dict
    missing: dict
    thresholds: Thresholds


def _coverage(source, day, data):
    counts = tuple(int(np.isfinite(a).sum()) for a in (data.bars[:, 0], data.oi, data.ratio))
    funding = sum(start_ms(day)+i*MINUTE_MS in source.funding for i in (0,480,960))
    return (*counts, funding, data.extra_minutes)


def _window(source, config, window, variants, thresholds, check):
    books = {key: PositionBook(exit_grid(key.tf), config.cost_bps) for key in variants}
    stats = {key: [TradeStats() for _ in book.configs] for key, book in books.items()}
    missing = Counter()
    coverage = {}
    day = None
    bars = None
    for f in iter_features(source, *window, safety_check=check):
        if f.day != day:
            day = f.day
            market = source.day(day)
            coverage[day] = _coverage(source, day, market)
            bars = market.bars
            if day < window[1]:
                # Trade execution only: feature computation never sees this buffer.
                bars = np.concatenate((bars, source.day(day+DAY).bars[:720]))
            offset = (day-window[0]).days*MINUTES
        if f.minute % 60 == 0:
            check()
        if not math.isfinite(f.close):
            missing[f'incomplete_{f.tf}m'] += 1
        for key, target in signals(f, thresholds, config.selected, missing):
            trades = books[key].consume(bars, f.minute, key.side, f.atr, offset=offset, target_cap=target)
            for i, trade in enumerate(trades):
                if trade is not None:
                    stats[key][i].record((offset+f.minute)//MINUTES, trade)
    result = {}
    for key, book in books.items():
        check()
        for i, (cfg, acc) in enumerate(zip(book.configs, stats.pop(key))):
            result[key,cfg] = acc.summarize(config.min_n, config.resamples, config.seed) | {
                'skipped_entry_gap': int(book.missing_entries[i]),
                'skipped_path_gap': int(book.missing_paths[i]),
                'skipped_window_end': int(book.window_ends[i]),
                'skipped_invalid_levels_or_atr': int(book.invalid_levels[i]),
                'skipped_overlap': int(book.overlapping[i]),
            }
    return result, missing, coverage


def _neighbors(grid):
    dimensions = [sorted({getattr(c, name) for c in grid}) for name in (
        'stop_atr','target_r','timeout_minutes','partial')]
    coordinates = {tuple(axis.index(value) for axis, value in zip(dimensions, (
        c.stop_atr,c.target_r,c.timeout_minutes,c.partial))): c for c in grid}
    result = {}
    for point, cfg in coordinates.items():
        result[cfg] = tuple(coordinates[new] for axis in range(4) for step in (-1,1)
                            if (new := point[:axis]+(point[axis]+step,)+point[axis+1:]) in coordinates)
    return result


def run(source: MarketSource, config: Config, *, safety_check: Callable = lambda: None) -> Result:
    variants = tuple(keys(config.selected))
    needs_fit = config.selected & {'oi_quadrant', 'oi_spike', 'ratio_extreme', 'funding_extreme'}
    thresholds = fit_thresholds(iter_features(source, *config.design, safety_check=safety_check) if needs_fit else ())
    design, md, cd = _window(source, config, config.design, variants, thresholds, safety_check)
    holdout, mh, ch = _window(source, config, config.holdout, variants, thresholds, safety_check)
    adjusted = adjust_pvalues([row['p'] for row in design.values()], config.bh_q)
    neighbors = {tf: _neighbors(exit_grid(tf)) for tf in (5,15,60)}
    rows = []
    for ((key, cfg), d), q in zip(design.items(), adjusted):
        h = holdout[key,cfg]
        if len(rows) % 256 == 0:
            safety_check()
        grid_neighbors = neighbors[key.tf][cfg]
        robust = sum((design[key,n]['mean_net_bps'] or 0.) > 0 and
                     (holdout[key,n]['mean_net_bps'] or 0.) > 0 for n in grid_neighbors)
        survivor = is_survivor(q=q, bh_q=config.bh_q, design_mean=d['mean_net_bps'] or 0.,
                               design_low=d['ci_low'] or 0., holdout_n=h['n'],
                               holdout_mean=h['mean_net_bps'] or 0., holdout_pf=h['pf'] or 0.,
                               min_n=config.min_n)
        rows.append(dict(family=key.family, setup=key.variant, tf_minutes=key.tf,
                         side='LONG' if key.side == 1 else 'SHORT', stop_atr=cfg.stop_atr,
                         target_r=cfg.target_r, timeout_minutes=cfg.timeout_minutes, partial=cfg.partial,
                         design_q=q, design_bh_significant=q <= config.bh_q, survivor=survivor,
                         robustness=robust/len(grid_neighbors),
                         **{f'{label}_{k}':v for label, metrics in [('design',d),('holdout',h)]
                            for k,v in metrics.items()}))
    return Result(rows, {'design':cd, 'holdout':ch}, {'design':md, 'holdout':mh}, thresholds)