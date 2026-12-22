"""Causal rolling-box compression study with bounded daily streaming."""
from __future__ import annotations

from array import array
from collections import Counter, deque
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
import math
from typing import Callable, Iterator

import numpy as np

from backend_nautilus.analysis.edge_scan.stats import block_bootstrap_mean_ci
from backend_nautilus.analysis.setup_lab.source import MINUTES, MarketDay
from .source import CompressionMarketSource

TF_MINUTES = (5, 15, 60)
HORIZONS = (15, 30, 60)
SIDES = (1, -1)
BOX_BARS = 4
ATR_PERIOD = 14
Q_LEVEL = 0.20
IMBALANCE_THRESHOLD = 0.20
_IMBALANCE_THRESHOLD_DECIMAL = Decimal('0.20')
# Only selects the exact fallback; never used as an acceptance tolerance.
_BOUNDARY_SWITCH = 1e-9
DIAGNOSTIC_COST_BPS = 13.0
COUNT_FLOORS = {'design': 60, 'eval': 30}
DAY_FLOORS = {'design': 120, 'eval': 90}
GROUPS = (
    'base',
    'compressed',
    'base_flow_pass',
    'base_flow_reject',
    'base_flow_unknown',
    'compressed_flow_pass',
    'compressed_flow_reject',
    'compressed_flow_unknown',
)


@dataclass(frozen=True, slots=True)
class Config:
    design_from: date
    design_to: date
    eval_from: date
    eval_to: date
    cost_bps: float = DIAGNOSTIC_COST_BPS
    bootstrap_resamples: int = 1000
    seed: int = 12345
    min_free_ram_gb: float = 15.0
    max_rss_gb: float = 5.0
    low_priority: bool = False


@dataclass(frozen=True, slots=True)
class StudyResult:
    thresholds: dict[int, float]
    fit_n: dict[int, int]
    rows: list[dict]
    coverage: dict[str, dict]
    windows: dict[str, tuple[date, date]]
    config: Config


class TFBoxState:
    """One timeframe's causal box/ATR state; a gap resets all warmup."""

    __slots__ = ('tf', 'last_start', 'prev_close', 'recent', 'trs')

    def __init__(self, tf: int):
        self.tf = tf
        self.last_start: int | None = None
        self.prev_close: float | None = None
        self.recent: deque[tuple[float, float]] = deque(maxlen=BOX_BARS)
        self.trs: deque[float] = deque(maxlen=ATR_PERIOD)

    def reset(self) -> None:
        self.last_start = None
        self.prev_close = None
        self.recent.clear()
        self.trs.clear()

    def feed(self, abs_start: int, complete: bool, high: float, low: float,
             close: float) -> tuple[float, float, float, float] | None:
        """Consume one completed TF bar and return previous-box info before it."""
        if not complete:
            self.reset()
            return None
        if self.last_start is None or abs_start != self.last_start + self.tf:
            # Fresh start or a gap: do not connect true ranges across missing bars.
            self.prev_close = None
            self.recent.clear()
            self.trs.clear()
        box = None
        if len(self.trs) == ATR_PERIOD and len(self.recent) == BOX_BARS:
            atr = sum(self.trs) / ATR_PERIOD
            box_high = max(item[0] for item in self.recent)
            box_low = min(item[1] for item in self.recent)
            if (math.isfinite(atr) and atr > 0 and math.isfinite(box_high) and
                    math.isfinite(box_low)):
                width = box_high - box_low
                box = (box_high, box_low, atr, width / atr)
        if self.prev_close is None:
            true_range = high - low
        else:
            true_range = max(high - low, abs(high - self.prev_close),
                             abs(low - self.prev_close))
        self.trs.append(true_range)
        self.recent.append((high, low))
        self.prev_close = close
        self.last_start = abs_start
        return box


def trigger_side(close: float, box_high: float, box_low: float) -> int:
    """Strict mirrored close break beyond the opposite box edge."""
    if not (math.isfinite(close) and math.isfinite(box_high) and math.isfinite(box_low)):
        return 0
    if close > box_high:
        return 1
    if close < box_low:
        return -1
    return 0


def flow_status(side: int, volume: np.ndarray,
                taker_buy: np.ndarray) -> tuple[str, float]:
    """Same-direction signed aggressor imbalance: side * signed >= 0.20."""
    vol = np.asarray(volume, dtype=float)
    taker = np.asarray(taker_buy, dtype=float)
    if vol.shape != taker.shape or not np.isfinite(vol).all() or not np.isfinite(taker).all():
        return 'unknown', math.nan
    if (vol < 0).any() or (taker < 0).any() or (taker > vol).any():
        return 'unknown', math.nan
    total = float(vol.sum())
    taker_total = float(taker.sum())
    if not (math.isfinite(total) and total > 0 and math.isfinite(taker_total)):
        return 'unknown', math.nan
    imbalance = (2.0 * taker_total - total) / total
    if not math.isfinite(imbalance):
        return 'unknown', math.nan
    signed_approx = float(side) * imbalance
    # Fast float path unless the signed value is close enough to the inclusive
    # boundary that binary rounding could change the comparison direction.
    if abs(signed_approx - IMBALANCE_THRESHOLD) > _BOUNDARY_SWITCH:
        return ('pass' if signed_approx > IMBALANCE_THRESHOLD else 'reject'), imbalance
    volume_exact = sum((Decimal(str(float(value))) for value in vol), Decimal(0))
    taker_exact = sum((Decimal(str(float(value))) for value in taker), Decimal(0))
    if volume_exact <= 0 or not volume_exact.is_finite() or not taker_exact.is_finite():
        return 'unknown', math.nan
    imbalance_exact = (Decimal(2) * taker_exact - volume_exact) / volume_exact
    signed_exact = Decimal(side) * imbalance_exact
    status = 'pass' if signed_exact >= _IMBALANCE_THRESHOLD_DECIMAL else 'reject'
    return status, float(imbalance_exact)


def admit_event(admission: dict, key: tuple, entry_abs: int, horizon: int) -> bool:
    """One common chronological admission per TF/side/horizon."""
    next_allowed = admission.get(key)
    if next_allowed is not None and entry_abs < next_allowed:
        return False
    admission[key] = entry_abs + horizon
    return True


def resolve_outcome(side: int, entry_abs: int, horizon: int,
                    prev_bars: np.ndarray, next_bars: np.ndarray | None,
                    prev_day_ord: int, window_end_abs: int) -> tuple[str, float | None]:
    """Score exact next-open entry and open-at-entry+H exit, failing closed."""
    exit_abs = entry_abs + horizon
    if entry_abs >= window_end_abs or exit_abs >= window_end_abs:
        return 'split_censored', None
    prev_start = prev_day_ord * MINUTES
    next_start = prev_start + MINUTES

    def bar_at(abs_idx: int):
        if abs_idx < next_start:
            rel = abs_idx - prev_start
            if prev_bars is None or rel < 0 or rel >= len(prev_bars):
                return None
            return prev_bars[rel]
        rel = abs_idx - next_start
        if next_bars is None or rel < 0 or rel >= len(next_bars):
            return None
        return next_bars[rel]

    entry_bar = bar_at(entry_abs)
    if (entry_bar is None or not np.isfinite(entry_bar[:4]).all() or
            float(entry_bar[0]) <= 0):
        return 'entry_unavailable', None
    exit_bar = None
    for abs_idx in range(entry_abs, exit_abs + 1):
        bar = bar_at(abs_idx)
        if bar is None or not np.isfinite(bar[:4]).all() or float(bar[0]) <= 0:
            return 'path_unavailable', None
        if abs_idx == exit_abs:
            exit_bar = bar
    entry_price = float(entry_bar[0])
    exit_price = float(exit_bar[0]) if exit_bar is not None else math.nan
    if not (math.isfinite(entry_price) and math.isfinite(exit_price) and exit_price > 0):
        return 'path_unavailable', None
    gross = side * (exit_price / entry_price - 1.0) * 10_000.0
    if not math.isfinite(gross):
        return 'path_unavailable', None
    return 'scored', float(gross)


def _days(first: date, last: date) -> Iterator[date]:
    for offset in range((last - first).days + 1):
        yield first + timedelta(days=offset)


def _iter_tf_bars(market: MarketDay, day_ord: int, tf: int, *, with_flow: bool):
    bars = market.bars
    day_base = day_ord * MINUTES
    for p in range(0, MINUTES, tf):
        rows = bars[p:p + tf]
        complete = (rows.shape[0] == tf and bool(np.isfinite(rows).all()) and
                    float(rows[:, 2].min()) > 0)
        abs_start = day_base + p
        if not complete:
            yield abs_start, False, math.nan, math.nan, math.nan, None, None
            continue
        high = float(rows[:, 1].max())
        low = float(rows[:, 2].min())
        close = float(rows[-1, 3])
        if with_flow:
            yield (abs_start, True, high, low, close, rows[:, 4],
                   market.taker_buy[p:p + tf])
        else:
            yield abs_start, True, high, low, close, None, None


def _feed_day_states(market: MarketDay, day: date, states: dict[int, TFBoxState],
                     ratios: dict[int, array] | None,
                     safety_check: Callable[[], None]) -> None:
    day_ord = day.toordinal()
    for tf in TF_MINUTES:
        state = states[tf]
        for abs_start, complete, high, low, close, _volume, _taker in _iter_tf_bars(
                market, day_ord, tf, with_flow=False):
            box = state.feed(abs_start, complete, high, low, close)
            if ratios is not None and box is not None:
                ratios[tf].append(box[3])
        safety_check()


def fit_design(source: CompressionMarketSource, first: date, last: date, *,
               safety_check: Callable[[], None] = lambda: None
               ) -> tuple[dict[int, float], dict[int, int]]:
    """Fit q20 per TF from complete design boxes only; no outcomes read."""
    ratios = {tf: array('d') for tf in TF_MINUTES}
    states = {tf: TFBoxState(tf) for tf in TF_MINUTES}
    safety_check()
    warm = first - timedelta(days=1)
    _feed_day_states(source.day(warm), warm, states, None, safety_check)
    for day in _days(first, last):
        safety_check()
        _feed_day_states(source.day(day), day, states, ratios, safety_check)
    thresholds: dict[int, float] = {}
    fit_n: dict[int, int] = {}
    for tf in TF_MINUTES:
        values = np.asarray(ratios[tf], dtype=np.float64)
        fit_n[tf] = int(values.size)
        thresholds[tf] = float(np.quantile(values, Q_LEVEL)) if values.size else math.nan
    return thresholds, fit_n


@dataclass(frozen=True, slots=True)
class _Pending:
    tf: int
    side: int
    horizon: int
    entry_abs: int
    compressed: bool
    flow: str


class _GroupStats:
    __slots__ = ('admitted', 'entry_unavailable', 'path_unavailable', 'split_censored',
                 'flow_pass', 'flow_reject', 'flow_unknown', 'days')

    def __init__(self):
        self.admitted = 0
        self.entry_unavailable = 0
        self.path_unavailable = 0
        self.split_censored = 0
        self.flow_pass = 0
        self.flow_reject = 0
        self.flow_unknown = 0
        self.days: dict[int, list[float]] = {}

    def add(self, status: str, gross: float | None, entry_abs: int, flow: str) -> None:
        self.admitted += 1
        if flow == 'pass':
            self.flow_pass += 1
        elif flow == 'reject':
            self.flow_reject += 1
        else:
            self.flow_unknown += 1
        if status == 'scored':
            assert gross is not None
            day_ord = entry_abs // MINUTES
            self.days.setdefault(day_ord, []).append(float(gross))
        elif status == 'entry_unavailable':
            self.entry_unavailable += 1
        elif status == 'path_unavailable':
            self.path_unavailable += 1
        elif status == 'split_censored':
            self.split_censored += 1
        else:
            raise ValueError(f'unknown outcome status {status!r}')

    @property
    def scored(self) -> int:
        return sum(len(values) for values in self.days.values())

    @property
    def active_days(self) -> int:
        return len(self.days)

    def gross_mean(self) -> float | None:
        scored = self.scored
        if not scored:
            return None
        return sum(sum(values) for values in self.days.values()) / scored


def _coverage_empty() -> dict:
    return {
        'days_total': 0,
        'days_with_data': 0,
        'days_missing': 0,
        'days_complete': 0,
        'days_partial': 0,
        'minutes_expected': 0,
        'minutes_observed': 0,
        'minutes_missing': 0,
        'extra_filled_minutes': 0,
        'taker_buy_known_minutes': 0,
        'taker_buy_unknown_observed_minutes': 0,
        'missing_dates': [],
    }


def _accumulate_coverage(coverage: dict, market: MarketDay, day: date) -> None:
    observed = int(np.isfinite(market.bars[:, 0]).sum())
    coverage['days_total'] += 1
    if observed:
        coverage['days_with_data'] += 1
    else:
        coverage['days_missing'] += 1
        coverage['missing_dates'].append(day)
    if observed == MINUTES:
        coverage['days_complete'] += 1
    elif observed:
        coverage['days_partial'] += 1
    coverage['minutes_expected'] += MINUTES
    coverage['minutes_observed'] += observed
    coverage['minutes_missing'] += MINUTES - observed
    coverage['extra_filled_minutes'] += int(market.extra_minutes)
    taker_known = (int(np.isfinite(market.taker_buy).sum())
                   if market.taker_buy is not None else 0)
    taker_known = min(taker_known, observed)
    coverage['taker_buy_known_minutes'] += taker_known
    coverage['taker_buy_unknown_observed_minutes'] += observed - taker_known


def _evaluate_window(source: CompressionMarketSource, config: Config, window_name: str,
                     first: date, last: date, thresholds: dict[int, float],
                     safety_check: Callable[[], None]
                     ) -> tuple[dict, Counter, Counter, dict]:
    states = {tf: TFBoxState(tf) for tf in TF_MINUTES}
    safety_check()
    warm = first - timedelta(days=1)
    _feed_day_states(source.day(warm), warm, states, None, safety_check)
    admission: dict[tuple[int, int, int], int] = {}
    stats: dict[tuple[int, int, int, str], _GroupStats] = {}
    raw_counts: Counter = Counter()
    overlap_counts: Counter = Counter()
    pending: list[_Pending] = []
    coverage = _coverage_empty()
    prev_market: MarketDay | None = None
    prev_day_ord: int | None = None
    window_end_abs = (last.toordinal() + 1) * MINUTES

    def record(event: _Pending, status: str, gross: float | None) -> None:
        groups = ['base', f'base_flow_{event.flow}']
        if event.compressed:
            groups.extend(('compressed', f'compressed_flow_{event.flow}'))
        for group in groups:
            key = (event.tf, event.side, event.horizon, group)
            accumulator = stats.get(key)
            if accumulator is None:
                accumulator = _GroupStats()
                stats[key] = accumulator
            accumulator.add(status, gross, event.entry_abs, event.flow)

    for day in _days(first, last):
        safety_check()
        market = source.day(day)
        day_ord = day.toordinal()
        _accumulate_coverage(coverage, market, day)
        if pending:
            assert prev_market is not None and prev_day_ord is not None
            for event in pending:
                status, gross = resolve_outcome(
                    event.side, event.entry_abs, event.horizon,
                    prev_market.bars, market.bars, prev_day_ord, window_end_abs)
                record(event, status, gross)
            pending = []
        for tf in TF_MINUTES:
            state = states[tf]
            threshold = thresholds.get(tf, math.nan)
            for abs_start, complete, high, low, close, volume, taker in _iter_tf_bars(
                    market, day_ord, tf, with_flow=True):
                box = state.feed(abs_start, complete, high, low, close)
                if box is None:
                    continue
                box_high, box_low, _atr, ratio = box
                side = trigger_side(close, box_high, box_low)
                if side == 0:
                    continue
                raw_counts[(tf, side)] += 1
                flow, _imbalance = flow_status(side, volume, taker)
                compressed = bool(math.isfinite(threshold) and ratio <= threshold)
                entry_abs = abs_start + tf
                for horizon in HORIZONS:
                    key = (tf, side, horizon)
                    if not admit_event(admission, key, entry_abs, horizon):
                        overlap_counts[(tf, side, horizon)] += 1
                        continue
                    pending.append(_Pending(tf, side, horizon, entry_abs,
                                            compressed, flow))
        prev_market = market
        prev_day_ord = day_ord

    if pending:
        assert prev_market is not None and prev_day_ord is not None
        for event in pending:
            status, gross = resolve_outcome(
                event.side, event.entry_abs, event.horizon,
                prev_market.bars, None, prev_day_ord, window_end_abs)
            record(event, status, gross)
    return stats, raw_counts, overlap_counts, coverage


def _build_rows(stats: dict, raw_counts: Counter, overlap_counts: Counter,
                window_name: str, config: Config) -> list[dict]:
    rows: list[dict] = []
    count_floor = COUNT_FLOORS[window_name]
    days_floor = DAY_FLOORS[window_name]
    empty = _GroupStats()
    for tf in TF_MINUTES:
        for side in SIDES:
            side_name = 'LONG' if side == 1 else 'SHORT'
            for horizon in HORIZONS:
                base = stats.get((tf, side, horizon, 'base'), empty)
                base_mean = base.gross_mean()
                compressed = stats.get((tf, side, horizon, 'compressed'), empty)
                retention = (compressed.admitted / base.admitted
                             if base.admitted else None)
                for group in GROUPS:
                    accumulator = stats.get((tf, side, horizon, group), empty)
                    scored = accumulator.scored
                    active_days = accumulator.active_days
                    gross_mean = accumulator.gross_mean()
                    if scored:
                        ci = block_bootstrap_mean_ci(
                            accumulator.days,
                            resamples=config.bootstrap_resamples,
                            seed=config.seed)
                        ci_low, ci_high = ci.low, ci.high
                    else:
                        ci_low = ci_high = None
                    delta = (gross_mean - base_mean
                             if gross_mean is not None and base_mean is not None
                             else None)
                    margin = (gross_mean - config.cost_bps
                              if gross_mean is not None else None)
                    count_met = scored >= count_floor
                    days_met = active_days >= days_floor
                    rows.append({
                        'window': window_name,
                        'tf_minutes': tf,
                        'side': side_name,
                        'horizon_minutes': horizon,
                        'group': group,
                        'is_common_cohort': group == 'base',
                        'common_raw_breaks': int(raw_counts.get((tf, side), 0)),
                        'common_overlap_rejected': int(overlap_counts.get((tf, side, horizon), 0)),
                        'admitted': accumulator.admitted,
                        'scored': scored,
                        'entry_unavailable': accumulator.entry_unavailable,
                        'path_unavailable': accumulator.path_unavailable,
                        'split_censored': accumulator.split_censored,
                        'active_days': active_days,
                        'flow_pass': accumulator.flow_pass,
                        'flow_reject': accumulator.flow_reject,
                        'flow_unknown': accumulator.flow_unknown,
                        'gross_mean_bps': gross_mean,
                        'gross_day_ci_low_bps': ci_low,
                        'gross_day_ci_high_bps': ci_high,
                        'base_gross_mean_bps': base_mean,
                        'delta_vs_base_bps': delta,
                        'common_base_admitted': base.admitted,
                        'compressed_retention': retention,
                        'diagnostic_cost_bps': config.cost_bps,
                        'margin_after_cost_bps': margin,
                        'count_floor': count_floor,
                        'days_floor': days_floor,
                        'count_floor_met': count_met,
                        'days_floor_met': days_met,
                        'floors_met': count_met and days_met,
                    })
    return rows


def run_study(source: CompressionMarketSource, config: Config, *,
              safety_check: Callable[[], None] = lambda: None) -> StudyResult:
    """Fit on design only, then report design and evaluation observational groups."""
    if not (config.design_from <= config.design_to < config.eval_from <= config.eval_to):
        raise ValueError('design and evaluation must be ordered, non-overlapping UTC windows')
    thresholds, fit_n = fit_design(
        source, config.design_from, config.design_to, safety_check=safety_check)
    design_stats, design_raw, design_overlap, design_cov = _evaluate_window(
        source, config, 'design', config.design_from, config.design_to,
        thresholds, safety_check)
    eval_stats, eval_raw, eval_overlap, eval_cov = _evaluate_window(
        source, config, 'eval', config.eval_from, config.eval_to,
        thresholds, safety_check)
    rows = (_build_rows(design_stats, design_raw, design_overlap, 'design', config) +
            _build_rows(eval_stats, eval_raw, eval_overlap, 'eval', config))
    return StudyResult(
        thresholds,
        fit_n,
        rows,
        {'design': design_cov, 'eval': eval_cov},
        {'design': (config.design_from, config.design_to),
         'eval': (config.eval_from, config.eval_to)},
        config,
    )
