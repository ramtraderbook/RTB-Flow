"""Causal BTC trend-pullback study with bounded daily streaming and fixed holds."""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
from datetime import date, timedelta
import math
import re
from typing import Callable

import numpy as np

from backend_nautilus.analysis.compression_study.engine import (
    admit_event, flow_status, resolve_outcome,
)
from backend_nautilus.analysis.compression_study.source import CompressionMarketSource
from backend_nautilus.analysis.edge_scan.stats import block_bootstrap_mean_ci
from backend_nautilus.analysis.setup_lab.source import MINUTES, MarketDay

TRIGGER_TF = 5
PULLBACK_TF = 15
TREND_TF = 60
TIME_FRAMES = (TRIGGER_TF, PULLBACK_TF, TREND_TF)
HORIZONS = (15, 30, 60, 120)
SIDES = (1, -1)
TRIGGER_LOOKBACK = 3
PULLBACK_BARS = 8
ATR_PERIOD = 14
EMA_PERIOD = 20
EMA_HISTORY = 5  # current EMA plus the value four completed bars earlier
EMA_ALPHA = 2.0 / (EMA_PERIOD + 1.0)
DIAGNOSTIC_COST_BPS = 13.0
DESIGN_COUNT_FLOOR = 60
DESIGN_DAY_FLOOR = 120
OTHER_COUNT_FLOOR = 30
OTHER_DAY_FLOOR = 90
GROUPS = ('A', 'B', 'C', 'A_not_B', 'B_flow_reject', 'B_flow_unknown')
PREREGISTERED_WINDOWS = (
    ('design', date(2020, 1, 2), date(2022, 12, 31)),
    ('eval', date(2023, 1, 1), date(2025, 10, 31)),
    ('later', date(2026, 1, 1), date(2026, 12, 12)),
)
LABEL_PATTERN = re.compile(r'^[A-Za-z0-9_-]+$')


@dataclass(frozen=True, slots=True)
class Window:
    name: str
    first: date
    last: date


@dataclass(frozen=True, slots=True)
class Config:
    windows: tuple[Window, ...]
    cost_bps: float = DIAGNOSTIC_COST_BPS
    bootstrap_resamples: int = 1000
    seed: int = 12345
    min_free_ram_gb: float = 15.0
    max_rss_gb: float = 5.0
    low_priority: bool = False


@dataclass(frozen=True, slots=True)
class StudyResult:
    rows: list[dict]
    coverage: dict[str, dict]
    windows: dict[str, tuple[date, date]]
    config: Config


def validate_windows(windows) -> tuple[Window, ...]:
    """Require one or more uniquely labelled, ordered, non-overlapping windows."""
    if not isinstance(windows, (tuple, list)) or not windows:
        raise ValueError('at least one labelled window is required')
    validated: list[Window] = []
    seen: set[str] = set()
    previous_last: date | None = None
    for window in windows:
        if not isinstance(window, Window):
            raise ValueError('window entries must be Window instances')
        if (not isinstance(window.name, str) or not window.name
                or LABEL_PATTERN.fullmatch(window.name) is None):
            raise ValueError(f'invalid window label: {window.name!r}')
        if window.name in seen:
            raise ValueError(f'duplicate window label: {window.name}')
        if (not isinstance(window.first, date) or not isinstance(window.last, date)
                or window.first > window.last):
            raise ValueError(f'window {window.name}: invalid inclusive UTC date range')
        if previous_last is not None and window.first <= previous_last:
            raise ValueError('windows must be ordered and non-overlapping inclusive UTC ranges')
        seen.add(window.name)
        validated.append(window)
        previous_last = window.last
    return tuple(validated)


def window_floors(name: str) -> tuple[int, int]:
    """Design uses 60/120; eval and every other label use 30/90."""
    if name == 'design':
        return DESIGN_COUNT_FLOOR, DESIGN_DAY_FLOOR
    return OTHER_COUNT_FLOOR, OTHER_DAY_FLOOR


class TrendState:
    """Causal 1h EMA20 trend state; incomplete/gap bars reset warmup."""

    __slots__ = ('tf', 'last_start', 'count', 'seed', 'ema', 'history', 'last_close')

    def __init__(self, tf: int = TREND_TF):
        self.tf = tf
        self.last_start: int | None = None
        self.count = 0
        self.seed: list[float] = []
        self.ema: float | None = None
        self.history: deque[float] = deque(maxlen=EMA_HISTORY)
        self.last_close: float | None = None

    def reset(self) -> None:
        self.last_start = None
        self.count = 0
        self.seed.clear()
        self.ema = None
        self.history.clear()
        self.last_close = None

    def feed(self, abs_start: int, complete: bool, close: float) -> None:
        if not complete or not math.isfinite(close):
            self.reset()
            return
        if self.last_start is not None and abs_start != self.last_start + self.tf:
            self.reset()
        close = float(close)
        self.count += 1
        if self.count < EMA_PERIOD:
            self.seed.append(close)
        elif self.count == EMA_PERIOD:
            self.seed.append(close)
            self.ema = sum(self.seed) / EMA_PERIOD
            self.seed.clear()
            self.history.append(self.ema)
        else:
            assert self.ema is not None
            self.ema = EMA_ALPHA * close + (1.0 - EMA_ALPHA) * self.ema
            self.history.append(self.ema)
        self.last_close = close
        self.last_start = abs_start

    @property
    def ema20(self) -> float | None:
        return self.ema

    def trend(self) -> int:
        if (self.ema is None or self.last_close is None
                or len(self.history) < EMA_HISTORY):
            return 0
        current = self.history[-1]
        earlier = self.history[0]
        if not all(math.isfinite(value) for value in (self.last_close, current, earlier)):
            return 0
        if self.last_close > current and current > earlier:
            return 1
        if self.last_close < current and current < earlier:
            return -1
        return 0


class PullbackState:
    """Causal 15m pullback geometry and trailing simple ATR14."""

    __slots__ = ('tf', 'last_start', 'prev_close', 'bars', 'trs')

    def __init__(self, tf: int = PULLBACK_TF):
        self.tf = tf
        self.last_start: int | None = None
        self.prev_close: float | None = None
        self.bars: deque[tuple[float, float, float]] = deque(maxlen=PULLBACK_BARS)
        self.trs: deque[float] = deque(maxlen=ATR_PERIOD)

    def reset(self) -> None:
        self.last_start = None
        self.prev_close = None
        self.bars.clear()
        self.trs.clear()

    def feed(self, abs_start: int, complete: bool, high: float, low: float,
             close: float) -> None:
        if not complete or not all(math.isfinite(value) for value in (high, low, close)):
            self.reset()
            return
        if self.last_start is not None and abs_start != self.last_start + self.tf:
            self.reset()
        high, low, close = float(high), float(low), float(close)
        if self.prev_close is None:
            true_range = high - low
        else:
            true_range = max(high - low, abs(high - self.prev_close),
                             abs(low - self.prev_close))
        self.trs.append(true_range)
        self.bars.append((high, low, close))
        self.prev_close = close
        self.last_start = abs_start

    @property
    def atr14(self) -> float | None:
        if len(self.trs) < ATR_PERIOD:
            return None
        return sum(self.trs) / ATR_PERIOD

    def pullback(self, side: int, ema20: float | None) -> bool:
        atr = self.atr14
        if (atr is None or not math.isfinite(atr) or atr <= 0
                or len(self.bars) < PULLBACK_BARS
                or ema20 is None or not math.isfinite(ema20)):
            return False
        items = list(self.bars)
        last_close = items[-1][2]
        if side == 1:
            if not last_close > ema20:
                return False
            max_high = max(item[0] for item in items)
            peak = max(i for i, item in enumerate(items) if item[0] == max_high)
            min_low = min(items[j][1] for j in range(peak, len(items)))
            return (max_high - min_low) >= atr
        if side == -1:
            if not last_close < ema20:
                return False
            min_low = min(item[1] for item in items)
            trough = max(i for i, item in enumerate(items) if item[1] == min_low)
            max_high = max(items[j][0] for j in range(trough, len(items)))
            return (max_high - min_low) >= atr
        return False


class TriggerState:
    """Strict 5m close break beyond the previous three contiguous completed bars."""

    __slots__ = ('tf', 'last_start', 'recent')

    def __init__(self, tf: int = TRIGGER_TF):
        self.tf = tf
        self.last_start: int | None = None
        self.recent: deque[tuple[float, float]] = deque(maxlen=TRIGGER_LOOKBACK)

    def reset(self) -> None:
        self.last_start = None
        self.recent.clear()

    def feed(self, abs_start: int, complete: bool, high: float, low: float,
             close: float) -> int:
        if not complete or not all(math.isfinite(value) for value in (high, low, close)):
            self.reset()
            return 0
        if self.last_start is not None and abs_start != self.last_start + self.tf:
            self.reset()
        side = 0
        if len(self.recent) == TRIGGER_LOOKBACK:
            previous_high = max(item[0] for item in self.recent)
            previous_low = min(item[1] for item in self.recent)
            if close > previous_high:
                side = 1
            elif close < previous_low:
                side = -1
        self.recent.append((float(high), float(low)))
        self.last_start = abs_start
        return side


@dataclass(frozen=True, slots=True)
class _Pending:
    side: int
    horizon: int
    entry_abs: int
    pullback: bool
    flow: str


class _GroupStats:
    __slots__ = ('admitted', 'entry_unavailable', 'path_unavailable',
                 'split_censored', 'flow_pass', 'flow_reject', 'flow_unknown', 'days')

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


def _days(first: date, last: date):
    for offset in range((last - first).days + 1):
        yield first + timedelta(days=offset)


def _aggregate_frame(bars: np.ndarray, start: int, tf: int,
                     day_base: int) -> tuple[int, bool, float, float, float, np.ndarray]:
    chunk = bars[start:start + tf]
    complete = (chunk.shape[0] == tf and bool(np.isfinite(chunk).all())
                and float(chunk[:, 2].min()) > 0)
    abs_start = day_base + start
    if not complete:
        return abs_start, False, math.nan, math.nan, math.nan, chunk
    return (abs_start, True, float(chunk[:, 1].max()),
            float(chunk[:, 2].min()), float(chunk[-1, 3]), chunk)


def _day_frames(market: MarketDay, day_ord: int):
    bars = market.bars
    day_base = day_ord * MINUTES
    for p in range(0, MINUTES, TRIGGER_TF):
        t_rel = p + TRIGGER_TF
        due15 = (_aggregate_frame(bars, t_rel - PULLBACK_TF, PULLBACK_TF, day_base)
                 if t_rel % PULLBACK_TF == 0 else None)
        due60 = (_aggregate_frame(bars, t_rel - TREND_TF, TREND_TF, day_base)
                 if t_rel % TREND_TF == 0 else None)
        due5 = _aggregate_frame(bars, p, TRIGGER_TF, day_base)
        yield day_base, p, t_rel, due15, due60, due5


def _empty_coverage() -> dict:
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


def _feed_warmup_day(market: MarketDay, day_ord: int, trend: TrendState,
                     pullback: PullbackState, trigger: TriggerState) -> None:
    for _day_base, _p, _t_rel, due15, due60, due5 in _day_frames(market, day_ord):
        if due15 is not None:
            pullback.feed(due15[0], due15[1], due15[2], due15[3], due15[4])
        if due60 is not None:
            trend.feed(due60[0], due60[1], due60[4])
        trigger.feed(due5[0], due5[1], due5[2], due5[3], due5[4])


def _evaluate_window(source: CompressionMarketSource, window: Window,
                     cost_bps: float, bootstrap_resamples: int, seed: int,
                     safety_check: Callable[[], None]
                     ) -> tuple[list[dict], dict]:
    trend = TrendState(TREND_TF)
    pullback = PullbackState(PULLBACK_TF)
    trigger = TriggerState(TRIGGER_TF)
    warm = window.first - timedelta(days=1)
    _feed_warmup_day(source.day(warm), warm.toordinal(), trend, pullback, trigger)
    safety_check()

    admission: dict[tuple[int, int], int] = {}
    stats: dict[tuple[int, int, str], _GroupStats] = {}
    raw_counts: Counter = Counter()
    overlap_counts: Counter = Counter()
    pending: list[_Pending] = []
    coverage = _empty_coverage()
    prev_market: MarketDay | None = None
    prev_day_ord: int | None = None
    window_end_abs = (window.last.toordinal() + 1) * MINUTES

    def record(event: _Pending, status: str, gross: float | None) -> None:
        groups = ['A']
        if event.pullback:
            groups.append('B')
            if event.flow == 'pass':
                groups.append('C')
            elif event.flow == 'reject':
                groups.append('B_flow_reject')
            else:
                groups.append('B_flow_unknown')
        else:
            groups.append('A_not_B')
        for group in groups:
            key = (event.side, event.horizon, group)
            accumulator = stats.get(key)
            if accumulator is None:
                accumulator = _GroupStats()
                stats[key] = accumulator
            accumulator.add(status, gross, event.entry_abs, event.flow)

    for day in _days(window.first, window.last):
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
        frame_index = 0
        for day_base, p, t_rel, due15, due60, due5 in _day_frames(market, day_ord):
            frame_index += 1
            if frame_index % 64 == 0:
                safety_check()
            if due15 is not None:
                pullback.feed(due15[0], due15[1], due15[2], due15[3], due15[4])
            if due60 is not None:
                trend.feed(due60[0], due60[1], due60[4])
            side = trigger.feed(due5[0], due5[1], due5[2], due5[3], due5[4])
            if side == 0:
                continue
            if trend.trend() != side:
                continue
            raw_counts[side] += 1
            pullback_active = pullback.pullback(side, trend.ema20)
            if market.taker_buy is None:
                flow, _imbalance = 'unknown', math.nan
            else:
                flow, _imbalance = flow_status(
                    side, due5[5][:, 4], market.taker_buy[p:p + TRIGGER_TF])
            entry_abs = day_base + t_rel
            for horizon in HORIZONS:
                if not admit_event(admission, (side, horizon), entry_abs, horizon):
                    overlap_counts[(side, horizon)] += 1
                    continue
                pending.append(_Pending(side, horizon, entry_abs,
                                        pullback_active, flow))
        prev_market = market
        prev_day_ord = day_ord

    if pending:
        assert prev_market is not None and prev_day_ord is not None
        for event in pending:
            status, gross = resolve_outcome(
                event.side, event.entry_abs, event.horizon,
                prev_market.bars, None, prev_day_ord, window_end_abs)
            record(event, status, gross)
    rows = _build_rows(stats, raw_counts, overlap_counts, window.name, cost_bps,
                       bootstrap_resamples, seed)
    return rows, coverage


def _build_rows(stats: dict, raw_counts: Counter, overlap_counts: Counter,
                window_name: str, cost_bps: float, bootstrap_resamples: int,
                seed: int) -> list[dict]:
    rows: list[dict] = []
    count_floor, days_floor = window_floors(window_name)
    empty = _GroupStats()
    for side in SIDES:
        side_name = 'LONG' if side == 1 else 'SHORT'
        for horizon in HORIZONS:
            a = stats.get((side, horizon, 'A'), empty)
            b = stats.get((side, horizon, 'B'), empty)
            c = stats.get((side, horizon, 'C'), empty)
            a_mean = a.gross_mean()
            b_retention = b.admitted / a.admitted if a.admitted else None
            c_retention = c.admitted / b.admitted if b.admitted else None
            for group in GROUPS:
                accumulator = stats.get((side, horizon, group), empty)
                scored = accumulator.scored
                active_days = accumulator.active_days
                gross_mean = accumulator.gross_mean()
                if scored:
                    ci = block_bootstrap_mean_ci(
                        accumulator.days, resamples=bootstrap_resamples, seed=seed)
                    ci_low, ci_high = ci.low, ci.high
                else:
                    ci_low = ci_high = None
                delta = (gross_mean - a_mean
                         if gross_mean is not None and a_mean is not None else None)
                margin = gross_mean - cost_bps if gross_mean is not None else None
                count_met = scored >= count_floor
                days_met = active_days >= days_floor
                rows.append({
                    'window': window_name,
                    'side': side_name,
                    'horizon_minutes': horizon,
                    'group': group,
                    'is_common_cohort': group == 'A',
                    'raw_a_events': int(raw_counts.get(side, 0)),
                    'common_overlap_rejected': int(overlap_counts.get((side, horizon), 0)),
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
                    'a_gross_mean_bps': a_mean,
                    'delta_vs_a_bps': delta,
                    'a_admitted': a.admitted,
                    'b_admitted': b.admitted,
                    'c_admitted': c.admitted,
                    'b_retention_of_a': b_retention,
                    'c_retention_of_b': c_retention,
                    'diagnostic_cost_bps': cost_bps,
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
    """Evaluate each labelled UTC window independently with frozen nested rules."""
    windows = validate_windows(config.windows)
    if not math.isfinite(config.cost_bps) or config.cost_bps < 0:
        raise ValueError('diagnostic cost must be finite and non-negative')
    if not isinstance(config.bootstrap_resamples, int) or not (2 <= config.bootstrap_resamples <= 4000):
        raise ValueError('require 2-4000 bootstrap resamples')
    if not isinstance(config.seed, int) or config.seed < 0:
        raise ValueError('require seed >= 0')
    rows: list[dict] = []
    coverage: dict[str, dict] = {}
    window_map: dict[str, tuple[date, date]] = {}
    for window in windows:
        safety_check()
        window_rows, window_coverage = _evaluate_window(
            source, window, config.cost_bps, config.bootstrap_resamples,
            config.seed, safety_check)
        rows.extend(window_rows)
        coverage[window.name] = window_coverage
        window_map[window.name] = (window.first, window.last)
    return StudyResult(rows, coverage, window_map, config)
