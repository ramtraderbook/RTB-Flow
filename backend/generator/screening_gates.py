"""Deterministic window-relative gates for Cribado candidates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from math import ceil, floor, isfinite, isnan
from typing import Iterable


@dataclass(frozen=True)
class ScreeningGateConfig:
    min_trades_floor: int = 5
    min_trades_per_day: float = 0.15
    max_trades_per_day: float = 30.0
    min_active_bucket_pct: float = 0.30
    # Operator's explicit absolute minimum; when set (> 0) it replaces the
    # window-relative minimum. None/0 means "auto" (relative to the window).
    min_trades_override: int | None = None
    # The economic floor reads Cribado PnL, which is approximate. It stays off
    # unless a run opts in explicitly; financial targets belong to Replay.
    economic_floor_enabled: bool = False
    economic_min_sample: int = 20
    min_profit_factor_floor: float = 0.85
    max_drawdown_pct_ceiling: float = 40.0

    def __post_init__(self) -> None:
        values = (self.min_trades_per_day, self.max_trades_per_day,
                  self.min_active_bucket_pct, self.min_profit_factor_floor,
                  self.max_drawdown_pct_ceiling)
        if (not all(isfinite(v) and v >= 0 for v in values)
                or self.min_active_bucket_pct > 1
                or self.min_trades_floor < 0 or self.economic_min_sample < 0
                or (self.min_trades_override is not None and self.min_trades_override < 0)):
            raise ValueError('invalid screening gate configuration')


@dataclass(frozen=True)
class ScreeningVerdict:
    verdict: str
    failed_tier: str | None
    rule: str | None
    observed: int | float | None
    required: int | float | None
    window_days: int
    low_sample: bool
    coverage_unavailable: bool


def activity_trade_bounds(days: int, config: ScreeningGateConfig) -> tuple[int, int]:
    """Return the activity minimum and maximum for an inclusive window."""
    if days < 1:
        raise ValueError('invalid screening window')
    minimum = config.min_trades_override or max(config.min_trades_floor, ceil(config.min_trades_per_day * days))
    return minimum, floor(config.max_trades_per_day * days)


def evaluate_screening(
    trade_count: int,
    entry_timestamps: Iterable[datetime] | None,
    profit_factor: float,
    max_drawdown_pct: float,
    window_start: date,
    window_end: date,
    config: ScreeningGateConfig = ScreeningGateConfig(),
) -> ScreeningVerdict:
    """Evaluate inclusive UTC calendar dates; missing timestamps are explicit."""
    days = (window_end - window_start).days + 1
    if days < 1 or trade_count < 0:
        raise ValueError('invalid screening window or trade count')
    low_sample = config.economic_floor_enabled and trade_count < config.economic_min_sample
    unavailable = entry_timestamps is None

    def result(tier=None, rule=None, observed=None, required=None):
        return ScreeningVerdict('rejected' if tier else 'candidate', tier, rule,
                                observed, required, days, low_sample, unavailable)

    minimum, maximum = activity_trade_bounds(days, config)
    if trade_count < minimum:
        return result('activity', 'min_trades', trade_count, minimum)
    if trade_count > maximum:
        return result('activity', 'max_trades', trade_count, maximum)
    if entry_timestamps is not None:
        buckets = min(10, days)
        required = ceil(config.min_active_bucket_pct * buckets)
        start = datetime.combine(window_start, time.min, tzinfo=timezone.utc)
        end = start + timedelta(days=days)
        occupied = set()
        for timestamp in entry_timestamps:
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            timestamp = timestamp.astimezone(timezone.utc)
            if start <= timestamp < end:
                occupied.add(((timestamp - start) * buckets) // (end - start))
        if len(occupied) < required:
            return result('activity', 'active_buckets', len(occupied), required)
    if config.economic_floor_enabled and not low_sample:
        # +inf is a legitimate profit factor (no losing trades); only NaN is unusable.
        if isnan(profit_factor) or profit_factor < config.min_profit_factor_floor:
            return result('economic', 'min_profit_factor', profit_factor, config.min_profit_factor_floor)
        dd = abs(max_drawdown_pct)
        if not isfinite(dd) or dd > config.max_drawdown_pct_ceiling:
            return result('economic', 'max_drawdown_pct', dd, config.max_drawdown_pct_ceiling)
    return result()
