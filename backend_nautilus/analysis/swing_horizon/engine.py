"""Causal BTC swing-horizon study on 4h/1D bars with bounded daily streaming."""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import math
from pathlib import Path
from typing import Callable

import numpy as np

from backend_nautilus.analysis.compression_study.engine import (
    _iter_tf_bars, admit_event, resolve_outcome,
)
from backend_nautilus.analysis.compression_study.source import CompressionMarketSource
from backend_nautilus.analysis.edge_scan.stats import block_bootstrap_mean_ci
from backend_nautilus.analysis.setup_lab.source import MINUTES, MarketDay
from backend_nautilus.analysis.trend_pullback.engine import (
    Window, _accumulate_coverage, _days, _empty_coverage, validate_windows,
)

TFS = (240, 1440)
TF_NAMES = {240: '4h', 1440: '1d'}
HOLDS = (240, 720, 1440)
SIDES = (1, -1)
ATR_PERIOD = 14
WARMUP_DAYS = 31
DATA_START = date(2020, 1, 1)
DIAGNOSTIC_COST_BPS = 13.0
GROUPS = ('base', 'flow_aligned', 'flow_reject', 'flow_unknown')
RULES = (
    ('tsmom_4h_lb6', 240),
    ('tsmom_1d_lb1', 1440),
    ('tsmom_1d_lb7', 1440),
    ('donchian_1d_lb20', 1440),
    ('donchian_4h_lb30', 240),
    ('large_move_cont_4h', 240),
    ('large_move_cont_1d', 1440),
    ('large_move_rev_4h', 240),
    ('large_move_rev_1d', 1440),
)
MAX_PRIOR_BARS = {240: 30, 1440: 20}
PREREGISTERED_WINDOWS = (
    ('design', date(2020, 1, 2), date(2022, 12, 31)),
    ('eval', date(2023, 1, 1), date(2025, 10, 31)),
    ('later', date(2026, 1, 1), date(2026, 12, 12)),
)
FUNDING_GRID_MS = 28_800_000
EPOCH_ORDINAL = date(1970, 1, 1).toordinal()
# Exact Decimal fallback only near the strict-zero boundary; never a tolerance.
_ALIGN_EPS = 1e-9


@dataclass(frozen=True, slots=True)
class Config:
    windows: tuple[Window, ...]
    cost_bps: float = DIAGNOSTIC_COST_BPS
    bootstrap_resamples: int = 1000
    seed: int = 12345
    min_free_ram_gb: float = 15.0
    max_rss_gb: float = 5.0
    low_priority: bool = False
    rule_set: str = 'default'


@dataclass(frozen=True, slots=True)
class StudyResult:
    rows: list[dict]
    coverage: dict[str, dict]
    windows: dict[str, tuple[date, date]]
    first_eligible: dict[str, dict[int, str | None]]
    config: Config
    funding_enabled: bool = False
    pooled_rows: list[dict] | None = None
    plateau_cells: list[dict] | None = None
    plateau_criteria: list[dict] | None = None


def window_floors(name: str) -> int:
    """Design requires >= 60 scored trades; eval >= 30; later/other >= 15."""
    if name == 'design':
        return 60
    if name == 'eval':
        return 30
    return 15


def abs_minutes_to_ms(abs_minutes: int) -> int:
    return (abs_minutes - EPOCH_ORDINAL * MINUTES) * 60_000


def _abs_to_iso(abs_minutes: int) -> str:
    seconds = (abs_minutes - EPOCH_ORDINAL * MINUTES) * 60
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%SZ')


_FUNDING_RATE_ABS_CAP = 0.0075


def load_funding_rates(path: Path) -> dict[int, float]:
    """Strictly validate the optional read-only 8h-grid funding table locally."""
    resolved = Path(path)
    if not resolved.is_file():
        raise ValueError(f'--funding-file must be an existing file: {resolved}')
    try:
        payload = json.loads(resolved.read_bytes().decode('utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f'failed to read funding table {resolved}: {exc}') from None
    if not isinstance(payload, dict):
        raise ValueError(f'funding table {resolved}: expected a JSON object')
    rows = payload.get('rows')
    if not isinstance(rows, list) or not rows:
        raise ValueError(f'funding table {resolved}: expected a non-empty rows array')
    rates: dict[int, float] = {}
    previous_ms: int | None = None
    for index, row in enumerate(rows):
        if not isinstance(row, list) or len(row) != 2:
            raise ValueError(
                f'funding table {resolved} row {index}: expected [timestamp_ms, rate]')
        stamp, rate = row
        if type(stamp) is not int:
            raise ValueError(
                f'funding table {resolved} row {index}: timestamp_ms must be an integer')
        if stamp < 0 or stamp % FUNDING_GRID_MS != 0:
            raise ValueError(
                f'funding table {resolved} row {index}: timestamp_ms must be on the '
                '8h UTC grid')
        if type(rate) not in (int, float):
            raise ValueError(f'funding table {resolved} row {index}: rate must be numeric')
        value = float(rate)
        if not math.isfinite(value):
            raise ValueError(f'funding table {resolved} row {index}: rate must be finite')
        if abs(value) > _FUNDING_RATE_ABS_CAP:
            raise ValueError(
                f'funding table {resolved} row {index}: rate exceeds sanity cap')
        if previous_ms is not None:
            if stamp == previous_ms:
                raise ValueError(
                    f'funding table {resolved} row {index}: duplicate timestamp_ms {stamp}')
            if stamp < previous_ms:
                raise ValueError(
                    f'funding table {resolved} row {index}: timestamps must be strictly '
                    'increasing')
        rates[stamp] = value
        previous_ms = stamp
    return rates


def funding_bps_for_trade(side: int, entry_abs: int, horizon: int,
                          rates: dict[int, float]) -> tuple[bool, float | None]:
    """Funding over settlements with entry < ts <= exit; unknown on any gap."""
    entry_ms = abs_minutes_to_ms(entry_abs)
    exit_ms = abs_minutes_to_ms(entry_abs + horizon)
    stamp = (entry_ms // FUNDING_GRID_MS + 1) * FUNDING_GRID_MS
    total = 0.0
    while stamp <= exit_ms:
        if stamp not in rates:
            return False, None
        total += float(rates[stamp])
        stamp += FUNDING_GRID_MS
    return True, -float(side) * total * 10_000.0


def flow_alignment(side: int, volume, taker) -> tuple[str, float]:
    """Decision-bar signed aggressor imbalance strictly > 0 (exact Decimal at zero)."""
    if volume is None or taker is None:
        return 'unknown', math.nan
    vol = np.asarray(volume, dtype=float)
    tak = np.asarray(taker, dtype=float)
    if (vol.shape != tak.shape or vol.size == 0 or not np.isfinite(vol).all()
            or not np.isfinite(tak).all()):
        return 'unknown', math.nan
    if (vol < 0).any() or (tak < 0).any() or (tak > vol).any():
        return 'unknown', math.nan
    total = float(vol.sum())
    taker_total = float(tak.sum())
    if not (math.isfinite(total) and total > 0 and math.isfinite(taker_total)):
        return 'unknown', math.nan
    imbalance = (2.0 * taker_total - total) / total
    if not math.isfinite(imbalance):
        return 'unknown', math.nan
    signed_approx = float(side) * imbalance
    if abs(signed_approx) > _ALIGN_EPS:
        return ('aligned' if signed_approx > 0.0 else 'reject'), imbalance
    volume_exact = sum((Decimal(str(float(v))) for v in vol), Decimal(0))
    taker_exact = sum((Decimal(str(float(t))) for t in tak), Decimal(0))
    if volume_exact <= 0 or not volume_exact.is_finite() or not taker_exact.is_finite():
        return 'unknown', math.nan
    imbalance_exact = (Decimal(2) * taker_exact - volume_exact) / volume_exact
    if not imbalance_exact.is_finite():
        return 'unknown', math.nan
    signed_exact = Decimal(int(side)) * imbalance_exact
    status = 'aligned' if signed_exact > Decimal(0) else 'reject'
    return status, float(imbalance_exact)


class TFState:
    """Per-TF causal completed-bar history, ATR14 and frozen rule triggers."""

    __slots__ = ('tf', 'max_bars', 'last_start', 'prev_close', 'bars', 'trs')

    def __init__(self, tf: int):
        if tf not in MAX_PRIOR_BARS:
            raise ValueError(f'unsupported swing-horizon timeframe: {tf}')
        self.tf = tf
        self.max_bars = MAX_PRIOR_BARS[tf]
        self.last_start: int | None = None
        self.prev_close: float | None = None
        self.bars: deque[tuple[float, float, float, float]] = deque(maxlen=self.max_bars)
        self.trs: deque[float] = deque(maxlen=ATR_PERIOD)

    def reset(self) -> None:
        self.last_start = None
        self.prev_close = None
        self.bars.clear()
        self.trs.clear()

    def _signals(self, open_: float, high: float, low: float,
                 close: float) -> dict[str, int]:
        signals: dict[str, int] = {}
        prior = list(self.bars)
        n = len(prior)
        name = TF_NAMES[self.tf]
        if self.tf == 240:
            if n >= 6:
                base = prior[-6][3]
                if base > 0:
                    ret = close / base - 1.0
                    if ret > 0:
                        signals['tsmom_4h_lb6'] = 1
                    elif ret < 0:
                        signals['tsmom_4h_lb6'] = -1
            if n >= 30:
                window = prior[-30:]
                high_max = max(bar[1] for bar in window)
                low_min = min(bar[2] for bar in window)
                if close > high_max:
                    signals['donchian_4h_lb30'] = 1
                elif close < low_min:
                    signals['donchian_4h_lb30'] = -1
        else:
            for lookback, rule in ((1, 'tsmom_1d_lb1'), (7, 'tsmom_1d_lb7')):
                if n >= lookback:
                    base = prior[-lookback][3]
                    if base > 0:
                        ret = close / base - 1.0
                        if ret > 0:
                            signals[rule] = 1
                        elif ret < 0:
                            signals[rule] = -1
            if n >= 20:
                window = prior[-20:]
                high_max = max(bar[1] for bar in window)
                low_min = min(bar[2] for bar in window)
                if close > high_max:
                    signals['donchian_1d_lb20'] = 1
                elif close < low_min:
                    signals['donchian_1d_lb20'] = -1
        if len(self.trs) == ATR_PERIOD:
            atr = sum(self.trs) / ATR_PERIOD
            if (math.isfinite(atr) and atr > 0 and math.isfinite(open_)
                    and math.isfinite(close)):
                if abs(close - open_) >= 2.0 * atr:
                    direction = 1 if close > open_ else (-1 if close < open_ else 0)
                    if direction:
                        signals[f'large_move_cont_{name}'] = direction
                        signals[f'large_move_rev_{name}'] = -direction
        return signals

    def feed(self, abs_start: int, complete: bool, open_: float, high: float,
             low: float, close: float) -> tuple[dict[str, int], bool]:
        values = (open_, high, low, close)
        if not complete or not all(
                isinstance(value, (int, float)) and math.isfinite(float(value))
                for value in values):
            self.reset()
            return {}, False
        if self.last_start is not None and abs_start != self.last_start + self.tf:
            self.reset()
        eligible = (len(self.bars) >= self.max_bars
                    and len(self.trs) == ATR_PERIOD)
        open_, high, low, close = (float(value) for value in values)
        signals = self._signals(open_, high, low, close)
        if self.prev_close is None:
            true_range = high - low
        else:
            true_range = max(high - low, abs(high - self.prev_close),
                             abs(low - self.prev_close))
        self.trs.append(true_range)
        self.bars.append((open_, high, low, close))
        self.prev_close = close
        self.last_start = abs_start
        return signals, eligible


@dataclass(frozen=True, slots=True)
class _Event:
    rule: str | None
    tf: int
    side: int
    horizon: int
    entry_abs: int
    flow: str | None


class _Stats:
    __slots__ = (
        'admitted', 'entry_unavailable', 'path_unavailable', 'split_censored',
        'flow_aligned', 'flow_reject', 'flow_unknown', 'days',
        'funding_known', 'funding_unknown', 'funding_sum', 'funding_gross_sum',
    )

    def __init__(self):
        self.admitted = 0
        self.entry_unavailable = 0
        self.path_unavailable = 0
        self.split_censored = 0
        self.flow_aligned = 0
        self.flow_reject = 0
        self.flow_unknown = 0
        self.days: dict[int, list[float]] = {}
        self.funding_known = 0
        self.funding_unknown = 0
        self.funding_sum = 0.0
        self.funding_gross_sum = 0.0

    def add(self, status: str, gross: float | None, entry_abs: int,
            flow: str | None, funding: tuple[bool, float | None] | None) -> None:
        self.admitted += 1
        if flow == 'aligned':
            self.flow_aligned += 1
        elif flow == 'reject':
            self.flow_reject += 1
        elif flow == 'unknown':
            self.flow_unknown += 1
        if status == 'scored':
            assert gross is not None
            self.days.setdefault(entry_abs // MINUTES, []).append(float(gross))
            if funding is not None:
                known, value = funding
                if known:
                    self.funding_known += 1
                    self.funding_sum += float(value)
                    self.funding_gross_sum += float(gross)
                else:
                    self.funding_unknown += 1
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


def _feed_state_day(market: MarketDay, day_ord: int, states: dict[int, TFState],
                    safety_check: Callable[[], None]) -> None:
    day_base = day_ord * MINUTES
    for tf in TFS:
        state = states[tf]
        for abs_start, complete, high, low, close, _vol, _taker in _iter_tf_bars(
                market, day_ord, tf, with_flow=False):
            open_ = float(market.bars[abs_start - day_base, 0]) if complete else math.nan
            state.feed(abs_start, complete, open_, high, low, close)
        safety_check()


def _evaluate_window(source: CompressionMarketSource, window: Window, cost_bps: float,
                     bootstrap_resamples: int, seed: int,
                     funding_rates: dict[int, float] | None,
                     safety_check: Callable[[], None]
                     ) -> tuple[list[dict], dict, dict[int, str | None]]:
    states = {tf: TFState(tf) for tf in TFS}
    warm_start = max(DATA_START, window.first - timedelta(days=WARMUP_DAYS))
    warm_day = warm_start
    while warm_day < window.first:
        safety_check()
        _feed_state_day(source.day(warm_day), warm_day.toordinal(), states, safety_check)
        warm_day += timedelta(days=1)

    admission: dict[tuple, int] = {}
    baseline_admission: dict[tuple, int] = {}
    rule_stats: dict[tuple, _Stats] = {}
    baseline_stats: dict[tuple, _Stats] = {}
    raw_counts: Counter = Counter()
    overlap_counts: Counter = Counter()
    pending: list[_Event] = []
    coverage = _empty_coverage()
    first_eligible: dict[int, str | None] = {tf: None for tf in TFS}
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
                        prev_market.bars, market.bars, day_ord - 1, window_end_abs)
                    record(event, status, gross)
                else:
                    remaining.append(event)
            pending = remaining

        day_base = day_ord * MINUTES
        for tf in TFS:
            state = states[tf]
            for abs_start, complete, high, low, close, volume, taker in _iter_tf_bars(
                    market, day_ord, tf, with_flow=True):
                if not complete:
                    state.feed(abs_start, False, math.nan, math.nan, math.nan, math.nan)
                    continue
                open_ = float(market.bars[abs_start - day_base, 0])
                signals, eligible = state.feed(
                    abs_start, True, open_, high, low, close)
                if not eligible:
                    continue
                if first_eligible[tf] is None:
                    first_eligible[tf] = _abs_to_iso(abs_start + tf)
                entry_abs = abs_start + tf
                for side in SIDES:
                    for horizon in HOLDS:
                        if admit_event(baseline_admission, (tf, side, horizon),
                                       entry_abs, horizon):
                            enqueue(_Event(None, tf, side, horizon, entry_abs, None))
                for rule_id, side in signals.items():
                    raw_counts[(rule_id, tf, side)] += 1
                    flow: str | None = None
                    for horizon in HOLDS:
                        if not admit_event(admission, (rule_id, tf, side, horizon),
                                           entry_abs, horizon):
                            overlap_counts[(rule_id, tf, side, horizon)] += 1
                            continue
                        if flow is None:
                            flow, _imbalance = flow_alignment(side, volume, taker)
                        enqueue(_Event(rule_id, tf, side, horizon, entry_abs, flow))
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
    rows = _build_rows(rule_stats, baseline_stats, raw_counts, overlap_counts,
                       window.name, cost_bps, bootstrap_resamples, seed,
                       funding_rates is not None)
    return rows, coverage, first_eligible


def _build_rows(rule_stats: dict, baseline_stats: dict, raw_counts: Counter,
                overlap_counts: Counter, window_name: str, cost_bps: float,
                bootstrap_resamples: int, seed: int,
                funding_enabled: bool) -> list[dict]:
    rows: list[dict] = []
    count_floor = window_floors(window_name)
    empty = _Stats()
    for rule_id, tf in RULES:
        for side in SIDES:
            side_name = 'LONG' if side == 1 else 'SHORT'
            for horizon in HOLDS:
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
                            accumulator.days, resamples=bootstrap_resamples, seed=seed)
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
                    count_met = scored >= count_floor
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
                        'count_floor_met': count_met,
                        'floors_met': count_met,
                    })
    return rows


def run_study(source: CompressionMarketSource, config: Config, *,
              funding_rates: dict[int, float] | None = None,
              safety_check: Callable[[], None] = lambda: None) -> StudyResult:
    """Evaluate each labelled UTC window independently with fresh frozen state."""
    if config.rule_set not in ('default', 'plateau'):
        raise ValueError(f'unsupported rule set: {config.rule_set!r}')
    if config.rule_set == 'plateau':
        from .plateau import run_plateau_study
        return run_plateau_study(source, config, funding_rates=funding_rates,
                                 safety_check=safety_check)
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
        window_rows, window_coverage, window_first = _evaluate_window(
            source, window, config.cost_bps, config.bootstrap_resamples,
            config.seed, funding_rates, safety_check)
        rows.extend(window_rows)
        coverage[window.name] = window_coverage
        window_map[window.name] = (window.first, window.last)
        first_eligible[window.name] = window_first
    return StudyResult(rows, coverage, window_map, first_eligible, config,
                       funding_rates is not None)
