"""Opt-in plateau grid: 1D Donchian daily and 5m intraday variants."""
from __future__ import annotations

from collections import Counter, deque
from datetime import date, timedelta
import math
from typing import Callable

from backend_nautilus.analysis.compression_study.engine import (
    _iter_tf_bars, admit_event, resolve_outcome,
)
from backend_nautilus.analysis.compression_study.source import CompressionMarketSource
from backend_nautilus.analysis.edge_scan.stats import block_bootstrap_mean_ci
from backend_nautilus.analysis.setup_lab.source import MINUTES, MarketDay
from backend_nautilus.analysis.trend_pullback.engine import (
    Window, _accumulate_coverage, _days, _empty_coverage, validate_windows,
)
from .engine import (
    DATA_START, DIAGNOSTIC_COST_BPS, GROUPS, SIDES, StudyResult,
    _Event, _Stats, _abs_to_iso, flow_alignment, funding_bps_for_trade,
    window_floors,
)

PLATEAU_LOOKBACKS = (10, 15, 20, 30, 55)
PLATEAU_HOLDS = (240, 480, 720, 960, 1440)
PLATEAU_WARMUP_DAYS = 55
PLATEAU_TFS = (5, 1440)
PLATEAU_TF_NAMES = {5: '5m', 1440: '1D'}
PLATEAU_RULES = tuple(
    (f'donchian_1d_lb{n}', 1440) for n in PLATEAU_LOOKBACKS
) + tuple(
    (f'donchian_intraday_lb{n}', 5) for n in PLATEAU_LOOKBACKS
)
PLATEAU_WINDOWS = (
    ('y2020', date(2020, 1, 2), date(2020, 12, 31)),
    ('y2021', date(2021, 1, 1), date(2021, 12, 31)),
    ('y2022', date(2022, 1, 1), date(2022, 12, 31)),
    ('y2023', date(2023, 1, 1), date(2023, 12, 31)),
    ('y2024', date(2024, 1, 1), date(2024, 12, 31)),
    ('y2025', date(2025, 1, 1), date(2025, 12, 31)),
    ('y2026', date(2026, 1, 1), date(2026, 12, 12)),
)
PLATEAU_MIN_QUALIFYING_CELLS = 15
PLATEAU_MIN_POSITIVE_YEARS = 5
PLATEAU_TOTAL_YEARS = 7
PLATEAU_GRID_CELLS = len(PLATEAU_LOOKBACKS) * len(PLATEAU_HOLDS)

POOLED_FIELDS = (
    'window', 'rule', 'tf_minutes', 'side', 'horizon_minutes', 'group',
    'is_common_cohort', 'raw_events', 'common_overlap_rejected', 'admitted',
    'scored', 'entry_unavailable', 'path_unavailable', 'split_censored',
    'active_days', 'flow_aligned', 'flow_reject', 'flow_unknown',
    'gross_mean_bps', 'baseline_admitted', 'baseline_scored',
    'baseline_gross_mean_bps', 'timing_value_bps', 'diagnostic_cost_bps',
    'margin_after_cost_bps', 'pooled_gross_minus_pooled_baseline_bps',
    'funding_known', 'funding_unknown',
    'funding_mean_bps', 'gross_known_funding_mean_bps',
    'margin_after_cost_and_funding_bps', 'years_total',
    'years_positive_gross', 'years_positive_timing',
)

PLATEAU_CELL_FIELDS = (
    'grid', 'rule', 'tf_minutes', 'side', 'horizon_minutes', 'group',
    'pooled_trades', 'pooled_gross_mean_bps', 'pooled_timing_value_bps',
    'years_positive_gross', 'years_positive_timing', 'years_total',
    'margin_after_cost_bps', 'grid_cells_total', 'grid_positive_pooled_cells',
    'grid_positive_year_cells', 'grid_qualifying_cells',
    'grid_criterion_met',
)

PLATEAU_CRITERION_FIELDS = (
    'grid', 'side', 'group', 'cells_total', 'positive_pooled_cells',
    'positive_year_cells', 'qualifying_cells', 'required_qualifying_cells',
    'required_positive_years', 'years_total', 'criterion_met',
)


def plateau_windows() -> tuple[Window, ...]:
    """The seven preregistered calendar-year windows in one run."""
    return validate_windows(tuple(
        Window(name, first, last) for name, first, last in PLATEAU_WINDOWS))


def is_preregistered_plateau_windows(windows) -> bool:
    """True only for the exact frozen S13 seven-window set and order."""
    return tuple((window.name, window.first, window.last)
                 for window in windows) == PLATEAU_WINDOWS


class PlateauDailyState:
    """Completed 1D high/low history; priors exclude the current day."""

    __slots__ = ('bars', 'last_start')

    def __init__(self, maxlen: int = PLATEAU_LOOKBACKS[-1]):
        self.bars: deque[tuple[float, float]] = deque(maxlen=maxlen)
        self.last_start: int | None = None

    def reset(self) -> None:
        self.bars.clear()
        self.last_start = None

    def feed(self, abs_start: int, complete: bool, open_: float, high: float,
             low: float, close: float) -> tuple[dict[str, int], bool]:
        values = (open_, high, low, close)
        if not complete or not all(
                isinstance(value, (int, float)) and math.isfinite(float(value))
                for value in values):
            self.reset()
            return {}, False
        if self.last_start is not None and abs_start != self.last_start + 1440:
            self.reset()
        prior = list(self.bars)
        eligible = len(prior) >= PLATEAU_LOOKBACKS[-1]
        open_, high, low, close = (float(value) for value in values)
        signals: dict[str, int] = {}
        for n in PLATEAU_LOOKBACKS:
            if len(prior) < n:
                continue
            window = prior[-n:]
            high_max = max(bar[0] for bar in window)
            low_min = min(bar[1] for bar in window)
            if close > high_max:
                signals[f'donchian_1d_lb{n}'] = 1
            elif close < low_min:
                signals[f'donchian_1d_lb{n}'] = -1
        self.bars.append((high, low))
        self.last_start = abs_start
        return signals, eligible


def _admit_plateau(admission: dict, admitted_day: dict, key: tuple,
                   decision_day: int, entry_abs: int, horizon: int,
                   *, per_day: bool) -> bool:
    if per_day and admitted_day.get(key) == decision_day:
        return False
    next_allowed = admission.get(key)
    if next_allowed is not None and entry_abs < next_allowed:
        return False
    admission[key] = entry_abs + horizon
    if per_day:
        admitted_day[key] = decision_day
    return True


def _daily_thresholds(bars) -> dict[int, tuple[float, float]]:
    prior = list(bars)
    return {
        n: (max(bar[0] for bar in prior[-n:]), min(bar[1] for bar in prior[-n:]))
        for n in PLATEAU_LOOKBACKS
    }


def _feed_warmup_day(market: MarketDay, day: date,
                     daily: PlateauDailyState) -> None:
    day_ord = day.toordinal()
    for abs_start, complete, high, low, close, _volume, _taker in _iter_tf_bars(
            market, day_ord, 1440, with_flow=False):
        open_ = (float(market.bars[abs_start - day_ord * MINUTES, 0])
                 if complete else math.nan)
        daily.feed(abs_start, complete, open_, high, low, close)


def _evaluate_plateau_window(
        source: CompressionMarketSource, window: Window, cost_bps: float,
        bootstrap_resamples: int, seed: int,
        funding_rates: dict[int, float] | None,
        safety_check: Callable[[], None]
) -> tuple[list[dict], dict, dict[int, str | None]]:
    daily = PlateauDailyState()
    warm_start = max(DATA_START,
                     window.first - timedelta(days=PLATEAU_WARMUP_DAYS))
    warm_day = warm_start
    while warm_day < window.first:
        safety_check()
        _feed_warmup_day(source.day(warm_day), warm_day, daily)
        warm_day += timedelta(days=1)

    rule_admission: dict[tuple, int] = {}
    baseline_admission: dict[tuple, int] = {}
    rule_admitted_day: dict[tuple, int] = {}
    baseline_admitted_day: dict[tuple, int] = {}
    rule_stats: dict[tuple, _Stats] = {}
    baseline_stats: dict[tuple, _Stats] = {}
    raw_counts: Counter = Counter()
    overlap_counts: Counter = Counter()
    pending: list[_Event] = []
    coverage = _empty_coverage()
    first_eligible: dict[int, str | None] = {5: None, 1440: None}
    prev_market: MarketDay | None = None
    prev_day_ord: int | None = None
    window_end_abs = (window.last.toordinal() + 1) * MINUTES

    def record(event: _Event, status: str, gross: float | None) -> None:
        funding = None
        if (event.rule is not None and status == 'scored'
                and funding_rates is not None):
            funding = funding_bps_for_trade(
                event.side, event.entry_abs, event.horizon, funding_rates)
        if event.rule is None:
            key = (event.tf, event.side, event.horizon)
            accumulator = baseline_stats.get(key)
            if accumulator is None:
                accumulator = _Stats()
                baseline_stats[key] = accumulator
            accumulator.add(status, gross, event.entry_abs, None, None)
            return
        for group in ('base', f'flow_{event.flow}'):
            key = (event.rule, event.tf, event.side, event.horizon, group)
            accumulator = rule_stats.get(key)
            if accumulator is None:
                accumulator = _Stats()
                rule_stats[key] = accumulator
            accumulator.add(status, gross, event.entry_abs, event.flow, funding)

    def enqueue(event: _Event) -> None:
        if (event.entry_abs >= window_end_abs
                or event.entry_abs + event.horizon >= window_end_abs):
            record(event, 'split_censored', None)
        else:
            pending.append(event)

    for day in _days(window.first, window.last):
        safety_check()
        market = source.day(day)
        day_ord = day.toordinal()
        _accumulate_coverage(coverage, market, day)
        if pending and prev_market is not None:
            cover_limit = (day_ord + 1) * MINUTES
            prev_start = (day_ord - 1) * MINUTES
            remaining: list[_Event] = []
            for event in pending:
                entry_abs = event.entry_abs
                exit_abs = entry_abs + event.horizon
                if entry_abs >= window_end_abs or exit_abs >= window_end_abs:
                    record(event, 'split_censored', None)
                elif entry_abs >= prev_start and exit_abs < cover_limit:
                    status, gross = resolve_outcome(
                        event.side, entry_abs, event.horizon,
                        prev_market.bars, market.bars, day_ord - 1,
                        window_end_abs)
                    record(event, status, gross)
                else:
                    remaining.append(event)
            pending = remaining

        # Intraday decisions on day D use the completed 1D bars before day D.
        prior_daily = list(daily.bars)
        if len(prior_daily) >= PLATEAU_LOOKBACKS[-1]:
            thresholds = _daily_thresholds(prior_daily)
            for (abs_start, complete, high, low, close, volume,
                 taker) in _iter_tf_bars(market, day_ord, 5, with_flow=True):
                if not complete:
                    continue
                if first_eligible[5] is None:
                    first_eligible[5] = _abs_to_iso(abs_start + 5)
                entry_abs = abs_start + 5
                for side in SIDES:
                    for horizon in PLATEAU_HOLDS:
                        key = (5, side, horizon)
                        if _admit_plateau(
                                baseline_admission, baseline_admitted_day, key,
                                day_ord, entry_abs, horizon, per_day=True):
                            enqueue(_Event(None, 5, side, horizon, entry_abs, None))
                for n in PLATEAU_LOOKBACKS:
                    high_max, low_min = thresholds[n]
                    if close > high_max:
                        side = 1
                    elif close < low_min:
                        side = -1
                    else:
                        continue
                    rule_id = f'donchian_intraday_lb{n}'
                    raw_counts[(rule_id, 5, side)] += 1
                    flow: str | None = None
                    for horizon in PLATEAU_HOLDS:
                        key = (rule_id, 5, side, horizon)
                        if not _admit_plateau(
                                rule_admission, rule_admitted_day, key,
                                day_ord, entry_abs, horizon, per_day=True):
                            overlap_counts[(rule_id, 5, side, horizon)] += 1
                            continue
                        if flow is None:
                            flow, _imbalance = flow_alignment(side, volume, taker)
                        enqueue(_Event(rule_id, 5, side, horizon, entry_abs, flow))

        # Feed day D's completed 1D bar after intraday decisions of day D.
        for abs_start, complete, high, low, close, volume, taker in _iter_tf_bars(
                market, day_ord, 1440, with_flow=True):
            if not complete:
                daily.feed(abs_start, False, math.nan, math.nan, math.nan, math.nan)
                continue
            open_ = float(market.bars[abs_start - day_ord * MINUTES, 0])
            signals, eligible = daily.feed(
                abs_start, True, open_, high, low, close)
            if not eligible:
                continue
            if first_eligible[1440] is None:
                first_eligible[1440] = _abs_to_iso(abs_start + 1440)
            entry_abs = abs_start + 1440
            for side in SIDES:
                for horizon in PLATEAU_HOLDS:
                    if admit_event(baseline_admission, (1440, side, horizon),
                                   entry_abs, horizon):
                        enqueue(_Event(None, 1440, side, horizon, entry_abs, None))
            for rule_id, side in signals.items():
                raw_counts[(rule_id, 1440, side)] += 1
                flow = None
                for horizon in PLATEAU_HOLDS:
                    if not admit_event(rule_admission,
                                       (rule_id, 1440, side, horizon),
                                       entry_abs, horizon):
                        overlap_counts[(rule_id, 1440, side, horizon)] += 1
                        continue
                    if flow is None:
                        flow, _imbalance = flow_alignment(side, volume, taker)
                    enqueue(_Event(rule_id, 1440, side, horizon, entry_abs, flow))
        prev_market = market
        prev_day_ord = day_ord

    if pending:
        assert prev_market is not None and prev_day_ord is not None
        for event in pending:
            entry_abs = event.entry_abs
            exit_abs = entry_abs + event.horizon
            if entry_abs >= window_end_abs or exit_abs >= window_end_abs:
                record(event, 'split_censored', None)
            else:
                status, gross = resolve_outcome(
                    event.side, entry_abs, event.horizon,
                    prev_market.bars, None, prev_day_ord, window_end_abs)
                record(event, status, gross)
    rows = _build_plateau_rows(
        rule_stats, baseline_stats, raw_counts, overlap_counts, window.name,
        cost_bps, bootstrap_resamples, seed, funding_rates is not None)
    return rows, coverage, first_eligible


def _build_plateau_rows(rule_stats: dict, baseline_stats: dict,
                        raw_counts: Counter, overlap_counts: Counter,
                        window_name: str, cost_bps: float,
                        bootstrap_resamples: int, seed: int,
                        funding_enabled: bool) -> list[dict]:
    rows: list[dict] = []
    empty = _Stats()
    count_floor = window_floors(window_name)
    for rule_id, tf in PLATEAU_RULES:
        for side in SIDES:
            side_name = 'LONG' if side == 1 else 'SHORT'
            for horizon in PLATEAU_HOLDS:
                baseline = baseline_stats.get((tf, side, horizon), empty)
                baseline_mean = baseline.gross_mean()
                for group in GROUPS:
                    accumulator = rule_stats.get(
                        (rule_id, tf, side, horizon, group), empty)
                    scored = accumulator.scored
                    active_days = accumulator.active_days
                    gross_mean = accumulator.gross_mean()
                    if scored:
                        ci = block_bootstrap_mean_ci(
                            accumulator.days, resamples=bootstrap_resamples,
                            seed=seed)
                        ci_low, ci_high = ci.low, ci.high
                    else:
                        ci_low = ci_high = None
                    timing = (gross_mean - baseline_mean
                              if gross_mean is not None and baseline_mean is not None
                              else None)
                    margin = (gross_mean - cost_bps
                              if gross_mean is not None else None)
                    if funding_enabled and accumulator.funding_known:
                        funding_mean = accumulator.funding_sum / accumulator.funding_known
                        gross_known = (accumulator.funding_gross_sum
                                       / accumulator.funding_known)
                        margin_cf = gross_known - cost_bps + funding_mean
                    else:
                        funding_mean = None
                        gross_known = None
                        margin_cf = None
                    rows.append({
                        'window': window_name,
                        'rule': rule_id,
                        'tf_minutes': tf,
                        'side': side_name,
                        'horizon_minutes': horizon,
                        'group': group,
                        'is_common_cohort': group == 'base',
                        'raw_events': int(raw_counts.get((rule_id, tf, side), 0)),
                        'common_overlap_rejected': int(overlap_counts.get(
                            (rule_id, tf, side, horizon), 0)),
                        'admitted': accumulator.admitted,
                        'scored': scored,
                        'entry_unavailable': accumulator.entry_unavailable,
                        'path_unavailable': accumulator.path_unavailable,
                        'split_censored': accumulator.split_censored,
                        'active_days': active_days,
                        'flow_aligned': accumulator.flow_aligned,
                        'flow_reject': accumulator.flow_reject,
                        'flow_unknown': accumulator.flow_unknown,
                        'gross_mean_bps': gross_mean,
                        'gross_day_ci_low_bps': ci_low,
                        'gross_day_ci_high_bps': ci_high,
                        'baseline_admitted': baseline.admitted,
                        'baseline_scored': baseline.scored,
                        'baseline_gross_mean_bps': baseline_mean,
                        'timing_value_bps': timing,
                        'diagnostic_cost_bps': cost_bps,
                        'margin_after_cost_bps': margin,
                        'funding_known': accumulator.funding_known,
                        'funding_unknown': accumulator.funding_unknown,
                        'funding_mean_bps': funding_mean,
                        'gross_known_funding_mean_bps': gross_known,
                        'margin_after_cost_and_funding_bps': margin_cf,
                        'count_floor': count_floor,
                        'count_floor_met': scored >= count_floor,
                        'floors_met': scored >= count_floor,
                    })
    return rows


def _int_sum(rows: list[dict], field: str) -> int:
    return sum(int(row.get(field, 0) or 0) for row in rows)


def _weighted_mean(rows: list[dict], count_field: str,
                   value_field: str) -> tuple[float | None, int]:
    numerator = 0.0
    count = 0
    for row in rows:
        n = int(row.get(count_field, 0) or 0)
        if n <= 0:
            continue
        value = row.get(value_field)
        if value is None or value == '':
            continue
        try:
            value = float(value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        numerator += n * value
        count += n
    return (numerator / count if count else None), count


def pool_plateau_rows(yearly_rows: list[dict], *,
                      cost_bps: float | None = None) -> list[dict]:
    """Trade-count weighted pooled rows from yearly rows; no pooled re-run."""
    grouped: dict[tuple, list[dict]] = {}
    order: list[tuple] = []
    for row in yearly_rows:
        key = (row.get('rule'), row.get('tf_minutes'), row.get('side'),
               row.get('horizon_minutes'), row.get('group'))
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(row)
    pooled: list[dict] = []
    for key in order:
        rows = grouped[key]
        rule, tf_minutes, side, horizon_minutes, group = key
        if cost_bps is None:
            row_cost = rows[0].get('diagnostic_cost_bps')
            cost = (float(row_cost) if row_cost is not None
                    else float(DIAGNOSTIC_COST_BPS))
        else:
            cost = float(cost_bps)
        scored = _int_sum(rows, 'scored')
        gross_mean, _ = _weighted_mean(rows, 'scored', 'gross_mean_bps')
        baseline_scored = _int_sum(rows, 'baseline_scored')
        baseline_mean, _ = _weighted_mean(
            rows, 'baseline_scored', 'baseline_gross_mean_bps')
        timing = (gross_mean - baseline_mean
                  if gross_mean is not None and baseline_mean is not None
                  else None)
        timing_numerator = 0.0
        timing_weight = 0
        for row in rows:
            n = int(row.get('scored', 0) or 0)
            if n <= 0:
                continue
            value = row.get('timing_value_bps')
            if value is None or value == '':
                continue
            try:
                value = float(value)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(value):
                continue
            timing_numerator += n * value
            timing_weight += n
        pooled_timing = (timing_numerator / timing_weight
                         if timing_weight else None)
        margin = gross_mean - cost if gross_mean is not None else None
        funding_known = _int_sum(rows, 'funding_known')
        funding_unknown = _int_sum(rows, 'funding_unknown')
        funding_mean, _ = _weighted_mean(
            rows, 'funding_known', 'funding_mean_bps')
        gross_funding_mean, _ = _weighted_mean(
            rows, 'funding_known', 'gross_known_funding_mean_bps')
        if funding_mean is not None and gross_funding_mean is not None:
            margin_cf = gross_funding_mean - cost + funding_mean
        else:
            margin_cf = None
        years_positive_gross = sum(
            1 for row in rows
            if int(row.get('scored', 0) or 0) > 0
            and _positive(row.get('gross_mean_bps')))
        years_positive_timing = sum(
            1 for row in rows
            if int(row.get('scored', 0) or 0) > 0
            and _positive(row.get('timing_value_bps')))
        pooled.append({
            'window': 'pooled',
            'rule': rule,
            'tf_minutes': tf_minutes,
            'side': side,
            'horizon_minutes': horizon_minutes,
            'group': group,
            'is_common_cohort': group == 'base',
            'raw_events': _int_sum(rows, 'raw_events'),
            'common_overlap_rejected': _int_sum(rows, 'common_overlap_rejected'),
            'admitted': _int_sum(rows, 'admitted'),
            'scored': scored,
            'entry_unavailable': _int_sum(rows, 'entry_unavailable'),
            'path_unavailable': _int_sum(rows, 'path_unavailable'),
            'split_censored': _int_sum(rows, 'split_censored'),
            'active_days': _int_sum(rows, 'active_days'),
            'flow_aligned': _int_sum(rows, 'flow_aligned'),
            'flow_reject': _int_sum(rows, 'flow_reject'),
            'flow_unknown': _int_sum(rows, 'flow_unknown'),
            'gross_mean_bps': gross_mean,
            'baseline_admitted': _int_sum(rows, 'baseline_admitted'),
            'baseline_scored': baseline_scored,
            'baseline_gross_mean_bps': baseline_mean,
            'timing_value_bps': pooled_timing,
            'diagnostic_cost_bps': cost,
            'margin_after_cost_bps': margin,
            'pooled_gross_minus_pooled_baseline_bps': timing,
            'funding_known': funding_known,
            'funding_unknown': funding_unknown,
            'funding_mean_bps': funding_mean,
            'gross_known_funding_mean_bps': gross_funding_mean,
            'margin_after_cost_and_funding_bps': margin_cf,
            'years_total': len(rows),
            'years_positive_gross': years_positive_gross,
            'years_positive_timing': years_positive_timing,
        })
    return pooled


def _grid_for_rule(rule: str | None) -> str:
    return 'daily' if rule and rule.startswith('donchian_1d_') else 'intraday'


def _positive(value) -> bool:
    if value is None:
        return False
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number) and number > 0


def _int_value(value) -> int:
    if value is None:
        return 0
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def evaluate_plateau_criteria(cell_rows: list[dict], *,
                              years_total: int | None = None,
                              evaluate: bool = True) -> list[dict]:
    """Preregistered >=15/25 qualifying cells AND >=5 positive years per cell."""
    buckets: dict[tuple[str, str], list[dict]] = {
        (grid, side): []
        for grid in ('daily', 'intraday') for side in ('LONG', 'SHORT')
    }
    observed_years = []
    for row in cell_rows:
        if row.get('group', 'base') != 'base':
            continue
        grid = row.get('grid') or _grid_for_rule(row.get('rule'))
        side = row.get('side')
        if (grid, side) not in buckets:
            continue
        buckets[(grid, side)].append(row)
        if row.get('years_total') is not None:
            observed_years.append(_int_value(row.get('years_total')))
    total_years = (int(years_total) if years_total is not None
                   else (max(observed_years) if observed_years
                         else PLATEAU_TOTAL_YEARS))
    results: list[dict] = []
    for grid in ('daily', 'intraday'):
        for side in ('LONG', 'SHORT'):
            rows = buckets[(grid, side)]
            positive_pooled = 0
            positive_year = 0
            qualifying = 0
            for row in rows:
                pooled_pos = _positive(row.get('pooled_timing_value_bps'))
                years_ok = (_int_value(row.get('years_positive_timing'))
                            >= PLATEAU_MIN_POSITIVE_YEARS)
                if pooled_pos:
                    positive_pooled += 1
                if years_ok:
                    positive_year += 1
                if pooled_pos and years_ok:
                    qualifying += 1
            cells_total = len(rows)
            criterion_met = (
                (cells_total == PLATEAU_GRID_CELLS
                 and qualifying >= PLATEAU_MIN_QUALIFYING_CELLS)
                if evaluate else None
            )
            results.append({
                'grid': grid,
                'side': side,
                'group': 'base',
                'cells_total': cells_total,
                'positive_pooled_cells': positive_pooled,
                'positive_year_cells': positive_year,
                'qualifying_cells': qualifying,
                'required_qualifying_cells': PLATEAU_MIN_QUALIFYING_CELLS,
                'required_positive_years': PLATEAU_MIN_POSITIVE_YEARS,
                'years_total': total_years,
                'criterion_met': criterion_met,
            })
    return results


def build_plateau_cells(pooled_rows: list[dict], *,
                        evaluate: bool = True
                        ) -> tuple[list[dict], list[dict]]:
    """Base-group per-cell metrics and the four grid/side criterion rows."""
    cells: list[dict] = []
    for row in pooled_rows:
        if row.get('group') != 'base':
            continue
        cells.append({
            'grid': _grid_for_rule(row.get('rule')),
            'rule': row.get('rule'),
            'tf_minutes': row.get('tf_minutes'),
            'side': row.get('side'),
            'horizon_minutes': row.get('horizon_minutes'),
            'group': 'base',
            'pooled_trades': row.get('scored'),
            'pooled_gross_mean_bps': row.get('gross_mean_bps'),
            'pooled_timing_value_bps': row.get('timing_value_bps'),
            'years_positive_gross': row.get('years_positive_gross'),
            'years_positive_timing': row.get('years_positive_timing'),
            'years_total': row.get('years_total'),
            'margin_after_cost_bps': row.get('margin_after_cost_bps'),
        })
    criteria = evaluate_plateau_criteria(cells, evaluate=evaluate)
    by_key = {(item['grid'], item['side']): item for item in criteria}
    for cell in cells:
        criterion = by_key[(cell['grid'], cell['side'])]
        cell['grid_cells_total'] = criterion['cells_total']
        cell['grid_positive_pooled_cells'] = criterion['positive_pooled_cells']
        cell['grid_positive_year_cells'] = criterion['positive_year_cells']
        cell['grid_qualifying_cells'] = criterion['qualifying_cells']
        cell['grid_criterion_met'] = (
            criterion['criterion_met'] if evaluate else 'not_evaluated')
    return cells, criteria


def run_plateau_study(source: CompressionMarketSource, config,
                      *, funding_rates: dict[int, float] | None = None,
                      safety_check: Callable[[], None] = lambda: None
                      ) -> StudyResult:
    """Evaluate each window independently, then pool yearly rows by trades."""
    windows = validate_windows(config.windows)
    if not math.isfinite(config.cost_bps) or config.cost_bps < 0:
        raise ValueError('diagnostic cost must be finite and non-negative')
    if (not isinstance(config.bootstrap_resamples, int)
            or not (2 <= config.bootstrap_resamples <= 4000)):
        raise ValueError('require 2-4000 bootstrap resamples')
    if not isinstance(config.seed, int) or config.seed < 0:
        raise ValueError('require seed >= 0')
    rows: list[dict] = []
    coverage: dict[str, dict] = {}
    window_map: dict[str, tuple[date, date]] = {}
    first_eligible: dict[str, dict[int, str | None]] = {}
    for window in windows:
        safety_check()
        window_rows, window_coverage, window_first = _evaluate_plateau_window(
            source, window, config.cost_bps, config.bootstrap_resamples,
            config.seed, funding_rates, safety_check)
        rows.extend(window_rows)
        coverage[window.name] = window_coverage
        window_map[window.name] = (window.first, window.last)
        first_eligible[window.name] = window_first
    pooled_rows = pool_plateau_rows(rows, cost_bps=config.cost_bps)
    preregistered = is_preregistered_plateau_windows(windows)
    cells, criteria = build_plateau_cells(
        pooled_rows, evaluate=preregistered)
    return StudyResult(rows, coverage, window_map, first_eligible, config,
                       funding_rates is not None, pooled_rows, cells, criteria)
