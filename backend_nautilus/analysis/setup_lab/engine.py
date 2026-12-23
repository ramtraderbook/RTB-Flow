"""Research-only walk over two disjoint UTC windows."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date
from itertools import groupby
import math
from pathlib import Path
from typing import Callable

import numpy as np

from .features import DAY, TFS, iter_features, session_moments
from .liquidations import (
    CascadeEvents, CONTEXT_FAMILY, CONTEXT_VARIANTS, ContextEvents,
    EXHAUSTION_MAX_WAIT, VWAP_DISTANCE_ATR, context_displacement, context_oi_change,
    context_trend_return, context_vwap_features, exhaustion_entry, fit_cascades, fit_context,
    rolling_notionals, rolling_quote_volumes, FAMILY as LIQUIDATION_FAMILY,
)
from .setups import Key, Thresholds, fit_thresholds, fp_signals, keys, mp_signals, signals
from .volume_profile import FAMILY as VP_FAMILY
from .market_profile import FAMILY as MP_FAMILY, fit_mp_thresholds
from .footprint import FAMILY as FOOTPRINT_FAMILY, fit_footprint_thresholds
from .l2_zone import (
    FAMILY as L2_FAMILY, L2ZoneThresholds, build_event_uplift_rows,
    day_event_signals as l2_day_events, fit_l2_zone_thresholds,
)
from .simulation import (
    MakerConfig, PositionBook, exit_grid, l2_exit_grid, mp_exit_grid,
    simulate_trade,
)
from .source import LIQUIDATION_SIDES, MarketSource, MINUTES, MINUTE_MS, start_ms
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
    entry_model: str = 'taker'
    maker_offset_bps: float = 2.
    maker_timeout_minutes: int = 5
    maker_fill_rule: str = 'cross'
    maker_bps: float = 2.
    tp_maker: bool = False
    taker_side_bps: float | None = None
    l2_zone_dir: Path | None = None


def _maker_config(config: Config) -> MakerConfig | None:
    if config.entry_model not in ('taker', 'maker'):
        raise ValueError('entry_model must be taker or maker')
    if config.entry_model == 'taker':
        return None
    taker_side = (config.taker_side_bps if config.taker_side_bps is not None
                  else config.cost_bps / 2)
    return MakerConfig(offset_bps=config.maker_offset_bps,
                       timeout_minutes=config.maker_timeout_minutes,
                       fill_rule=config.maker_fill_rule,
                       maker_bps=config.maker_bps,
                       taker_side_bps=taker_side,
                       tp_maker=config.tp_maker)


@dataclass(frozen=True, slots=True)
class Result:
    rows: list[dict]
    coverage: dict
    missing: dict
    thresholds: Thresholds
    liquidation_gaps: dict[str, list[date]] = field(default_factory=dict)
    footprint_gaps: dict[str, list[tuple[date, str]]] = field(default_factory=dict)
    l2_zone: dict | None = None


def _coverage(source, day, data):
    counts = tuple(int(np.isfinite(a).sum()) for a in (data.bars[:, 0], data.oi, data.ratio))
    funding = sum(start_ms(day)+i*MINUTE_MS in source.funding for i in (0,480,960))
    return (*counts, funding, data.extra_minutes)


def _window(source, config, window, variants, thresholds, check, maker: MakerConfig | None = None):
    mp_on = MP_FAMILY in config.selected
    fp_on = FOOTPRINT_FAMILY in config.selected
    l2_on = L2_FAMILY in config.selected
    managed = mp_on or fp_on
    books = {key: PositionBook(
        l2_exit_grid(key.tf) if key.family == L2_FAMILY else
        mp_exit_grid(key.tf) if key.family in (MP_FAMILY, FOOTPRINT_FAMILY) else exit_grid(key.tf),
        config.cost_bps, maker=maker) for key in variants}
    stats = {key: [TradeStats() for _ in book.configs] for key, book in books.items()}
    missing = Counter()
    coverage = {}
    fp_gaps = []
    l2_stats = {'admitted': 0, 'excluded': 0} if l2_on else None
    l2_exit_configs = l2_exit_grid(1) if l2_on else ()
    l2_event_base: dict = {}
    l2_event_triggered: dict = {}
    cascade_events = CascadeEvents(thresholds.cascades) if LIQUIDATION_FAMILY in config.selected else None
    context_events = ContextEvents(thresholds.context) if CONTEXT_FAMILY in config.selected else None
    previous_liquidations = None
    previous_quotes = None
    context_pending = []
    liquidation_gaps = []
    previous_atr = dict.fromkeys(TFS, math.nan)
    lookahead = 720 + (maker.timeout_minutes if maker is not None else 0)

    def consume(key, target, minute, atr, bars, offset, reference_close=None,
                trigger_level=None):
        trades = books[key].consume(bars, minute, key.side, atr, offset=offset, target_cap=target,
                                    reference_close=reference_close,
                                    trigger_level=trigger_level)
        for i, trade in enumerate(trades):
            if trade is not None:
                # Maker trades can fill on a later UTC day than the scheduled signal.
                stats[key][i].record((offset+trade.entry_index)//MINUTES, trade)

    frames = iter_features(source, *window, safety_check=check,
                           vp_levels=VP_FAMILY in config.selected or fp_on,
                           mp_structure=MP_FAMILY in config.selected,
                           footprint=fp_on,
                           footprint_thresholds=thresholds.footprint)
    for day, daily_frames in groupby(frames, key=lambda f: f.day):
        market = source.day(day)
        coverage[day] = _coverage(source, day, market)
        bars = market.bars
        if day < window[1]:
            # Trade execution only: signal computation never sees this buffer.
            bars = np.concatenate((bars, source.day(day+DAY).bars[:lookahead]))
        offset = (day-window[0]).days*MINUTES
        atr_at_close = {(tf, 0): atr for tf, atr in previous_atr.items()}
        for f in daily_frames:
            if f.minute % 60 == 0:
                check()
            if not math.isfinite(f.close):
                missing[f'incomplete_{f.tf}m'] += 1
            for key, target in signals(f, thresholds, config.selected, missing):
                consume(key, target, f.minute, f.atr, bars, offset, reference_close=f.close)
            if mp_on:
                for key, target, trigger in mp_signals(f, thresholds, missing):
                    consume(key, target, f.minute, f.atr, bars, offset,
                            reference_close=f.close, trigger_level=trigger)
            if fp_on:
                for key, target, trigger in fp_signals(f, thresholds, missing):
                    consume(key, target, f.minute, f.atr, bars, offset,
                            reference_close=f.close, trigger_level=trigger)
            if cascade_events is not None or context_events is not None:
                atr_at_close[f.tf, f.minute] = f.atr
        if l2_on:
            if config.l2_zone_dir is None:
                raise ValueError('l2_zone_trigger requires l2_zone_dir')
            l2_thresholds = thresholds.l2_zone or L2ZoneThresholds(math.nan)
            for minute, zone, side, triggers in l2_day_events(
                    source, day, config.l2_zone_dir, l2_thresholds,
                    missing=missing, stats=l2_stats):
                reference_close = float(market.bars[minute-1, 3])
                for trigger in triggers:
                    key = Key(L2_FAMILY, f'{zone}_{trigger}', 1, side)
                    consume(key, None, minute, 1.0, bars, offset,
                            reference_close=reference_close)
                for cfg_index, cfg in enumerate(l2_exit_configs):
                    trade = simulate_trade(
                        bars, minute, side, 1.0, cfg, cost_bps=config.cost_bps,
                        reference_close=reference_close, maker=maker)
                    if trade is None:
                        continue
                    entry_day = (offset + trade.entry_index) // MINUTES
                    l2_event_base.setdefault((zone, side, cfg_index), []).append(
                        (entry_day, trade.gross_bps))
                    for trigger in triggers:
                        l2_event_triggered.setdefault(
                            (zone, side, cfg_index, trigger), []).append(
                                (entry_day, trade.gross_bps))
        if fp_on:
            status = source.footprint_status(day)
            if status != 'ok':
                fp_gaps.append((day, status or 'missing'))
        if cascade_events is not None or context_events is not None:
            current = source.liquidations(day)
            rolling = None
            if current is None:
                liquidation_gaps.append(day)
            else:
                rolling = rolling_notionals(previous_liquidations, current)
                if cascade_events is not None:
                    for event in cascade_events.day(rolling, offset):
                        check()
                        if not math.isfinite(market.bars[event.minute-1, 3]):
                            missing[f'{LIQUIDATION_FAMILY}_close'] += 1
                            continue
                        # Use only the most recent aligned ATR at or before this 1m close.
                        atr = atr_at_close[event.tf, event.minute // event.tf * event.tf]
                        for mode, side in (('fade', event.fade_side), ('continuation', -event.fade_side)):
                            key = Key(LIQUIDATION_FAMILY, f'{mode}_{event.percentile}', event.tf, side)
                            consume(key, None, event.minute, atr, bars, offset,
                                    reference_close=float(market.bars[event.minute-1, 3]))
            context_entries = []
            if current is not None and context_events is not None:
                quotes = rolling_quote_volumes(previous_quotes, market.quote_volume)
                previous_market = source.day(day - DAY)
                moments, _ = session_moments(market.bars)
                next_day_liq = source.liquidations(day + DAY) if day < window[1] else None
                for event in context_events.day(rolling, quotes, offset):
                    check()
                    if not math.isfinite(market.bars[event.minute-1, 3]):
                        missing[f'{CONTEXT_FAMILY}_close'] += 1
                        continue
                    atr = atr_at_close[event.tf, event.minute // event.tf * event.tf]
                    forced = event.forced_dir
                    displacement = context_displacement(previous_market.bars, market.bars, event.minute,
                                                        event.tf, atr, forced)
                    trend_return = context_trend_return(previous_market.bars, market.bars, event.minute)
                    vwap, _, vwap_distance = context_vwap_features(moments, market.bars, event.minute, atr)
                    oi_change = context_oi_change(previous_market.oi, market.oi, event.minute, event.tf)
                    close = float(market.bars[event.minute-1, 3])
                    side_name = 'SELL' if forced == -1 else 'BUY'
                    side_col = LIQUIDATION_SIDES.index(side_name)
                    next_series = (next_day_liq[:, side_col] if next_day_liq is not None else None)
                    median = thresholds.context.median[side_name][1]
                    entry_cache = {}
                    for variant in CONTEXT_VARIANTS:
                        if variant.trigger != event.trigger:
                            continue
                        if not math.isfinite(displacement):
                            missing[f'{CONTEXT_FAMILY}_displacement_missing'] += 1
                            continue
                        if displacement < variant.displacement:
                            continue
                        ok = True
                        if variant.context == 'trend':
                            if not math.isfinite(trend_return) or trend_return == 0:
                                missing[f'{CONTEXT_FAMILY}_trend_missing'] += 1
                                continue
                            ok = (1 if trend_return > 0 else -1) == -forced
                        elif variant.context == 'vwap':
                            if not (math.isfinite(vwap) and math.isfinite(close)):
                                missing[f'{CONTEXT_FAMILY}_vwap_missing'] += 1
                                continue
                            ok = (close - vwap) * forced > 0
                        elif variant.context == 'vwapdist':
                            if not math.isfinite(vwap_distance):
                                missing[f'{CONTEXT_FAMILY}_vwap_missing'] += 1
                                continue
                            ok = vwap_distance >= VWAP_DISTANCE_ATR
                        elif variant.context == 'oi':
                            if not math.isfinite(oi_change):
                                missing[f'{CONTEXT_FAMILY}_oi_unknown'] += 1
                                continue
                            ok = oi_change < 0
                        if not ok:
                            continue
                        trade_side = -forced if variant.mode == 'fade' else forced
                        key = Key(CONTEXT_FAMILY, variant.name, event.tf, trade_side)
                        if variant.entry == 'next':
                            entry_minute = event.minute
                        else:
                            k = int(variant.entry[3:])
                            if k not in entry_cache:
                                entry_cache[k] = exhaustion_entry(
                                    current[:, side_col], next_series, event.minute, k, median,
                                    max_wait=EXHAUSTION_MAX_WAIT,
                                    close_known=lambda candidate: (
                                        candidate - 1 < len(bars) and
                                        math.isfinite(bars[candidate - 1, 3])))
                            entry_minute, reason = entry_cache[k]
                            if entry_minute is None:
                                missing[f'{CONTEXT_FAMILY}_{variant.entry}_{reason}'] += 1
                                continue
                        entry_close = (close if variant.entry == 'next'
                                       else float(bars[entry_minute - 1, 3]))
                        context_entries.append((offset + entry_minute, key, atr, entry_close))
            if context_events is not None:
                available = list(context_pending)
                deferred = []
                for item in context_entries:
                    if item[0] >= offset + MINUTES and day < window[1]:
                        deferred.append(item)
                    else:
                        available.append(item)
                for abs_entry, key, atr, entry_close in sorted(
                        available, key=lambda item: (item[0], item[1].variant, item[1].tf, item[1].side)):
                    consume(key, None, abs_entry - offset, atr, bars, offset,
                            reference_close=entry_close)
                context_pending = deferred
            previous_liquidations = current
            previous_quotes = market.quote_volume
            previous_atr = {tf: atr_at_close[tf, MINUTES] for tf in TFS}
    result = {}
    for key, book in books.items():
        check()
        for i, (cfg, acc) in enumerate(zip(book.configs, stats.pop(key))):
            summary = acc.summarize(config.min_n, config.resamples, config.seed,
                                    extra_reasons=managed) | {
                'skipped_entry_gap': int(book.missing_entries[i]),
                'skipped_path_gap': int(book.missing_paths[i]),
                'skipped_window_end': int(book.window_ends[i]),
                'skipped_invalid_levels_or_atr': int(book.invalid_levels[i]),
                'skipped_overlap': int(book.overlapping[i]),
            }
            if maker is not None:
                filled = int(book.filled_entries[i])
                missed = int(book.missed_entries[i])
                attempts = filled + missed
                summary |= {
                    'filled_entries': filled,
                    'missed_entries': missed,
                    'fill_rate': filled / attempts if attempts else None,
                    'mean_entry_improvement_bps': (
                        float(book.entry_improvement_sum[i]) / filled if filled else None),
                }
            result[key,cfg] = summary
    if l2_on:
        l2_stats['event_rows'] = build_event_uplift_rows(
            l2_event_base, l2_event_triggered, l2_exit_configs,
            window='design' if window == config.design else 'holdout',
            resamples=config.resamples, seed=config.seed)
    return result, missing, coverage, liquidation_gaps, fp_gaps, l2_stats


def _neighbors(grid):
    fields = ('management', 'stop_atr', 'target_r', 'timeout_minutes', 'partial')
    active = [name for name in fields
              if len({getattr(c, name, 'grid') for c in grid}) > 1]
    dimensions = [sorted({getattr(c, name, 'grid') for c in grid}) for name in active]
    coordinates = {tuple(axis.index(getattr(c, name, 'grid')) for axis, name in zip(
        dimensions, active)): c for c in grid}
    result = {}
    for point, cfg in coordinates.items():
        result[cfg] = tuple(coordinates[new]
                            for axis in range(len(active)) for step in (-1, 1)
                            if (new := point[:axis]+(point[axis]+step,)+point[axis+1:])
                            in coordinates)
    return result


def run(source: MarketSource, config: Config, *, safety_check: Callable = lambda: None) -> Result:
    variants = tuple(keys(config.selected))
    l2_on = L2_FAMILY in config.selected
    if l2_on and config.l2_zone_dir is None:
        raise ValueError('l2_zone_trigger requires l2_zone_dir')
    needs_fit = config.selected & {'oi_quadrant', 'oi_spike', 'ratio_extreme', 'funding_extreme'}
    thresholds = fit_thresholds(iter_features(source, *config.design, safety_check=safety_check) if needs_fit else ())
    if LIQUIDATION_FAMILY in config.selected:
        thresholds = replace(thresholds, cascades=fit_cascades(source, *config.design, safety_check=safety_check))
    if CONTEXT_FAMILY in config.selected:
        thresholds = replace(thresholds, context=fit_context(source, *config.design, safety_check=safety_check))
    mp_on = MP_FAMILY in config.selected
    fp_on = FOOTPRINT_FAMILY in config.selected
    managed = mp_on or fp_on
    if mp_on:
        thresholds = replace(thresholds, mp=fit_mp_thresholds(
            source, *config.design, safety_check=safety_check))
    if fp_on:
        thresholds = replace(thresholds, footprint=fit_footprint_thresholds(
            source, *config.design, safety_check=safety_check))
    if l2_on:
        thresholds = replace(thresholds, l2_zone=fit_l2_zone_thresholds(
            source, *config.design, config.l2_zone_dir, safety_check=safety_check))
    maker = _maker_config(config)
    design, md, cd, ld, fd, dl2 = _window(source, config, config.design, variants, thresholds,
                                          safety_check, maker=maker)
    holdout, mh, ch, lh, fh, hl2 = _window(source, config, config.holdout, variants,
                                           thresholds, safety_check, maker=maker)
    adjusted = adjust_pvalues([row['p'] for row in design.values()], config.bh_q)
    neighbors = {('base', tf): _neighbors(exit_grid(tf)) for tf in (5, 15, 60)}
    if managed:
        neighbors.update({('mp', tf): _neighbors(mp_exit_grid(tf)) for tf in (5, 15, 60)})
    if l2_on:
        neighbors[('l2', 1)] = _neighbors(l2_exit_grid(1))
    rows = []
    for ((key, cfg), d), q in zip(design.items(), adjusted):
        h = holdout[key,cfg]
        if len(rows) % 256 == 0:
            safety_check()
        grid_neighbors = (
            neighbors[('mp', key.tf)] if key.family in (MP_FAMILY, FOOTPRINT_FAMILY)
            else neighbors[('l2', key.tf)] if key.family == L2_FAMILY
            else neighbors[('base', key.tf)])[cfg]
        robust = sum((design[key,n]['mean_net_bps'] or 0.) > 0 and
                     (holdout[key,n]['mean_net_bps'] or 0.) > 0 for n in grid_neighbors)
        survivor = is_survivor(q=q, bh_q=config.bh_q, design_mean=d['mean_net_bps'] or 0.,
                               design_low=d['ci_low'] or 0., holdout_n=h['n'],
                               holdout_mean=h['mean_net_bps'] or 0., holdout_pf=h['pf'] or 0.,
                               min_n=config.min_n)
        row = dict(family=key.family, setup=key.variant, tf_minutes=key.tf,
                   side='LONG' if key.side == 1 else 'SHORT', stop_atr=cfg.stop_atr,
                   target_r=cfg.target_r, timeout_minutes=cfg.timeout_minutes, partial=cfg.partial,
                   design_q=q, design_bh_significant=q <= config.bh_q, survivor=survivor,
                   robustness=robust/len(grid_neighbors) if grid_neighbors else 0.,
                   **{f'{label}_{k}':v for label, metrics in [('design',d),('holdout',h)]
                      for k,v in metrics.items()})
        if managed:
            row['management'] = cfg.management
        if maker is not None:
            row.update({
                'entry_model': 'maker',
                'maker_offset_bps': config.maker_offset_bps,
                'maker_timeout_minutes': config.maker_timeout_minutes,
                'maker_fill_rule': config.maker_fill_rule,
                'maker_bps': config.maker_bps,
                'tp_maker': config.tp_maker,
            })
        rows.append(row)
    gaps = ({'design': ld, 'holdout': lh}
            if LIQUIDATION_FAMILY in config.selected or CONTEXT_FAMILY in config.selected else {})
    footprint_gaps = {'design': fd, 'holdout': fh} if fp_on else {}
    l2_info = ({'design': dl2, 'holdout': hl2,
                'l2_zone_dir': str(Path(config.l2_zone_dir).resolve())} if l2_on else None)
    return Result(rows, {'design':cd, 'holdout':ch}, {'design':md, 'holdout':mh}, thresholds,
                  gaps, footprint_gaps, l2_info)