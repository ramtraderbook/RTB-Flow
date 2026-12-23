"""Research-only BTC positioning study engine (synthetic-testable, bounded)."""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import math
from pathlib import Path
from typing import Callable, Sequence

import numpy as np

from backend_nautilus.analysis.compression_study.source import (
    CompressionMarketSource, _read_price_rows,
)
from backend_nautilus.analysis.setup_lab.source import MINUTES, MarketDay

from .inputs import (
    DISCOVERY_CUTOFF_DATE, EPOCH, FUNDING_GRID_MS, HOUR_MS, HourlySeries,
    MetricSeries, StudyPaths, abs_minutes_to_ms, abs_to_iso,
    compute_fingerprints, effective_spot_prehistory_dir, load_funding_rates,
    load_hourly, load_metrics,
)
from .models import Config, StudyResult

IDEAS = ('P1', 'P2', 'P3', 'P4', 'P5', 'P6')
IDEA_NAMES = {
    'P1': 'funding_neg_long',
    'P2': 'oi_flush_long',
    'P3': 'oi_backed_momentum',
    'P4': 'smart_vs_crowd',
    'P5': 'spot_led_flow',
    'P6': 'trend_ensemble',
}
STAGES = {
    'discovery': (date(2021, 3, 1), date(2023, 12, 31)),
    'confirmation': (date(2024, 1, 1), date(2026, 12, 20)),
}
PRIMARY_HOLD = 1440
HOLDS = (720, 1440, 2880)
COST_BPS = 13.0
REPORT_COSTS = (11.0, 13.0, 20.0)
P6_COST_BPS = 6.5
P6_LOOKBACKS = (5, 10, 20, 30, 60, 90, 150, 250, 360)
P1_HOURS = (0, 8, 16)
HOURS_4H = (0, 4, 8, 12, 16, 20)
SCHEDULES = {
    'p1': {'hours': P1_HOURS, 'slots_per_day': 3, 'step': 480},
    '4h': {'hours': HOURS_4H, 'slots_per_day': 6, 'step': 240},
}
STATUS_SCORED = 1
STATUS_ENTRY_UNAVAILABLE = 2
STATUS_PATH_UNAVAILABLE = 3
STATUS_SPLIT_CENSORED = 4
STATUS_NAMES = {
    0: 'unknown',
    1: 'scored',
    2: 'entry_unavailable',
    3: 'path_unavailable',
    4: 'split_censored',
}
FEATURE_LEVELS = {
    'funding': (5, 10, 15),
    'oi': (5, 10, 15, 70, 80, 90),
    'ret': (10, 20, 30, 70, 80, 90),
    'ratio': (5, 10, 15, 85, 90, 95),
    'flow': (5, 10, 15, 85, 90, 95),
}
FEATURE_EXPECTED = {'funding': 540, 'oi': 1080, 'ret': 1080,
                    'ratio': 1080, 'flow': 1080}
SNAPSHOT_OFFSET_MS = 10 * 60_000
SNAPSHOT_STALE_MS = 60 * 60_000
WINDOW_DAYS = 180
PERP_DATA_START = date(2020, 1, 1)


# ------------------------------------------------------------------ pure helpers


def lookup_snapshot(ts_ms: np.ndarray, target_abs: int) -> int | None:
    """Latest 5m metric row with stamp in [T-60min, T-10min], else None."""
    ts = np.asarray(ts_ms, dtype=np.int64)
    if ts.size == 0:
        return None
    target_ms = abs_minutes_to_ms(target_abs)
    upper = target_ms - SNAPSHOT_OFFSET_MS
    idx = int(np.searchsorted(ts, upper, side='right')) - 1
    if idx < 0:
        return None
    if int(ts[idx]) < target_ms - SNAPSHOT_STALE_MS:
        return None
    return idx


def snapshot_field(ts_ms: np.ndarray, columns: dict[str, np.ndarray],
                   target_abs: int, field: str) -> float | None:
    idx = lookup_snapshot(ts_ms, target_abs)
    if idx is None:
        return None
    value = float(columns[field][idx])
    if not math.isfinite(value) or value <= 0.0:
        return None
    return value


def threshold_from_history(history: Sequence[tuple[int, float | None]],
                           now_abs: int, expected: int,
                           levels: Sequence[float]) -> dict | None:
    lower = now_abs - WINDOW_DAYS * MINUTES
    values = []
    for stamp, value in history:
        if stamp < lower or stamp >= now_abs or value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            values.append(number)
    if len(values) < math.ceil(0.8 * expected):
        return None
    quantiles = np.percentile(np.asarray(values, dtype=np.float64),
                              [float(level) for level in levels])
    return {level: float(q) for level, q in zip(levels, np.atleast_1d(quantiles))}


def _thresholds_current(history: Sequence[tuple[int, float]],
                        expected: int, levels: Sequence[float]) -> dict | None:
    if len(history) < math.ceil(0.8 * expected):
        return None
    values = np.fromiter((item[1] for item in history), dtype=np.float64,
                         count=len(history))
    q = np.percentile(values, [float(level) for level in levels])
    return {level: float(v) for level, v in zip(levels, np.atleast_1d(q))}


def p1_signal(f, p10) -> int:
    if f is None or p10 is None:
        return 0
    return 1 if float(f) <= float(p10) else 0


def p2_signal(oi, ret, p10_oi, p20_ret) -> int:
    if None in (oi, ret, p10_oi, p20_ret):
        return 0
    return 1 if float(oi) <= float(p10_oi) and float(ret) <= float(p20_ret) else 0


def p3_signal(oi, ret, p80_oi, p80_ret, p20_ret) -> int:
    if None in (oi, ret, p80_oi, p80_ret, p20_ret):
        return 0
    oi = float(oi); ret = float(ret)
    long = oi >= float(p80_oi) and ret >= float(p80_ret)
    short = oi >= float(p80_oi) and ret <= float(p20_ret)
    if long and short:
        return 0
    if long:
        return 1
    if short:
        return -1
    return 0


def p4_signal(d, p90_d, p10_d) -> int:
    if None in (d, p90_d, p10_d):
        return 0
    d = float(d)
    long = d >= float(p90_d)
    short = d <= float(p10_d)
    if long and short:
        return 0
    if long:
        return 1
    if short:
        return -1
    return 0


def p5_signal(d, p90_d, p10_d) -> int:
    return p4_signal(d, p90_d, p10_d)


def compute_imbalance(volume, taker_buy) -> float | None:
    vol = np.asarray(volume, dtype=np.float64)
    tak = np.asarray(taker_buy, dtype=np.float64)
    if vol.ndim != 1 or vol.shape != tak.shape or vol.size == 0:
        return None
    if not (np.isfinite(vol).all() and np.isfinite(tak).all()):
        return None
    if (vol < 0).any() or (tak < 0).any() or (tak > vol).any():
        return None
    total = float(vol.sum())
    taker = float(tak.sum())
    if not (math.isfinite(total) and total > 0.0 and math.isfinite(taker)):
        return None
    return float((2.0 * taker - total) / total)


def funding_feature_at(target_abs: int, rates: dict[int, float]) -> float | None:
    target_ms = abs_minutes_to_ms(target_abs)
    cutoff = target_ms - 60_000
    last_index = (cutoff - 1) // FUNDING_GRID_MS
    stamps = [(last_index - i) * FUNDING_GRID_MS for i in range(3)]
    if any(stamp not in rates for stamp in stamps):
        return None
    return float(sum(float(rates[stamp]) for stamp in stamps) / 3.0)


def funding_rate_sum(entry_abs: int, exit_abs: int,
                     rates: dict[int, float]) -> tuple[bool, float | None]:
    entry_ms = abs_minutes_to_ms(entry_abs)
    exit_ms = abs_minutes_to_ms(exit_abs)
    stamp = (entry_ms // FUNDING_GRID_MS + 1) * FUNDING_GRID_MS
    total = 0.0
    while stamp <= exit_ms:
        if stamp not in rates:
            return False, None
        total += float(rates[stamp])
        stamp += FUNDING_GRID_MS
    return True, float(total)


def funding_for_trade(entry_abs: int, exit_abs: int,
                      rates: dict[int, float], side: int = 1
                      ) -> tuple[bool, float | None]:
    known, total = funding_rate_sum(entry_abs, exit_abs, rates)
    if not known:
        return False, None
    return True, float(side) * float(total) * 10_000.0


# ------------------------------------------------------------------ P6 pure helpers


def p6_vol_scale(closes: Sequence[float]) -> tuple[float | None, float]:
    arr = np.asarray(closes, dtype=np.float64)
    if arr.size < 91 or not np.isfinite(arr[-91:]).all():
        return None, 0.0
    window = arr[-91:]
    if np.any(window <= 0.0):
        return None, 0.0
    returns = np.diff(window) / window[:-1]
    ann = float(np.std(returns, ddof=1) * math.sqrt(365.0))
    if not math.isfinite(ann) or ann <= 0.0:
        return (float(ann) if math.isfinite(ann) else None), 0.0
    return ann, float(min(1.0, 0.25 / ann))


def _mean_or_zero(values: Sequence[bool]) -> float:
    return float(sum(1 for value in values if value) / len(values)) if values else 0.0


class P6State:
    """Causal daily close trend-ensemble state; None/missing resets history."""

    def __init__(self, lookbacks: Sequence[int] = P6_LOOKBACKS):
        self.lookbacks = tuple(int(v) for v in lookbacks)
        if not self.lookbacks or any(v <= 0 for v in self.lookbacks):
            raise ValueError('lookbacks must be positive')
        self.maxlen = max(max(self.lookbacks), 91)
        self.closes: deque[float] = deque(maxlen=self.maxlen)
        self.long = {L: False for L in self.lookbacks}
        self.stops: dict[int, float | None] = {L: None for L in self.lookbacks}
        self._last = self._snapshot()

    def reset(self) -> None:
        self.closes.clear()
        self.long = {L: False for L in self.lookbacks}
        self.stops = {L: None for L in self.lookbacks}

    def _snapshot(self) -> dict:
        vals = list(self.closes)
        ens_full = _mean_or_zero([self.long[L] for L in self.lookbacks])
        le90 = [self.long[L] for L in self.lookbacks if L <= 90]
        ge30 = [self.long[L] for L in self.lookbacks if L >= 30]
        ens_le = _mean_or_zero(le90)
        ens_ge = _mean_or_zero(ge30)
        ann, scale = p6_vol_scale(vals) if len(vals) >= 91 else (None, 0.0)
        ready = len(vals) >= max(self.lookbacks) and len(vals) >= 91
        return {
            'long': dict(self.long),
            'stop': dict(self.stops),
            'ensemble_full': ens_full,
            'ensemble_le90': ens_le,
            'ensemble_ge30': ens_ge,
            'ann_vol': ann,
            'scale': float(scale),
            'exposure': float(ens_full * scale),
            'exposure_vol_off': float(ens_full),
            'exposure_le90': float(ens_le * scale),
            'exposure_ge30': float(ens_ge * scale),
            'bars': len(vals),
            'state_ready': bool(ready),
        }

    def snapshot(self) -> dict:
        return dict(self._last)

    def feed_close(self, close: float | None) -> dict:
        if close is None:
            self.reset()
            self._last = self._snapshot()
            return self.snapshot()
        value = float(close)
        if not math.isfinite(value) or value <= 0.0:
            self.reset()
            self._last = self._snapshot()
            return self.snapshot()
        self.closes.append(value)
        all_closes = list(self.closes)
        for L in self.lookbacks:
            if len(all_closes) < L:
                self.long[L] = False
                self.stops[L] = None
                continue
            window = all_closes[-L:]
            high = max(window)
            low = min(window)
            mid = (high + low) / 2.0
            if self.long[L]:
                stop = self.stops[L]
                stop = mid if stop is None else max(stop, mid)
                if value < stop:
                    self.long[L] = False
                    self.stops[L] = None
                else:
                    self.stops[L] = float(stop)
            elif value == high:
                self.long[L] = True
                self.stops[L] = float(mid)
            else:
                self.stops[L] = None
        self._last = self._snapshot()
        return self.snapshot()


def apply_rebalance_threshold(targets: Sequence[float],
                              threshold: float = 0.10) -> list[float]:
    current = 0.0
    out: list[float] = []
    for raw in targets:
        target = float(raw)
        if abs(target - current) >= float(threshold):
            current = target
        out.append(float(current))
    return out


def p6_net_returns(exposures, gross_returns, funding_sums, *,
                   cost_bps: float = P6_COST_BPS,
                   valid_mask=None) -> list[float | None]:
    n = len(exposures)
    if len(gross_returns) != n or len(funding_sums) != n:
        raise ValueError('P6 return arrays must have equal length')
    if valid_mask is not None and len(valid_mask) != n:
        raise ValueError('P6 valid_mask length mismatch')
    rate = float(cost_bps) / 10_000.0
    prev = 0.0
    out: list[float | None] = []
    for j in range(n):
        e = float(exposures[j])
        delta = abs(e - prev)
        valid = (valid_mask is None or bool(valid_mask[j]))
        g = float(gross_returns[j]) if valid else math.nan
        f = float(funding_sums[j]) if valid else math.nan
        if valid and math.isfinite(e) and math.isfinite(g) and math.isfinite(f):
            out.append(float(e * g - rate * delta - e * f))
        else:
            out.append(None)
        prev = e
    return out


def p6_timing_excess(net_returns, exposures, gross_returns, funding_sums,
                     valid_mask=None) -> tuple[float | None, list[float | None]]:
    n = len(exposures)
    if len(net_returns) != n or len(gross_returns) != n or len(funding_sums) != n:
        raise ValueError('P6 timing arrays must have equal length')
    valid_indices = []
    for j in range(n):
        if net_returns[j] is None:
            continue
        if valid_mask is not None and not bool(valid_mask[j]):
            continue
        valid_indices.append(j)
    excess: list[float | None] = [None] * n
    if not valid_indices:
        return None, excess
    mean_exposure = float(np.mean([float(exposures[j]) for j in valid_indices]))
    for j in valid_indices:
        buyhold = float(gross_returns[j]) - float(funding_sums[j])
        excess[j] = float(float(net_returns[j]) - mean_exposure * buyhold)
    mean_excess = float(np.mean([excess[j] for j in valid_indices]))
    return mean_excess, excess


def _annualized_from_returns(values) -> float | None:
    arr = np.asarray(values, dtype=np.float64)
    if arr.size == 0:
        return None
    if not np.isfinite(arr).all():
        return None
    product = float(np.prod(1.0 + arr))
    if product <= 0.0:
        return -1.0
    return float(product ** (365.0 / arr.size) - 1.0)


def p6_performance_stats(net_returns, exposures, valid_mask=None) -> dict:
    n_expo = len(exposures)
    pairs = []
    for j, value in enumerate(net_returns):
        if value is None or not math.isfinite(float(value)):
            continue
        if valid_mask is not None and not bool(valid_mask[j]):
            continue
        pairs.append(j)
    if not pairs:
        return {
            'days': 0, 'net_mean_return': None, 'net_mean_bps': None,
            'annualized_return': None, 'sharpe': None, 'max_drawdown': None,
            'time_in_market': None, 'turnover': 0.0,
            'remove_best1_annualized_return': None,
        }
    values = np.asarray([float(net_returns[j]) for j in pairs], dtype=np.float64)
    n = int(values.size)
    mean = float(values.mean())
    std = float(np.std(values, ddof=1)) if n > 1 else 0.0
    sharpe = (float(mean / std * math.sqrt(365.0))
              if std > 0.0 and math.isfinite(std) else None)
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for value in values:
        equity *= (1.0 + float(value))
        if equity > peak:
            peak = equity
        dd = (peak - equity) / peak if peak > 0.0 else 0.0
        if dd > max_dd:
            max_dd = dd
    in_market = float(np.mean([float(exposures[j]) > 0.0 for j in pairs]))
    turnover = 0.0
    prev = 0.0
    for raw in exposures:
        e = float(raw)
        turnover += abs(e - prev)
        prev = e
    remove_k = min(n, max(1, math.ceil(0.01 * n)))
    remaining = np.sort(values)[:n - remove_k]
    remove_ann = _annualized_from_returns(remaining) if remaining.size else None
    return {
        'days': n,
        'net_mean_return': mean,
        'net_mean_bps': float(mean * 10_000.0),
        'annualized_return': _annualized_from_returns(values),
        'sharpe': sharpe,
        'max_drawdown': float(max_dd),
        'time_in_market': in_market,
        'turnover': float(turnover),
        'remove_best1_annualized_return': remove_ann,
    }


# ------------------------------------------------------------------ admission / bootstrap / null


def admit_trades(idea: str, sides, slot_abs, horizon: int, status_codes,
                 gross_long_bps, funding_known, funding_rate_bps,
                 cost_bps: float = COST_BPS, entry_prices=None,
                 exit_prices=None) -> list[dict]:
    trades: list[dict] = []
    next_allowed: int | None = None
    n = len(slot_abs)
    for i in range(n):
        side = int(sides[i])
        if side == 0:
            continue
        decision_abs = int(slot_abs[i])
        entry_abs = decision_abs + 5
        if next_allowed is not None and entry_abs < next_allowed:
            continue
        next_allowed = entry_abs + int(horizon)
        code = int(status_codes[i])
        status = STATUS_NAMES.get(code, 'unknown')
        trade = {
            'idea': idea, 'slot': i, 'side': side,
            'decision_abs': decision_abs, 'entry_abs': entry_abs,
            'exit_abs': entry_abs + int(horizon), 'status': status,
            'entry_price': None, 'exit_price': None,
            'gross_bps': None, 'funding_known': False, 'funding_bps': None,
            'net_bps': None, 'net_11bps': None, 'net_20bps': None,
        }
        if code == STATUS_SCORED:
            gl = float(gross_long_bps[i])
            if entry_prices is not None:
                ep = float(entry_prices[i])
                if math.isfinite(ep):
                    trade['entry_price'] = ep
            if exit_prices is not None:
                xp = float(exit_prices[i])
                if math.isfinite(xp):
                    trade['exit_price'] = xp
            if math.isfinite(gl):
                trade['gross_bps'] = float(side * gl)
            if (math.isfinite(gl) and bool(funding_known[i])
                    and math.isfinite(float(funding_rate_bps[i]))):
                fr = float(funding_rate_bps[i])
                gross = float(side * gl)
                fund = float(side * fr)
                trade['funding_known'] = True
                trade['funding_bps'] = fund
                trade['net_bps'] = float(gross - cost_bps - fund)
                trade['net_11bps'] = float(gross - 11.0 - fund)
                trade['net_20bps'] = float(gross - 20.0 - fund)
        trades.append(trade)
    return trades


def bootstrap_month_blocks(records: Sequence[tuple[tuple[int, int], float]],
                           *, draws: int, seed: int) -> dict:
    if not isinstance(draws, int) or draws < 1:
        raise ValueError('draws must be a positive integer')
    grouped: dict[tuple[int, int], list[float]] = defaultdict(list)
    for key, raw in records:
        value = float(raw)
        if math.isfinite(value):
            grouped[tuple(key)].append(value)
    if not grouped:
        return {
            'ci_low': None, 'ci_high': None, 'p_share_le_zero': None,
            'draw_mean': None, 'draw_std': None, 'draws': draws, 'seed': seed,
        }
    months = sorted(grouped)
    sums = np.array([math.fsum(sorted(grouped[m])) for m in months],
                    dtype=np.float64)
    counts = np.array([len(grouped[m]) for m in months], dtype=np.int64)
    n_months = len(months)
    rng = np.random.default_rng(seed)
    draw_means = np.empty(draws, dtype=np.float64)
    offset = 0
    while offset < draws:
        size = min(256, draws - offset)
        idx = rng.integers(0, n_months, size=(size, n_months))
        draw_means[offset:offset + size] = (
            sums[idx].sum(axis=1) / counts[idx].sum(axis=1))
        offset += size
    low, high = np.percentile(draw_means, [2.5, 97.5])
    return {
        'ci_low': float(low),
        'ci_high': float(high),
        'p_share_le_zero': float(np.mean(draw_means <= 0.0)),
        'draw_mean': float(draw_means.mean()),
        'draw_std': float(draw_means.std(ddof=1)) if draws > 1 else 0.0,
        'draws': draws,
        'seed': seed,
    }


def sample_null_offsets(n_slots: int, slots_per_day: int, draws: int,
                        seed: int, *, min_days: int = 10) -> np.ndarray:
    if n_slots <= 0 or slots_per_day <= 0:
        raise ValueError('invalid null offset schedule')
    if not isinstance(draws, int) or draws < 1:
        raise ValueError('draws must be a positive integer')
    min_shift = int(min_days) * int(slots_per_day)
    eligible = np.array(
        [s for s in range(n_slots)
         if min(s, n_slots - s) >= min_shift], dtype=np.int64)
    if eligible.size == 0:
        raise ValueError('no circular shift offset of at least 10 days exists')
    rng = np.random.default_rng(seed)
    picks = rng.integers(0, eligible.size, size=int(draws))
    return eligible[picks]


def _summarize_null_draws(null_means: np.ndarray, observed: float | None,
                          draws: int, seed: int) -> dict:
    finite = null_means[np.isfinite(null_means)]
    valid = int(finite.size)
    if observed is None or not math.isfinite(float(observed)) or valid == 0:
        return {
            'observed_bps': observed,
            'null_mean_bps': float(finite.mean()) if valid else None,
            'null_std_bps': (float(finite.std(ddof=1)) if valid > 1 else None),
            'null_p05_bps': float(np.percentile(finite, 5)) if valid else None,
            'null_p95_bps': float(np.percentile(finite, 95)) if valid else None,
            'null_max_bps': float(finite.max()) if valid else None,
            'exceedances': None, 'valid_draws': valid, 'draws': draws,
            'seed': seed, 'p_value': None, 'mde_bps': None,
        }
    exceed = int(np.sum(finite >= float(observed)))
    p_value = float((1.0 + exceed) / (valid + 1.0))
    spread = float(finite.std(ddof=1)) if valid > 1 else 0.0
    mde = float((1.6448536269514722 + 0.8416212335729143) * spread)
    return {
        'observed_bps': float(observed),
        'null_mean_bps': float(finite.mean()),
        'null_std_bps': float(spread),
        'null_p05_bps': float(np.percentile(finite, 5)),
        'null_p95_bps': float(np.percentile(finite, 95)),
        'null_max_bps': float(finite.max()),
        'exceedances': exceed, 'valid_draws': valid, 'draws': int(draws),
        'seed': int(seed), 'p_value': p_value, 'mde_bps': mde,
    }


def timing_null_for_idea(sides, slot_abs, horizon: int, status_codes,
                         gross_long_bps, funding_known, funding_rate_bps,
                         *, cost_bps: float, draws: int, seed: int,
                         slots_per_day: int, min_days: int = 10) -> dict:
    side_arr = np.asarray(sides, dtype=np.int8)
    times = np.asarray(slot_abs, dtype=np.int64)
    status = np.asarray(status_codes, dtype=np.int8)
    gross = np.asarray(gross_long_bps, dtype=np.float64)
    fknown = np.asarray(funding_known, dtype=bool)
    frate = np.asarray(funding_rate_bps, dtype=np.float64)
    n = int(side_arr.size)
    if n == 0:
        return _summarize_null_draws(np.full(draws, np.nan), None, draws, seed)
    # Observed mean from actual admitted trades.
    trades = admit_trades('null', side_arr, times, horizon, status, gross,
                          fknown, frate, cost_bps=cost_bps)
    obs_vals = [float(t['net_bps']) for t in trades
                if t['status'] == 'scored' and t['net_bps'] is not None]
    observed = float(np.mean(obs_vals)) if obs_vals else None
    try:
        draw_offsets = sample_null_offsets(
            n, slots_per_day, draws, seed, min_days=min_days)
    except ValueError:
        return _summarize_null_draws(np.full(draws, np.nan), observed,
                                     draws, seed)
    step = int(times[1] - times[0]) if n > 1 else int(horizon)
    if step <= 0:
        step = 1
    k_slots = int(math.ceil(float(horizon) / float(step)))
    unique_offsets, inverse = np.unique(draw_offsets, return_inverse=True)
    means_by_offset = np.full(unique_offsets.size, np.nan, dtype=np.float64)
    batch_size = 512
    for start in range(0, unique_offsets.size, batch_size):
        offs = unique_offsets[start:start + batch_size]
        m = offs.size
        next_allowed = np.zeros(m, dtype=np.int64)
        sums = np.zeros(m, dtype=np.float64)
        counts = np.zeros(m, dtype=np.int64)
        for i in range(n):
            shifted_side = side_arr[(i - offs) % n]
            active = (shifted_side != 0) & (i >= next_allowed)
            if active.any():
                next_allowed[active] = i + k_slots
                if status[i] == STATUS_SCORED and bool(fknown[i]):
                    contrib = active & (shifted_side != 0)
                    if contrib.any():
                        sv = shifted_side[contrib].astype(np.float64)
                        net = (sv * float(gross[i]) - float(cost_bps)
                               - sv * float(frate[i]))
                        sums[contrib] += net
                        counts[contrib] += 1
        ok = counts > 0
        means_by_offset[start:start + m][ok] = (
            sums[ok] / counts[ok])
    null_means = means_by_offset[inverse]
    return _summarize_null_draws(null_means, observed, draws, seed)


def p6_timing_null(exposures, gross_returns, funding_sums, valid_mask, *,
                   cost_bps: float = P6_COST_BPS, draws: int, seed: int,
                   min_days: int = 10) -> dict:
    expo = np.asarray(exposures, dtype=np.float64)
    gross = np.asarray(gross_returns, dtype=np.float64)
    funding = np.asarray(funding_sums, dtype=np.float64)
    valid = np.asarray(valid_mask, dtype=bool) if valid_mask is not None else np.ones(
        expo.shape, dtype=bool)
    valid = valid & np.isfinite(gross) & np.isfinite(funding)
    n = int(expo.size)
    if n == 0:
        return _summarize_null_draws(np.full(draws, np.nan), None, draws, seed)
    rate = float(cost_bps) / 10_000.0

    def _means_for_offsets(offs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        m = offs.size
        sums = np.zeros(m, dtype=np.float64)
        counts = np.zeros(m, dtype=np.int64)
        for j in range(n):
            if not valid[j]:
                continue
            e_cur = expo[(j - offs) % n]
            if j == 0:
                prev = np.zeros(m, dtype=np.float64)
            else:
                prev = expo[(j - 1 - offs) % n]
            net = (e_cur * gross[j] - rate * np.abs(e_cur - prev)
                   - e_cur * funding[j])
            sums += net
            counts += 1
        return sums, counts

    sums0, counts0 = _means_for_offsets(np.zeros(1, dtype=np.int64))
    observed = (float(sums0[0] / counts0[0] * 10_000.0)
                if counts0[0] > 0 else None)
    try:
        draw_offsets = sample_null_offsets(
            n, 1, draws, seed, min_days=min_days)
    except ValueError:
        return _summarize_null_draws(np.full(draws, np.nan), observed,
                                     draws, seed)
    unique_offsets, inverse = np.unique(draw_offsets, return_inverse=True)
    means_by_offset = np.full(unique_offsets.size, np.nan, dtype=np.float64)
    batch_size = 512
    for start in range(0, unique_offsets.size, batch_size):
        offs = unique_offsets[start:start + batch_size]
        sums, counts = _means_for_offsets(offs)
        ok = counts > 0
        means_by_offset[start:start + offs.size][ok] = (
            sums[ok] / counts[ok] * 10_000.0)
    null_means = means_by_offset[inverse]
    return _summarize_null_draws(null_means, observed, draws, seed)


# ------------------------------------------------------------------ stats / gates


def summarize_trades(trades: Sequence[dict], *, draws: int = 0,
                     seed: int = 12345) -> dict:
    usable = []
    for index, trade in enumerate(trades):
        value = trade.get('net_bps')
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            usable.append((index, trade, number))
    if not usable:
        return {
            'scored_trades': 0, 'long_trades': 0, 'short_trades': 0,
            'gross_mean_bps': None, 'funding_mean_bps': None,
            'net_mean_bps': None, 'net_median_bps': None, 'win_rate': None,
            'profit_factor': None, 'worst_bps': None, 'max_drawdown_bps': None,
            'remove_top5_mean_bps': None, 'net_11bps_mean_bps': None,
            'net_20bps_mean_bps': None, 'bootstrap_ci_low_bps': None,
            'bootstrap_ci_high_bps': None, 'bootstrap_p': None,
            'bootstrap_draws': draws, 'bootstrap_seed': seed,
        }
    values = np.array([item[2] for item in usable], dtype=np.float64)
    n = int(values.size)
    gross_vals = []
    fund_vals = []
    net11_vals = []
    net20_vals = []
    for _, trade, net in usable:
        gross = trade.get('gross_bps')
        if gross is None:
            gross_v = net + COST_BPS + float(trade.get('funding_bps') or 0.0)
        else:
            gross_v = float(gross)
        funding = trade.get('funding_bps')
        gross_vals.append(gross_v)
        fund_vals.append(float(funding) if funding is not None else 0.0)
        n11 = trade.get('net_11bps')
        n20 = trade.get('net_20bps')
        net11_vals.append(float(n11) if n11 is not None
                          else net + COST_BPS - 11.0)
        net20_vals.append(float(n20) if n20 is not None
                          else net + COST_BPS - 20.0)
    positive = float(values[values > 0].sum())
    negative = float(values[values < 0].sum())
    pf = (positive / abs(negative)
          if positive > 0.0 and negative < 0.0 else None)
    ordered = sorted(usable, key=lambda item: (
        int(item[1].get('entry_abs', item[0])), item[0]))
    cumulative = 0.0
    peak = 0.0
    max_dd = 0.0
    for _, _, net in ordered:
        cumulative += net
        if cumulative > peak:
            peak = cumulative
        dd = peak - cumulative
        if dd > max_dd:
            max_dd = dd
    remove_k = min(n, max(1, math.ceil(0.05 * n)))
    remaining = np.sort(values)[:n - remove_k]
    remove_top5 = float(remaining.mean()) if remaining.size else None
    long_count = sum(1 for _, trade, _ in usable if int(trade.get('side', 0)) == 1)
    short_count = sum(1 for _, trade, _ in usable if int(trade.get('side', 0)) == -1)
    boot = {
        'ci_low': None, 'ci_high': None, 'p_share_le_zero': None,
    }
    if draws > 0:
        records = []
        for _, trade, net in usable:
            entry_abs = int(trade.get('entry_abs', 0))
            day = date.fromordinal(entry_abs // MINUTES)
            records.append(((day.year, day.month), net))
        boot = bootstrap_month_blocks(records, draws=draws, seed=seed)
    return {
        'scored_trades': n,
        'long_trades': long_count,
        'short_trades': short_count,
        'gross_mean_bps': float(np.mean(gross_vals)),
        'funding_mean_bps': float(np.mean(fund_vals)),
        'net_mean_bps': float(values.mean()),
        'net_median_bps': float(np.median(values)),
        'win_rate': float(np.mean(values > 0.0)),
        'profit_factor': pf,
        'worst_bps': float(values.min()),
        'max_drawdown_bps': float(max_dd),
        'remove_top5_mean_bps': remove_top5,
        'net_11bps_mean_bps': float(np.mean(net11_vals)),
        'net_20bps_mean_bps': float(np.mean(net20_vals)),
        'bootstrap_ci_low_bps': boot['ci_low'],
        'bootstrap_ci_high_bps': boot['ci_high'],
        'bootstrap_p': boot['p_share_le_zero'],
        'bootstrap_draws': draws,
        'bootstrap_seed': seed,
    }


def holm_reject(p_values: Sequence[float | None], alpha: float = 0.05) -> list[bool]:
    vals = []
    for raw in p_values:
        if raw is None:
            vals.append(1.0)
            continue
        value = float(raw)
        vals.append(value if math.isfinite(value) else 1.0)
    m = len(vals)
    if m == 0:
        return []
    order = sorted(range(m), key=lambda i: vals[i])
    result = [False] * m
    for rank, idx in enumerate(order, start=1):
        threshold = alpha / (m - rank + 1)
        if vals[idx] <= threshold:
            result[idx] = True
        else:
            break
    return result


def _gate(status: bool, requirement: str, observed) -> dict:
    return {
        'status': 'PASS' if status else 'FAIL',
        'requirement': requirement,
        'observed': observed,
    }


def _positive(value) -> bool:
    if value is None:
        return False
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number) and number > 0.0


def _gate_b(idea: str, stats: dict) -> dict:
    if idea == 'P6':
        ok = (_positive(stats.get('annualized_return'))
              and _positive(stats.get('timing_excess_mean_bps')))
        obs = {
            'annualized_return': stats.get('annualized_return'),
            'timing_excess_mean_bps': stats.get('timing_excess_mean_bps'),
        }
        return _gate(ok, 'P6 annualized return > 0 and timing excess mean > 0', obs)
    ok = _positive(stats.get('net_mean_bps'))
    return _gate(ok, 'net mean bps > 0', {'net_mean_bps': stats.get('net_mean_bps')})


def evaluate_discovery_idea_gates(idea: str, stats: dict,
                                  timing_p: float | None,
                                  positive_neighbours: int) -> dict:
    floor = 700 if idea == 'P6' else 80
    scored = stats.get('scored_trades')
    scored_int = int(scored) if scored is not None else 0
    gate_a = _gate(scored_int >= floor,
                   f'scored trades >= {floor}' if idea != 'P6'
                   else f'scored days >= {floor}',
                   {'scored_trades': scored_int})
    gate_b = _gate_b(idea, stats)
    p_ok = (timing_p is not None and math.isfinite(float(timing_p))
            and float(timing_p) <= 0.10)
    gate_c = _gate(p_ok, 'timing-null p <= 0.10',
                   {'timing_null_p': timing_p})
    gate_d = _gate(int(positive_neighbours) >= 3,
                   '>= 3 of 4 neighbours positive',
                   {'positive_neighbours': int(positive_neighbours)})
    gates = {'a': gate_a, 'b': gate_b, 'c': gate_c, 'd': gate_d}
    survivor = all(g['status'] == 'PASS' for g in gates.values())
    if survivor:
        label = 'SURVIVOR'
    elif (idea == 'P4' and gate_a['status'] == 'FAIL'
          and gate_b['status'] == 'PASS'
          and gate_c['status'] == 'PASS'
          and gate_d['status'] == 'PASS'):
        label = 'INSUFFICIENT DATA'
    else:
        label = 'NOT SURVIVOR'
    return {'gates': gates, 'survivor': bool(survivor), 'label': label}


def recompute_discovery_survivors(payload: dict) -> list[str]:
    """Recompute discovery survivors from stored gate booleans/statuses.

    Refuses malformed or inconsistent discovery reports instead of trusting
    the stored survivors list alone.
    """
    if not isinstance(payload, dict) or payload.get('stage') != 'discovery':
        raise ValueError('discovery gates.json is not a discovery report')
    ideas = payload.get('ideas')
    if not isinstance(ideas, dict):
        raise ValueError('discovery gates missing ideas object')

    def gate_passed(gate) -> bool:
        if isinstance(gate, bool):
            return gate
        if not isinstance(gate, dict):
            raise ValueError('discovery gate entry is not an object')
        status = gate.get('status')
        if isinstance(status, bool):
            return status
        if isinstance(status, str) and status in ('PASS', 'FAIL'):
            return status == 'PASS'
        raise ValueError('discovery gate has invalid stored status/boolean')

    ordered_keys = [idea for idea in IDEAS if idea in ideas] + sorted(
        key for key in ideas if key not in IDEAS)
    computed: list[str] = []
    for idea in ordered_keys:
        item = ideas[idea]
        if not isinstance(item, dict):
            raise ValueError(f'discovery idea {idea} is not an object')
        gates = item.get('gates')
        if not isinstance(gates, dict):
            raise ValueError(f'discovery idea {idea} is missing gates')
        passed = True
        for key in ('a', 'b', 'c', 'd'):
            if key not in gates:
                raise ValueError(f'discovery idea {idea} gate {key} missing')
            if not gate_passed(gates[key]):
                passed = False
        if 'survivor' in item and bool(item['survivor']) != passed:
            raise ValueError(
                f'discovery idea {idea} stored survivor boolean disagrees '
                'with its gates')
        if passed:
            computed.append(idea)
    stored = payload.get('survivors')
    if not isinstance(stored, list) or any(
            not isinstance(value, str) for value in stored):
        raise ValueError('discovery survivors must be a list of idea ids')
    if len(set(stored)) != len(stored):
        raise ValueError('discovery survivors contains duplicates')
    if stored != computed:
        raise ValueError(
            'confirmation refused: discovery survivor list disagrees with '
            'stored gates')
    return computed


def evaluate_confirmation_gates(records: dict[str, dict],
                                alpha: float = 0.05) -> dict:
    idea_keys = sorted(records)
    pvals: list[float | None] = []
    for idea in idea_keys:
        pvals.append(records[idea].get('timing_p'))
        pvals.append(records[idea].get('bootstrap_p'))
    rejected = holm_reject(pvals, alpha=alpha)
    out_ideas: dict[str, dict] = {}
    cursor = 0
    for idea in idea_keys:
        record = records[idea]
        stats = record.get('stats', {})
        timing_p = record.get('timing_p')
        bootstrap_p = record.get('bootstrap_p')
        timing_rej = rejected[cursor] if cursor < len(rejected) else False
        boot_rej = rejected[cursor + 1] if cursor + 1 < len(rejected) else False
        cursor += 2
        floor = 700 if idea == 'P6' else 60
        scored = stats.get('scored_trades')
        scored_int = int(scored) if scored is not None else 0
        gate_a = _gate(scored_int >= floor,
                       f'scored trades >= {floor}' if idea != 'P6'
                       else f'scored days >= {floor}',
                       {'scored_trades': scored_int})
        gate_b = _gate_b(idea, stats)
        gate_c = _gate(bool(timing_rej and boot_rej),
                       'Holm-adjusted timing-null p and bootstrap p both <= 0.05',
                       {'timing_p': timing_p, 'bootstrap_p': bootstrap_p,
                        'timing_p_holm_reject': bool(timing_rej),
                        'bootstrap_p_holm_reject': bool(boot_rej)})
        if idea == 'P6':
            ok_d = _positive(stats.get('remove_best1_annualized_return'))
            obs_d = {'remove_best1_annualized_return':
                     stats.get('remove_best1_annualized_return')}
            req_d = 'annualized net return after removing best 1% of days > 0'
        else:
            ok_d = _positive(stats.get('remove_top5_mean_bps'))
            obs_d = {'remove_top5_mean_bps': stats.get('remove_top5_mean_bps')}
            req_d = 'net mean after removing top 5% of trades > 0'
        gate_d = _gate(ok_d, req_d, obs_d)
        gate_e = _gate(int(record.get('positive_neighbours', 0)) >= 3,
                       '>= 3 of 4 neighbours positive',
                       {'positive_neighbours':
                        int(record.get('positive_neighbours', 0))})
        gates = {'a': gate_a, 'b': gate_b, 'c': gate_c,
                 'd': gate_d, 'e': gate_e}
        verdict = ('CONFIRMED' if all(g['status'] == 'PASS'
                                     for g in gates.values())
                   else 'NOT CONFIRMED')
        out_ideas[idea] = {
            'gates': gates,
            'verdict': verdict,
            'timing_p': timing_p,
            'bootstrap_p': bootstrap_p,
            'timing_p_holm_reject': bool(timing_rej),
            'bootstrap_p_holm_reject': bool(boot_rej),
        }
    return {
        'ideas': out_ideas,
        'holm_alpha': float(alpha),
        'holm_family_size': len(pvals),
    }


# ------------------------------------------------------------------ streaming evaluation


def _valid_bar_mask(bars: np.ndarray) -> np.ndarray:
    if bars.ndim != 2 or bars.shape[0] < MINUTES:
        mask = np.zeros(MINUTES, dtype=bool)
        if bars.ndim == 2 and bars.shape[0]:
            rows = min(MINUTES, bars.shape[0])
            with np.errstate(invalid='ignore'):
                mask[:rows] = (np.isfinite(bars[:rows, :4]).all(axis=1)
                               & (bars[:rows, 0] > 0.0)
                               & (bars[:rows, 2] > 0.0))
        return mask
    with np.errstate(invalid='ignore'):
        return (np.isfinite(bars[:MINUTES, :4]).all(axis=1)
                & (bars[:MINUTES, 0] > 0.0)
                & (bars[:MINUTES, 2] > 0.0))


def _daily_close(bars: np.ndarray) -> float | None:
    if bars.shape[0] < MINUTES:
        return None
    if not (np.isfinite(bars[:MINUTES, :5]).all()
            and float(bars[:MINUTES, 2].min()) > 0.0):
        return None
    return float(bars[MINUTES - 1, 3])


def _month_label(day: date) -> str:
    return f'{day.year:04d}-{day.month:02d}'


def _stage_months(first: date, last: date) -> list[str]:
    labels: list[str] = []
    year, month = first.year, first.month
    while (year, month) <= (last.year, last.month):
        labels.append(f'{year:04d}-{month:02d}')
        month += 1
        if month > 12:
            month = 1
            year += 1
    return labels


@dataclass(slots=True)
class _OutcomeTable:
    status: np.ndarray
    gross_long: np.ndarray
    funding_known: np.ndarray
    funding_rate_bps: np.ndarray
    entry_price: np.ndarray
    exit_price: np.ndarray

    @classmethod
    def create(cls, n: int) -> '_OutcomeTable':
        return cls(
            np.zeros(n, dtype=np.int8),
            np.full(n, np.nan, dtype=np.float64),
            np.zeros(n, dtype=bool),
            np.full(n, np.nan, dtype=np.float64),
            np.full(n, np.nan, dtype=np.float64),
            np.full(n, np.nan, dtype=np.float64),
        )


def _finalize_outcome(table: _OutcomeTable, slot: int, gross_long: float,
                      entry_abs: int, exit_abs: int,
                      rates: dict[int, float], entry_price: float,
                      exit_price: float) -> None:
    table.status[slot] = STATUS_SCORED
    table.gross_long[slot] = float(gross_long)
    table.entry_price[slot] = float(entry_price)
    table.exit_price[slot] = float(exit_price)
    known, rate_sum = funding_rate_sum(entry_abs, exit_abs, rates)
    if known and rate_sum is not None:
        table.funding_known[slot] = True
        table.funding_rate_bps[slot] = float(rate_sum) * 10_000.0


def _oi_change(metrics: MetricSeries, T_abs: int) -> float | None:
    cur = snapshot_field(metrics.ts_ms, metrics.columns, T_abs,
                         'sum_open_interest')
    prev = snapshot_field(metrics.ts_ms, metrics.columns, T_abs - MINUTES,
                          'sum_open_interest')
    if cur is None or prev is None:
        return None
    return float((cur / prev - 1.0) * 100.0)


def _ratio_d(metrics: MetricSeries, T_abs: int) -> float | None:
    a = snapshot_field(metrics.ts_ms, metrics.columns, T_abs,
                       'sum_toptrader_long_short_ratio')
    b = snapshot_field(metrics.ts_ms, metrics.columns, T_abs,
                       'count_long_short_ratio')
    if a is None or b is None:
        return None
    return float(math.log(a) - math.log(b))


def _build_spot_map(series: HourlySeries) -> dict[int, tuple[float, float]]:
    mapping: dict[int, tuple[float, float]] = {}
    for i in range(series.open_time_ms.size):
        if bool(series.valid[i]):
            mapping[int(series.open_time_ms[i])] = (
                float(series.volume[i]), float(series.taker_buy[i]))
    return mapping


def _spot_imbalance_24h(spot_map: dict[int, tuple[float, float]],
                        T_abs: int) -> float | None:
    t_ms = abs_minutes_to_ms(T_abs)
    vols = []
    takers = []
    for k in range(24):
        stamp = t_ms - (24 - k) * HOUR_MS
        item = spot_map.get(stamp)
        if item is None:
            return None
        vols.append(item[0])
        takers.append(item[1])
    return compute_imbalance(np.asarray(vols), np.asarray(takers))


def _flow_d(ring_vol: np.ndarray, ring_taker: np.ndarray,
            spot_map: dict[int, tuple[float, float]],
            T_abs: int) -> float | None:
    perp = compute_imbalance(ring_vol, ring_taker)
    if perp is None:
        return None
    spot = _spot_imbalance_24h(spot_map, T_abs)
    if spot is None:
        return None
    return float(spot - perp)


def _ring_append(ring_vol: np.ndarray, ring_taker: np.ndarray, pos: int,
                 vols: np.ndarray, takers: np.ndarray) -> int:
    n = int(vols.size)
    if n == 0:
        return pos
    idx = (pos + np.arange(n)) % MINUTES
    ring_vol[idx] = vols
    ring_taker[idx] = takers
    return (pos + n) % MINUTES


def _price_return(schedule_closes: dict[int, float | None],
                  T_abs: int) -> float | None:
    cur = schedule_closes.get(T_abs)
    prev = schedule_closes.get(T_abs - MINUTES)
    if cur is None or prev is None:
        return None
    cur = float(cur); prev = float(prev)
    if not (math.isfinite(cur) and math.isfinite(prev) and cur > 0 and prev > 0):
        return None
    return float((cur / prev - 1.0) * 100.0)


def _hourly_coverage_rows(series: HourlySeries, stage: str, idea_name: str,
                          stage_first: date, stage_last: date) -> list[dict]:
    counts: dict[str, int] = defaultdict(int)
    expected_by_month: dict[str, int] = {}
    day = stage_first
    while day <= stage_last:
        expected_by_month[_month_label(day)] = (
            expected_by_month.get(_month_label(day), 0) + 24)
        day += timedelta(days=1)
    for i in range(series.open_time_ms.size):
        stamp = int(series.open_time_ms[i])
        dt = datetime.fromtimestamp(stamp / 1000.0, tz=timezone.utc).date()
        if dt < stage_first or dt > stage_last:
            continue
        if bool(series.valid[i]):
            counts[_month_label(dt)] += 1
    rows = []
    for label in sorted(expected_by_month):
        rows.append({
            'stage': stage, 'month': label, 'idea': idea_name,
            'decision_slots': int(expected_by_month[label]),
            'feature_available': int(counts.get(label, 0)),
            'threshold_ready': int(0),
            'signals': int(0),
            'trades_scored': int(0),
        })
    return rows


def _empty_coverage() -> dict:
    return {
        'decision_slots': 0, 'feature_available': 0,
        'threshold_ready': 0, 'signals': 0, 'trades_scored': 0,
    }


def _coverage_inc(coverage: dict, idea: str, month: str,
                  field: str, amount: int = 1) -> None:
    key = (idea, month)
    bucket = coverage.get(key)
    if bucket is None:
        bucket = _empty_coverage()
        coverage[key] = bucket
    bucket[field] += int(amount)


def _p15_schedule() -> dict:
    stage_first, stage_last = STAGES['discovery']
    return {}  # placeholder (unused; kept for clarity)


def _build_stage_slots(stage_first: date, stage_last: date) -> dict[str, np.ndarray]:
    days = (stage_last - stage_first).days + 1
    result: dict[str, np.ndarray] = {}
    for key, spec in SCHEDULES.items():
        hours = spec['hours']
        arr = np.empty(days * len(hours), dtype=np.int64)
        idx = 0
        day = stage_first
        while day <= stage_last:
            base = day.toordinal() * MINUTES
            for hour in hours:
                arr[idx] = base + hour * 60
                idx += 1
            day += timedelta(days=1)
        result[key] = arr
    return result


def _trade_row(trade: dict, stage: str, idea: str) -> dict:
    return {
        'stage': stage,
        'row_kind': 'trade',
        'idea': idea,
        'name': IDEA_NAMES[idea],
        'side': int(trade['side']),
        'decision_time': abs_to_iso(int(trade['decision_abs'])),
        'entry_time': abs_to_iso(int(trade['entry_abs'])),
        'exit_time': abs_to_iso(int(trade['exit_abs'])),
        'decision_abs': int(trade['decision_abs']),
        'entry_abs': int(trade['entry_abs']),
        'exit_abs': int(trade['exit_abs']),
        'status': trade['status'],
        'entry_price': trade.get('entry_price'),
        'exit_price': trade.get('exit_price'),
        'exposure': None,
        'gross_bps': trade.get('gross_bps'),
        'cost_bps': COST_BPS if trade.get('gross_bps') is not None else None,
        'funding_known': bool(trade.get('funding_known')),
        'funding_bps': trade.get('funding_bps'),
        'net_bps': trade.get('net_bps'),
        'net_11bps': trade.get('net_11bps'),
        'net_20bps': trade.get('net_20bps'),
        'gross_return': None,
        'cost_return': None,
        'funding_return': None,
        'net_return': None,
        'timing_excess': None,
    }


def _p6_daily_row(stage: str, decision_day: date, valid: bool,
                  exposure: float, gross_return: float | None,
                  cost_return: float | None, funding_return: float | None,
                  net_return: float | None, timing_excess: float | None,
                  *, entry_price: float | None = None,
                  exit_price: float | None = None) -> dict:
    decision_abs = decision_day.toordinal() * MINUTES
    entry_abs = decision_abs + 5
    exit_abs = entry_abs + PRIMARY_HOLD
    return {
        'stage': stage,
        'row_kind': 'daily',
        'idea': 'P6',
        'name': IDEA_NAMES['P6'],
        'side': 0,
        'decision_time': abs_to_iso(decision_abs),
        'entry_time': abs_to_iso(entry_abs),
        'exit_time': abs_to_iso(exit_abs),
        'decision_abs': decision_abs,
        'entry_abs': entry_abs,
        'exit_abs': exit_abs,
        'status': 'scored' if valid else 'excluded',
        'entry_price': entry_price,
        'exit_price': exit_price,
        'exposure': float(exposure),
        'gross_bps': None,
        'cost_bps': None,
        'funding_known': bool(valid),
        'funding_bps': None,
        'net_bps': None,
        'net_11bps': None,
        'net_20bps': None,
        'gross_return': gross_return,
        'cost_return': cost_return,
        'funding_return': funding_return,
        'net_return': net_return,
        'timing_excess': timing_excess,
    }


def _null_row(stage: str, idea: str, timing: dict, stats: dict) -> dict:
    return {
        'stage': stage,
        'idea': idea,
        'name': IDEA_NAMES[idea],
        'statistic': 'mean_net_daily_bps' if idea == 'P6' else 'mean_net_bps',
        'observed': timing.get('observed_bps'),
        'observed_unit': 'bps/day' if idea == 'P6' else 'bps',
        'null_mean': timing.get('null_mean_bps'),
        'null_sd': timing.get('null_std_bps'),
        'null_p05': timing.get('null_p05_bps'),
        'null_p95': timing.get('null_p95_bps'),
        'null_max': timing.get('null_max_bps'),
        'exceedances': timing.get('exceedances'),
        'valid_draws': timing.get('valid_draws'),
        'draws': timing.get('draws'),
        'seed': timing.get('seed'),
        'p_value': timing.get('p_value'),
        'mde_bps': timing.get('mde_bps'),
        'bootstrap_ci_low': stats.get('bootstrap_ci_low_bps'),
        'bootstrap_ci_high': stats.get('bootstrap_ci_high_bps'),
        'bootstrap_p': stats.get('bootstrap_p'),
    }


def _per_year_holder(idea: str, stage: str, stats: dict, year: int) -> dict:
    return {
        'stage': stage,
        'idea': idea,
        'name': IDEA_NAMES[idea],
        'year': int(year),
        'scored_trades': stats.get('scored_trades', 0),
        'long_trades': stats.get('long_trades'),
        'short_trades': stats.get('short_trades'),
        'gross_mean_bps': stats.get('gross_mean_bps'),
        'funding_mean_bps': stats.get('funding_mean_bps'),
        'net_mean_bps': stats.get('net_mean_bps'),
        'net_median_bps': stats.get('net_median_bps'),
        'net_11bps_mean_bps': stats.get('net_11bps_mean_bps'),
        'net_20bps_mean_bps': stats.get('net_20bps_mean_bps'),
        'win_rate': stats.get('win_rate'),
        'profit_factor': stats.get('profit_factor'),
        'worst_bps': stats.get('worst_bps'),
        'max_drawdown_bps': stats.get('max_drawdown_bps'),
        'annualized_return': stats.get('annualized_return'),
        'sharpe': stats.get('sharpe'),
        'max_drawdown': stats.get('max_drawdown'),
        'time_in_market': stats.get('time_in_market'),
        'turnover': stats.get('turnover'),
        'timing_excess_mean_bps': stats.get('timing_excess_mean_bps'),
    }


def run_study(paths: StudyPaths, config: Config, *,
              discovery_payload: dict | None = None,
              repo_root: Path | None = None,
              safety_check: Callable[[], None] = lambda: None) -> StudyResult:
    if config.stage not in STAGES:
        raise ValueError(f'unsupported stage: {config.stage}')
    stage = config.stage
    stage_first, stage_last = STAGES[stage]
    if config.bootstrap_draws < 1 or config.timing_null_draws < 1:
        raise ValueError('draws must be positive integers')
    if config.seed < 0:
        raise ValueError('seed must be >= 0')
    if not math.isfinite(config.cost_bps) or config.cost_bps < 0:
        raise ValueError('cost_bps must be finite and non-negative')
    repo = repo_root or Path(__file__).resolve().parents[3]
    survivors_from_discovery: list[str] = []
    if stage == 'confirmation':
        if discovery_payload is None or not isinstance(discovery_payload, dict):
            raise ValueError('confirmation requires --discovery-dir')
        survivors = recompute_discovery_survivors(discovery_payload)
        if not survivors:
            raise ValueError('no discovery survivor; confirmation is not run')
        for idea in survivors:
            if idea not in IDEAS:
                raise ValueError(f'unknown survivor in discovery gates: {idea!r}')
        recorded = discovery_payload.get('fingerprints')
        if not isinstance(recorded, dict):
            raise ValueError('discovery gates missing fingerprints')
    fingerprints = compute_fingerprints(paths, config, repo)
    evaluated_ideas = list(IDEAS)
    if stage == 'confirmation':
        for key in ('config_sha256', 'code_sha256', 'input_sha256'):
            if recorded.get(key) != fingerprints.get(key):
                raise ValueError(
                    f'confirmation refused: {key} differs from discovery')
        evaluated_ideas = [idea for idea in IDEAS
                           if idea in set(survivors)]
        survivors_from_discovery = list(evaluated_ideas)

    stage_days = (stage_last - stage_first).days + 1
    stage_end_abs = (stage_last.toordinal() + 1) * MINUTES
    cutoff_ms = abs_minutes_to_ms(stage_end_abs)
    sources = CompressionMarketSource(paths.data_dir, paths.extra_klines_dir)
    rates = load_funding_rates(paths.funding_file, cutoff_ms)
    premium_series = load_hourly(paths.premium_file, '--premium-file', cutoff_ms)
    spot_series = load_hourly(paths.spot_1h_file, '--spot-1h-file', cutoff_ms)
    spot_map = _build_spot_map(spot_series)
    metrics: MetricSeries | None = None
    if any(idea in evaluated_ideas for idea in ('P2', 'P3', 'P4')):
        metrics = load_metrics(paths.metrics_file, cutoff_ms)

    p15_ideas = [idea for idea in evaluated_ideas if idea != 'P6']
    p6_evaluated = 'P6' in evaluated_ideas
    use_p1 = 'P1' in p15_ideas
    use_4h = any(idea in p15_ideas for idea in ('P2', 'P3', 'P4', 'P5'))
    need_oi_ret = any(idea in p15_ideas for idea in ('P2', 'P3'))
    need_ratio = 'P4' in p15_ideas
    need_flow = 'P5' in p15_ideas
    slot_times = _build_stage_slots(stage_first, stage_last)
    outcome_tables: dict[tuple[str, int], _OutcomeTable] = {}
    if use_p1:
        for hold in HOLDS:
            outcome_tables[('p1', hold)] = _OutcomeTable.create(stage_days * 3)
    if use_4h:
        for hold in HOLDS:
            outcome_tables[('4h', hold)] = _OutcomeTable.create(stage_days * 6)
    signals_primary: dict[str, np.ndarray] = {}
    signals_loose: dict[str, np.ndarray] = {}
    signals_tight: dict[str, np.ndarray] = {}
    for idea in p15_ideas:
        n_slots = stage_days * (3 if idea == 'P1' else 6)
        signals_primary[idea] = np.zeros(n_slots, dtype=np.int8)
        signals_loose[idea] = np.zeros(n_slots, dtype=np.int8)
        signals_tight[idea] = np.zeros(n_slots, dtype=np.int8)

    histories: dict[str, deque] = {key: deque() for key in FEATURE_LEVELS}
    coverage: dict[tuple[str, str], dict] = {}
    stage_months = _stage_months(stage_first, stage_last)
    evaluated_p15 = p15_ideas
    for idea in evaluated_p15 + ([ 'P6' ] if p6_evaluated else []):
        for month in stage_months:
            coverage[(idea, month)] = _empty_coverage()

    trades_rows: list[dict] = []
    per_year_rows: list[dict] = []
    neighbours_rows: list[dict] = []
    null_rows: list[dict] = []
    idea_stats: dict[str, dict] = {}
    idea_timing: dict[str, dict] = {}
    idea_bootstrap_p: dict[str, float | None] = {}
    idea_positive_neighbours: dict[str, int] = {}

    # ---- P6 prehistory and state
    p6_state = P6State() if p6_evaluated else None
    if p6_evaluated:
        pre_dir = effective_spot_prehistory_dir(paths.spot_prehistory_dir)
        pre_days: list[date] = []
        if pre_dir.is_dir():
            for path in pre_dir.iterdir():
                if not path.is_file() or path.suffix != '.parquet':
                    continue
                try:
                    day = datetime.strptime(path.stem, '%Y-%m-%d').date()
                except ValueError:
                    continue
                if day <= date(2019, 12, 31):
                    pre_days.append(day)
        if pre_days:
            pre_days.sort()
            first_pre = pre_days[0]
            day = first_pre
            while day <= date(2019, 12, 31):
                safety_check()
                path = pre_dir / f'{day.isoformat()}.parquet'
                if path.is_file():
                    bars = _read_price_rows(path, day)
                    close = _daily_close(bars)
                else:
                    close = None
                p6_state.feed_close(close)
                day += timedelta(days=1)

    p6_n = max(0, stage_days - 1)
    p6_exposures = {
        'primary': np.full(p6_n, np.nan, dtype=np.float64),
        'vol_off': np.full(p6_n, np.nan, dtype=np.float64),
        'le90': np.full(p6_n, np.nan, dtype=np.float64),
        'ge30': np.full(p6_n, np.nan, dtype=np.float64),
    }
    p6_gross = np.full(p6_n, np.nan, dtype=np.float64)
    p6_funding = np.full(p6_n, np.nan, dtype=np.float64)
    p6_entry_price = np.full(p6_n, np.nan, dtype=np.float64)
    p6_exit_price = np.full(p6_n, np.nan, dtype=np.float64)
    p6_valid = np.zeros(p6_n, dtype=bool)
    p6_pending: dict | None = None

    p15_emit_start = stage_first - timedelta(days=WINDOW_DAYS)
    p15_stream_start = stage_first - timedelta(days=WINDOW_DAYS + 2)
    if p15_stream_start < PERP_DATA_START:
        p15_stream_start = PERP_DATA_START
    loop_start = PERP_DATA_START if p6_evaluated else p15_stream_start
    p15_active = False
    ring_vol = np.full(MINUTES, np.nan, dtype=np.float64)
    ring_taker = np.full(MINUTES, np.nan, dtype=np.float64)
    ring_pos = 0
    schedule_closes: dict[int, float | None] = {}
    prev_day_last_close: float | None = None
    pending_outcomes: list[dict] = []

    def emit_p1(T_abs: int) -> None:
        hist = histories['funding']
        while hist and hist[0][0] < T_abs - WINDOW_DAYS * MINUTES:
            hist.popleft()
        f = funding_feature_at(T_abs, rates)
        day = date.fromordinal(T_abs // MINUTES)
        month = _month_label(day)
        in_stage = stage_first <= day <= stage_last
        thresholds = None
        if day >= p15_emit_start and day >= stage_first:
            thresholds = _thresholds_current(
                hist, FEATURE_EXPECTED['funding'], FEATURE_LEVELS['funding'])
        if in_stage and 'P1' in p15_ideas:
            _coverage_inc(coverage, 'P1', month, 'decision_slots')
            if f is not None:
                _coverage_inc(coverage, 'P1', month, 'feature_available')
            ready = thresholds is not None
            if ready:
                _coverage_inc(coverage, 'P1', month, 'threshold_ready')
            if ready:
                primary = p1_signal(f, thresholds[10])
                loose = p1_signal(f, thresholds[15])
                tight = p1_signal(f, thresholds[5])
            else:
                primary = loose = tight = 0
            hour_index = P1_HOURS.index((T_abs % MINUTES) // 60)
            slot_idx = ((day - stage_first).days * 3) + hour_index
            signals_primary['P1'][slot_idx] = primary
            signals_loose['P1'][slot_idx] = loose
            signals_tight['P1'][slot_idx] = tight
            if primary != 0:
                _coverage_inc(coverage, 'P1', month, 'signals')
        if f is not None:
            hist.append((T_abs, float(f)))

    def emit_4h(T_abs: int, day: date) -> None:
        in_stage = stage_first <= day <= stage_last
        month = _month_label(day)
        oi_val = ret_val = ratio_val = flow_val = None
        if need_oi_ret:
            oi_val = _oi_change(metrics, T_abs)
            ret_val = _price_return(schedule_closes, T_abs)
        if need_ratio:
            ratio_val = _ratio_d(metrics, T_abs)
        if need_flow:
            flow_val = _flow_d(ring_vol, ring_taker, spot_map, T_abs)
        current_values = {
            'oi': oi_val, 'ret': ret_val,
            'ratio': ratio_val, 'flow': flow_val,
        }
        needed_feature_keys = []
        if need_oi_ret:
            needed_feature_keys.extend(('oi', 'ret'))
        if need_ratio:
            needed_feature_keys.append('ratio')
        if need_flow:
            needed_feature_keys.append('flow')
        for key in needed_feature_keys:
            hist = histories[key]
            while hist and hist[0][0] < T_abs - WINDOW_DAYS * MINUTES:
                hist.popleft()
        thresholds: dict[str, dict | None] = {}
        if day >= stage_first:
            for key in needed_feature_keys:
                thresholds[key] = _thresholds_current(
                    histories[key], FEATURE_EXPECTED[key], FEATURE_LEVELS[key])
        for key in needed_feature_keys:
            value = current_values[key]
            if value is not None and math.isfinite(float(value)):
                histories[key].append((T_abs, float(value)))
        if not in_stage:
            return
        hour_index = HOURS_4H.index((T_abs % MINUTES) // 60)
        slot_idx = ((day - stage_first).days * 6) + hour_index
        oi_thr = thresholds.get('oi')
        ret_thr = thresholds.get('ret')
        ratio_thr = thresholds.get('ratio')
        flow_thr = thresholds.get('flow')
        for idea in p15_ideas:
            if idea == 'P1':
                continue
            _coverage_inc(coverage, idea, month, 'decision_slots')
            if idea in ('P2', 'P3'):
                feature_ok = oi_val is not None and ret_val is not None
                ready = oi_thr is not None and ret_thr is not None
                if idea == 'P2':
                    primary = p2_signal(oi_val, ret_val, oi_thr[10],
                                        ret_thr[20]) if ready else 0
                    loose = p2_signal(oi_val, ret_val, oi_thr[15],
                                      ret_thr[30]) if ready else 0
                    tight = p2_signal(oi_val, ret_val, oi_thr[5],
                                      ret_thr[10]) if ready else 0
                else:
                    primary = p3_signal(oi_val, ret_val, oi_thr[80],
                                        ret_thr[80], ret_thr[20]) if ready else 0
                    loose = p3_signal(oi_val, ret_val, oi_thr[70],
                                      ret_thr[70], ret_thr[30]) if ready else 0
                    tight = p3_signal(oi_val, ret_val, oi_thr[90],
                                      ret_thr[90], ret_thr[10]) if ready else 0
            elif idea == 'P4':
                feature_ok = ratio_val is not None
                ready = ratio_thr is not None
                if ready:
                    primary = p4_signal(ratio_val, ratio_thr[90], ratio_thr[10])
                    loose = p4_signal(ratio_val, ratio_thr[85], ratio_thr[15])
                    tight = p4_signal(ratio_val, ratio_thr[95], ratio_thr[5])
                else:
                    primary = loose = tight = 0
            else:  # P5
                feature_ok = flow_val is not None
                ready = flow_thr is not None
                if ready:
                    primary = p5_signal(flow_val, flow_thr[90], flow_thr[10])
                    loose = p5_signal(flow_val, flow_thr[85], flow_thr[15])
                    tight = p5_signal(flow_val, flow_thr[95], flow_thr[5])
                else:
                    primary = loose = tight = 0
            if feature_ok:
                _coverage_inc(coverage, idea, month, 'feature_available')
            if ready:
                _coverage_inc(coverage, idea, month, 'threshold_ready')
            if primary != 0:
                _coverage_inc(coverage, idea, month, 'signals')
            signals_primary[idea][slot_idx] = primary
            signals_loose[idea][slot_idx] = loose
            signals_tight[idea][slot_idx] = tight

    day = loop_start
    while day <= stage_last:
        safety_check()
        market = sources.day(day)
        bars = market.bars
        day_ord = day.toordinal()
        day_start = day_ord * MINUTES
        day_end = day_start + MINUTES
        valid_mask = _valid_bar_mask(bars)
        is_stage_day = stage_first <= day <= stage_last
        day_index = (day - stage_first).days

        # 1) Resolve pending 1m outcomes against today's bars.
        if pending_outcomes:
            remaining: list[dict] = []
            for ev in pending_outcomes:
                table = outcome_tables[(ev['sched'], ev['hold'])]
                exit_abs = ev['exit_abs']
                end_abs = min(exit_abs, day_end - 1)
                rel_start = max(ev['entry_abs'], day_start) - day_start
                rel_end = end_abs - day_start
                if rel_end < rel_start:
                    table.status[ev['slot']] = STATUS_PATH_UNAVAILABLE
                    continue
                if not valid_mask[rel_start:rel_end + 1].all():
                    table.status[ev['slot']] = STATUS_PATH_UNAVAILABLE
                    continue
                if exit_abs < day_end:
                    rel_exit = exit_abs - day_start
                    exit_price = float(bars[rel_exit, 0])
                    gross = (exit_price / ev['entry_price'] - 1.0) * 10_000.0
                    _finalize_outcome(table, ev['slot'], gross, ev['entry_abs'],
                                      exit_abs, rates, ev['entry_price'],
                                      exit_price)
                else:
                    remaining.append(ev)
            pending_outcomes = remaining

        # 2) Resolve pending P6 daily observation.
        if p6_pending is not None:
            ev = p6_pending
            p6_pending = None
            j = ev['index']
            exit_abs = ev['exit_abs']
            rel_exit = exit_abs - day_start
            if (ev['path_ok'] and 0 <= rel_exit < MINUTES
                    and valid_mask[0:rel_exit + 1].all()):
                exit_price = float(bars[rel_exit, 0])
                if exit_price > 0.0 and ev['entry_price'] > 0.0:
                    p6_gross[j] = exit_price / ev['entry_price'] - 1.0
                    p6_entry_price[j] = float(ev['entry_price'])
                    p6_exit_price[j] = float(exit_price)
                    known, rate_sum = funding_rate_sum(
                        ev['entry_abs'], exit_abs, rates)
                    if known and rate_sum is not None:
                        p6_funding[j] = float(rate_sum)
                        p6_valid[j] = True
                    else:
                        p6_valid[j] = False
            else:
                p6_valid[j] = False

        # 3) P6 exposure/observation creation.
        if p6_evaluated:
            snap = p6_state.snapshot()
            if is_stage_day:
                month = _month_label(day)
                _coverage_inc(coverage, 'P6', month, 'decision_slots')
                if snap.get('state_ready'):
                    _coverage_inc(coverage, 'P6', month, 'feature_available')
                    _coverage_inc(coverage, 'P6', month, 'threshold_ready')
                if snap.get('exposure', 0.0) > 0.0:
                    _coverage_inc(coverage, 'P6', month, 'signals')
            if is_stage_day and day < stage_last:
                j = day_index
                p6_exposures['primary'][j] = float(snap['exposure'])
                p6_exposures['vol_off'][j] = float(snap['exposure_vol_off'])
                p6_exposures['le90'][j] = float(snap['exposure_le90'])
                p6_exposures['ge30'][j] = float(snap['exposure_ge30'])
                entry_abs = day_start + 5
                exit_abs = entry_abs + PRIMARY_HOLD
                if valid_mask[5] and valid_mask[5:].all():
                    entry_price = float(bars[5, 0])
                    p6_entry_price[j] = entry_price
                    p6_pending = {
                        'index': j, 'entry_abs': entry_abs,
                        'exit_abs': exit_abs, 'entry_price': entry_price,
                        'path_ok': True,
                    }
                else:
                    p6_valid[j] = False

        # 4) Create all scheduled stage outcome events for this day.
        if is_stage_day:
            for sched, enabled in (('p1', use_p1), ('4h', use_4h)):
                if not enabled:
                    continue
                spec = SCHEDULES[sched]
                spd = spec['slots_per_day']
                for k, hour in enumerate(spec['hours']):
                    T_abs = day_start + hour * 60
                    slot = day_index * spd + k
                    for hold in HOLDS:
                        table = outcome_tables[(sched, hold)]
                        entry_abs = T_abs + 5
                        exit_abs = entry_abs + hold
                        if entry_abs >= stage_end_abs or exit_abs >= stage_end_abs:
                            table.status[slot] = STATUS_SPLIT_CENSORED
                            continue
                        rel_entry = entry_abs - day_start
                        if not (0 <= rel_entry < MINUTES and valid_mask[rel_entry]):
                            table.status[slot] = STATUS_ENTRY_UNAVAILABLE
                            continue
                        entry_price = float(bars[rel_entry, 0])
                        if exit_abs < day_end:
                            rel_exit = exit_abs - day_start
                            if not valid_mask[rel_entry:rel_exit + 1].all():
                                table.status[slot] = STATUS_PATH_UNAVAILABLE
                                continue
                            exit_price = float(bars[rel_exit, 0])
                            gross = (exit_price / entry_price - 1.0) * 10_000.0
                            _finalize_outcome(table, slot, gross, entry_abs,
                                              exit_abs, rates, entry_price,
                                              exit_price)
                        else:
                            if not valid_mask[rel_entry:].all():
                                table.status[slot] = STATUS_PATH_UNAVAILABLE
                                continue
                            pending_outcomes.append({
                                'sched': sched, 'hold': hold, 'slot': slot,
                                'entry_abs': entry_abs, 'exit_abs': exit_abs,
                                'entry_price': entry_price,
                            })

        # 5) P1-P5 feature decisions and ring updates.
        if p15_ideas and day >= p15_stream_start:
            if not p15_active:
                p15_active = True
                ring_vol[:] = np.nan
                ring_taker[:] = np.nan
                ring_pos = 0
                schedule_closes = {}
                prev_day_last_close = None
            flow_vol = np.full(MINUTES, np.nan, dtype=np.float64)
            flow_taker = np.full(MINUTES, np.nan, dtype=np.float64)
            if bars.shape[0] >= MINUTES:
                vols = np.asarray(bars[:MINUTES, 4], dtype=np.float64)
                takers = (np.asarray(market.taker_buy, dtype=np.float64)
                          if market.taker_buy is not None
                          else np.full(MINUTES, np.nan, dtype=np.float64))
                if takers.size < MINUTES:
                    pad = np.full(MINUTES, np.nan, dtype=np.float64)
                    pad[:takers.size] = takers
                    takers = pad
                with np.errstate(invalid='ignore'):
                    good = (valid_mask & np.isfinite(vols) & (vols >= 0.0)
                            & np.isfinite(takers[:MINUTES])
                            & (takers[:MINUTES] >= 0.0)
                            & (takers[:MINUTES] <= vols))
                flow_vol[good] = vols[good]
                flow_taker[good] = takers[:MINUTES][good]
            chunk_added = 0
            for k, hour in enumerate(HOURS_4H):
                m = hour * 60
                if m > chunk_added:
                    ring_pos = _ring_append(
                        ring_vol, ring_taker, ring_pos,
                        flow_vol[chunk_added:m], flow_taker[chunk_added:m])
                    chunk_added = m
                T_abs = day_start + m
                if m == 0:
                    close_val = prev_day_last_close
                else:
                    close_val = (float(bars[m - 1, 3])
                                 if valid_mask[m - 1] else None)
                schedule_closes[T_abs] = (float(close_val)
                                          if close_val is not None
                                          and math.isfinite(float(close_val))
                                          else None)
                if day >= p15_emit_start:
                    if use_p1 and hour in P1_HOURS:
                        emit_p1(T_abs)
                    if use_4h:
                        emit_4h(T_abs, day)
            if MINUTES > chunk_added:
                ring_pos = _ring_append(
                    ring_vol, ring_taker, ring_pos,
                    flow_vol[chunk_added:MINUTES],
                    flow_taker[chunk_added:MINUTES])
            prev_day_last_close = (float(bars[MINUTES - 1, 3])
                                   if valid_mask[MINUTES - 1] else None)

        # 6) Feed P6 daily close at day end.
        if p6_evaluated:
            p6_state.feed_close(_daily_close(bars))

        day += timedelta(days=1)

    if pending_outcomes:
        raise ValueError('unresolved outcome events at stage end')

    # ---- P1-P5 stats, neighbours, nulls
    for idea in p15_ideas:
        sched = 'p1' if idea == 'P1' else '4h'
        table = outcome_tables[(sched, PRIMARY_HOLD)]
        slots = slot_times[sched]
        primary_sides = signals_primary[idea]
        trades = admit_trades(
            idea, primary_sides, slots, PRIMARY_HOLD, table.status,
            table.gross_long, table.funding_known, table.funding_rate_bps,
            cost_bps=config.cost_bps, entry_prices=table.entry_price,
            exit_prices=table.exit_price)
        scored = [t for t in trades
                  if t['status'] == 'scored' and t['net_bps'] is not None]
        stats = summarize_trades(scored, draws=config.bootstrap_draws,
                                 seed=config.seed)
        timing = timing_null_for_idea(
            primary_sides, slots, PRIMARY_HOLD, table.status, table.gross_long,
            table.funding_known, table.funding_rate_bps,
            cost_bps=config.cost_bps, draws=config.timing_null_draws,
            seed=config.seed + 1, slots_per_day=SCHEDULES[sched]['slots_per_day'],
            min_days=10)
        idea_stats[idea] = stats
        idea_timing[idea] = timing
        idea_bootstrap_p[idea] = stats.get('bootstrap_p')
        for trade in trades:
            trades_rows.append(_trade_row(trade, stage, idea))
        # Coverage scored trades per month of decision date.
        for trade in scored:
            d = date.fromordinal(int(trade['decision_abs']) // MINUTES)
            _coverage_inc(coverage, idea, _month_label(d), 'trades_scored')
        # Per-year rows.
        months_years = list(range(stage_first.year, stage_last.year + 1))
        for year in months_years:
            subset = [t for t in scored
                      if date.fromordinal(int(t['entry_abs']) // MINUTES).year == year]
            ystats = summarize_trades(subset, draws=0, seed=config.seed)
            per_year_rows.append(_per_year_holder(idea, stage, ystats, year))
        # Four neighbours.
        variants = [
            ('h12', 'H=12h', primary_sides, 720),
            ('h48', 'H=48h', primary_sides, 2880),
            ('loose_thresholds', 'looser thresholds', signals_loose[idea], 1440),
            ('tight_thresholds', 'tighter thresholds', signals_tight[idea], 1440),
        ]
        positive_count = 0
        for variant_name, description, sides, hold in variants:
            vtable = outcome_tables[(sched, hold)]
            vtrades = admit_trades(
                idea, sides, slots, hold, vtable.status, vtable.gross_long,
                vtable.funding_known, vtable.funding_rate_bps,
                cost_bps=config.cost_bps, entry_prices=vtable.entry_price,
                exit_prices=vtable.exit_price)
            vscored = [t for t in vtrades
                       if t['status'] == 'scored' and t['net_bps'] is not None]
            vstats = summarize_trades(vscored, draws=0, seed=config.seed)
            positive = _positive(vstats.get('net_mean_bps'))
            if positive:
                positive_count += 1
            neighbours_rows.append({
                'stage': stage, 'idea': idea, 'name': IDEA_NAMES[idea],
                'variant': variant_name, 'description': description,
                'scored': vstats.get('scored_trades', 0),
                'long_trades': vstats.get('long_trades'),
                'short_trades': vstats.get('short_trades'),
                'net_mean_bps': vstats.get('net_mean_bps'),
                'timing_excess_mean_bps': None,
                'positive': bool(positive),
            })
        idea_positive_neighbours[idea] = positive_count
        null_rows.append(_null_row(stage, idea, timing, stats))

    # ---- P6 stats, neighbours, nulls
    if p6_evaluated:
        gross_f = p6_gross
        fund_f = p6_funding
        valid = p6_valid.copy()
        primary_exp = p6_exposures['primary']
        net_returns = p6_net_returns(
            primary_exp, gross_f, fund_f, cost_bps=P6_COST_BPS,
            valid_mask=valid)
        mean_excess, excess = p6_timing_excess(
            net_returns, primary_exp, gross_f, fund_f, valid_mask=valid)
        perf = p6_performance_stats(net_returns, primary_exp, valid)
        timing = p6_timing_null(
            primary_exp, gross_f, fund_f, valid, cost_bps=P6_COST_BPS,
            draws=config.timing_null_draws, seed=config.seed + 1,
            min_days=10)
        # Timing excess bootstrap (bps).
        excess_records = []
        for j in range(p6_n):
            if not valid[j] or excess[j] is None:
                continue
            d = stage_first + timedelta(days=j)
            excess_records.append(((d.year, d.month),
                                   float(excess[j]) * 10_000.0))
        boots = bootstrap_month_blocks(
            excess_records, draws=config.bootstrap_draws, seed=config.seed)
        stats = dict(perf)
        stats['scored_trades'] = int(perf['days'])
        stats['scored_days'] = int(perf['days'])
        stats['timing_excess_mean'] = mean_excess
        stats['timing_excess_mean_bps'] = (
            float(mean_excess * 10_000.0) if mean_excess is not None else None)
        stats['bootstrap_ci_low_bps'] = boots['ci_low']
        stats['bootstrap_ci_high_bps'] = boots['ci_high']
        stats['bootstrap_p'] = boots['p_share_le_zero']
        stats['bootstrap_draws'] = config.bootstrap_draws
        stats['bootstrap_seed'] = config.seed
        idea_stats['P6'] = stats
        idea_timing['P6'] = timing
        idea_bootstrap_p['P6'] = stats['bootstrap_p']
        # Trades.csv daily rows + scored coverage.
        for j in range(p6_n):
            d = stage_first + timedelta(days=j)
            e = float(primary_exp[j])
            prev_e = float(primary_exp[j - 1]) if j > 0 else 0.0
            cost_ret = (P6_COST_BPS / 10_000.0) * abs(e - prev_e)
            if valid[j]:
                gross_ret = float(gross_f[j])
                funding_ret = e * float(fund_f[j])
                net_ret = net_returns[j]
                excess_j = excess[j]
                ep = (float(p6_entry_price[j])
                      if math.isfinite(float(p6_entry_price[j])) else None)
                xp = (float(p6_exit_price[j])
                      if math.isfinite(float(p6_exit_price[j])) else None)
                trades_rows.append(_p6_daily_row(
                    stage, d, True, e, gross_ret, cost_ret, funding_ret,
                    net_ret, excess_j, entry_price=ep, exit_price=xp))
                _coverage_inc(coverage, 'P6', _month_label(d),
                              'trades_scored')
            else:
                ep = (float(p6_entry_price[j])
                      if math.isfinite(float(p6_entry_price[j])) else None)
                xp = (float(p6_exit_price[j])
                      if math.isfinite(float(p6_exit_price[j])) else None)
                trades_rows.append(_p6_daily_row(
                    stage, d, False, e, None, cost_ret, None, None, None,
                    entry_price=ep, exit_price=xp))
        # Per-year P6 rows.
        for year in range(stage_first.year, stage_last.year + 1):
            idxs = [j for j in range(p6_n)
                    if valid[j] and (stage_first + timedelta(days=j)).year == year]
            if idxs:
                net_year = [float(net_returns[j]) for j in idxs]
                mean_bps = float(np.mean(net_year) * 10_000.0)
                exp_year = float(np.mean([float(primary_exp[j]) for j in idxs]))
                bh = [float(gross_f[j]) - float(fund_f[j]) for j in idxs]
                excess_year = float(np.mean(
                    [net_year[k] - exp_year * bh[k]
                     for k in range(len(idxs))]) * 10_000.0)
                stats_year = {
                    'scored_trades': len(idxs),
                    'net_mean_bps': mean_bps,
                    'annualized_return': _annualized_from_returns(net_year),
                    'timing_excess_mean_bps': excess_year,
                }
            else:
                stats_year = {'scored_trades': 0}
            per_year_rows.append(_per_year_holder(
                'P6', stage, stats_year, year))
        # Four P6 neighbours.
        rebal_exp = np.asarray(
            apply_rebalance_threshold(primary_exp.tolist(), 0.10),
            dtype=np.float64)
        p6_variants = [
            ('vol_target_off', 'exposure = ensemble',
             p6_exposures['vol_off']),
            ('lookbacks_le90', 'lookbacks <= 90 only',
             p6_exposures['le90']),
            ('lookbacks_ge30', 'lookbacks >= 30 only',
             p6_exposures['ge30']),
            ('rebalance_ge_0.10', 'rebalance only when target change >= 0.10',
             rebal_exp),
        ]
        positive_count = 0
        for vname, desc, vexp in p6_variants:
            vnet = p6_net_returns(vexp, gross_f, fund_f,
                                  cost_bps=P6_COST_BPS, valid_mask=valid)
            vmean_excess, _ = p6_timing_excess(
                vnet, vexp, gross_f, fund_f, valid_mask=valid)
            vperf = p6_performance_stats(vnet, vexp, valid)
            positive = _positive(
                vmean_excess * 10_000.0 if vmean_excess is not None else None)
            if positive:
                positive_count += 1
            neighbours_rows.append({
                'stage': stage, 'idea': 'P6', 'name': IDEA_NAMES['P6'],
                'variant': vname, 'description': desc,
                'scored': vperf.get('days', 0),
                'long_trades': None, 'short_trades': None,
                'net_mean_bps': vperf.get('net_mean_bps'),
                'timing_excess_mean_bps': (
                    float(vmean_excess * 10_000.0)
                    if vmean_excess is not None else None),
                'positive': bool(positive),
            })
        idea_positive_neighbours['P6'] = positive_count
        null_rows.append(_null_row(stage, 'P6', timing, stats))

    # ---- gates assembly
    ideas_payload: dict[str, dict] = {}
    survivors: list[str] = []
    if stage == 'discovery':
        for idea in p15_ideas + (['P6'] if p6_evaluated else []):
            stats = idea_stats[idea]
            timing = idea_timing[idea]
            gate_payload = evaluate_discovery_idea_gates(
                idea, stats, timing.get('p_value'),
                idea_positive_neighbours.get(idea, 0))
            payload = {
                'name': IDEA_NAMES[idea],
                'stats': stats,
                'timing': timing,
                'bootstrap_p': idea_bootstrap_p.get(idea),
                'positive_neighbours': idea_positive_neighbours.get(idea, 0),
                'gates': gate_payload['gates'],
                'label': gate_payload['label'],
                'survivor': gate_payload['survivor'],
            }
            ideas_payload[idea] = payload
            if gate_payload['survivor']:
                survivors.append(idea)
        survivors = [idea for idea in IDEAS if idea in survivors]
        gates_payload = {
            'schema_version': 1,
            'stage': stage,
            'fingerprints': fingerprints,
            'config': _config_payload(config, stage),
            'ideas': ideas_payload,
            'survivors': survivors,
            'disclosure': (
                'Confirmation is not pristine: BTC prices 2021-2026 were '
                'already examined by earlier studies with other rules; only '
                'the positioning data is new. Discovery outcomes do not read '
                'prices after 2023-12-31 23:59 UTC.'
            ),
        }
    else:
        records: dict[str, dict] = {}
        for idea in p15_ideas + (['P6'] if p6_evaluated else []):
            records[idea] = {
                'stats': idea_stats[idea],
                'timing_p': idea_timing[idea].get('p_value'),
                'bootstrap_p': idea_bootstrap_p.get(idea),
                'positive_neighbours': idea_positive_neighbours.get(idea, 0),
            }
        conf = evaluate_confirmation_gates(records, alpha=0.05)
        for idea in p15_ideas + (['P6'] if p6_evaluated else []):
            result_idea = conf['ideas'][idea]
            ideas_payload[idea] = {
                'name': IDEA_NAMES[idea],
                'stats': idea_stats[idea],
                'timing': idea_timing[idea],
                'bootstrap_p': idea_bootstrap_p.get(idea),
                'positive_neighbours': idea_positive_neighbours.get(idea, 0),
                'gates': result_idea['gates'],
                'verdict': result_idea['verdict'],
                'timing_p_holm_reject': result_idea['timing_p_holm_reject'],
                'bootstrap_p_holm_reject':
                    result_idea['bootstrap_p_holm_reject'],
            }
        confirmed = [idea for idea in IDEAS
                     if idea in ideas_payload
                     and ideas_payload[idea]['verdict'] == 'CONFIRMED']
        gates_payload = {
            'schema_version': 1,
            'stage': stage,
            'fingerprints': fingerprints,
            'config': _config_payload(config, stage),
            'discovery_survivors': survivors_from_discovery,
            'ideas': ideas_payload,
            'confirmed': confirmed,
            'holm_alpha': conf['holm_alpha'],
            'holm_family_size': conf['holm_family_size'],
            'disclosure': (
                'Confirmation is not pristine: BTC prices 2024-2026 (and '
                '2021-2023) were already examined by earlier studies with '
                'other rules; only the positioning data is new. Only '
                'discovery survivors were evaluated; no parameter changes '
                'after results. Even CONFIRMED only warrants building a '
                'tradable version with a stop and a fresh Replay (S11).'
            ),
        }

    # ---- coverage rows
    coverage_rows: list[dict] = []
    for idea in p15_ideas + (['P6'] if p6_evaluated else []):
        for month in stage_months:
            bucket = coverage.get((idea, month), _empty_coverage())
            coverage_rows.append({
                'stage': stage, 'month': month, 'idea': idea,
                'decision_slots': bucket['decision_slots'],
                'feature_available': bucket['feature_available'],
                'threshold_ready': bucket['threshold_ready'],
                'signals': bucket['signals'],
                'trades_scored': bucket['trades_scored'],
            })
    coverage_rows.extend(_hourly_coverage_rows(
        spot_series, stage, 'spot_klines_1h', stage_first, stage_last))
    coverage_rows.extend(_hourly_coverage_rows(
        premium_series, stage, 'premium_index_1h', stage_first, stage_last))

    from .report import build_summary
    result = StudyResult(
        stage=stage, config=config, gates_payload=gates_payload,
        summary='', trades_rows=trades_rows, per_year_rows=per_year_rows,
        neighbours_rows=neighbours_rows, null_rows=null_rows,
        coverage_rows=coverage_rows)
    result.summary = build_summary(result)
    return result


def _config_payload(config: Config, stage: str) -> dict:
    return {
        'stage': stage,
        'bootstrap_draws': int(config.bootstrap_draws),
        'timing_null_draws': int(config.timing_null_draws),
        'seed': int(config.seed),
        'cost_bps': float(config.cost_bps),
        'report_costs': list(REPORT_COSTS),
        'p6_cost_bps': P6_COST_BPS,
        'primary_hold_minutes': PRIMARY_HOLD,
        'holds': list(HOLDS),
        'lookbacks': list(P6_LOOKBACKS),
        'stage_first': STAGES[stage][0].isoformat(),
        'stage_last': STAGES[stage][1].isoformat(),
    }
