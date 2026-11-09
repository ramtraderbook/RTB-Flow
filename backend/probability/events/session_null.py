"""Level-blind bootstrap paths for the session null study (study I).

The null walker draws whole real 5-minute bars of BTC from the same time of day
in earlier days. It knows nothing about the prior-day Value Area, so comparing
its outcome shares with study H shows what the levels add beyond volatility.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date

import numpy as np

from backend.probability.events.session_states import LOCATIONS, OUTCOMES

POOL_WINDOW_DAYS = 60
MIN_POOL_DAYS = 40
VOL_BARS = 144
VARIANTS = ('M1', 'M2', 'M3', 'M4')
SCALED = ('M2', 'M4')
DAY_REMAINDER = ('M3', 'M4')
# Placebo calibration of the default walker (docs/SESSION_NULL_BASELINE_REPORT.md): shifted fake levels,
# full 2020-01-01..2026-11-07 history; real-level results are read against these figures.
PLACEBO_REFERENCE = {
    'M4': {'report': 'docs/SESSION_NULL_BASELINE_REPORT.md', 'placebo_seeds': [1, 2],
           'abs_z_gt_1_96_share': [0.1207, 0.1452], 'abs_z_p95': 2.682},
}


def _rng(*parts):
    digest = hashlib.sha256(json.dumps(parts, separators=(',', ':')).encode()).digest()
    return np.random.default_rng(int.from_bytes(digest[:16], 'big'))


def placebo_levels(levels, day, seed):
    """Translate all three levels together, reproducibly for a UTC day."""
    val, vpoc, vah = levels
    if not all(np.isfinite((val, vpoc, vah))) or not (0 < val < vah and val <= vpoc <= vah):
        raise ValueError('invalid levels')
    rng = _rng('placebo-v1', seed, day)
    offset = rng.uniform(.5, 2.) * (vah - val) * rng.choice((-1, 1))
    return val + offset, vpoc + offset, vah + offset


def realized_volatility(log_returns):
    """Population standard deviation of the latest 144 five-minute returns."""
    values = np.asarray(log_returns, dtype=float)
    if values.ndim != 1 or len(values) < VOL_BARS or not np.isfinite(values[-VOL_BARS:]).all():
        return None
    return float(np.std(values[-VOL_BARS:]))


def log_bars(bars):
    """(288, 3) array of log close, high and low of each 5-minute bar relative to its open."""
    raw = np.array([(v['ohlcv_5m_open'], v['ohlcv_5m_close'], v['ohlcv_5m_high'], v['ohlcv_5m_low'])
                    for _, v in bars], dtype=float)
    return np.log(raw[:, 1:] / raw[:, :1])


def slot_volatilities(closes, previous_closes=None):
    """Realized volatility ending at each of the 288 bars; NaN where 144 returns are unavailable."""
    series = np.log(np.asarray(closes, dtype=float))
    offset = 0
    if previous_closes is not None:
        series = np.concatenate((np.log(np.asarray(previous_closes, dtype=float)), series))
        offset = len(previous_closes)
    returns = np.diff(series)
    out = np.full(len(closes), np.nan)
    if len(returns) >= VOL_BARS:
        windows = np.lib.stride_tricks.sliding_window_view(returns, VOL_BARS)
        vols = windows.std(axis=1)
        # vols[j] covers returns[j:j + 144], which end at series index j + 144.
        for slot in range(len(closes)):
            j = offset + slot - VOL_BARS
            if j >= 0:
                out[slot] = vols[j]
    return out


def evaluate_paths(closes, highs, lows, levels):
    """Share of paths meeting each H outcome; vectorized evaluate_outcomes."""
    val, vpoc, vah = levels
    above, below = closes > vah, closes < val
    where = {'above': above, 'inside': ~above & ~below, 'below': below}
    hits = {f'reach_{x}': where[x].any(axis=1) for x in LOCATIONS}
    hits['reach_vpoc'] = ((lows <= vpoc) & (vpoc <= highs)).any(axis=1)
    hits.update({f'close_{x}': where[x][:, -1] for x in LOCATIONS})
    k = closes.shape[0]
    return {outcome: int(hits[outcome].sum()) / k for outcome in OUTCOMES}


def simulate_null(pool, *, pool_dates, day, block, state, slot, start, levels,
                  variant='M1', k=200, seed=1, recent_vol=None, pool_vols=None):
    """Draw whole log-OHLC bars at each later slot from earlier complete days.

    The caller constructs the historical pool; its dates are asserted here so
    even a mistakenly assembled pool cannot silently introduce lookahead.
    Returns None when fewer than 40 pool days (or volatility inputs for M2) exist.
    """
    sample_day = date.fromisoformat(day)
    assert len(pool_dates) == len(pool)
    parsed_dates = [date.fromisoformat(d) for d in pool_dates]
    assert all(d < sample_day for d in parsed_dates)
    assert len(set(parsed_dates)) == len(parsed_dates)
    if len(pool) < MIN_POOL_DAYS:
        return None
    if len(pool) > POOL_WINDOW_DAYS or not 0 <= slot < 287 or k < 1 or variant not in VARIANTS:
        raise ValueError('invalid simulation parameters')
    pool = np.asarray(pool, dtype=float)
    if pool.shape != (len(pool_dates), 288, 3) or not np.isfinite(pool).all() or not np.isfinite(start) or start <= 0:
        raise ValueError('invalid bar pool')
    scale = 1.
    if variant in SCALED:
        vols = np.asarray(pool_vols, dtype=float) if pool_vols is not None else np.array([])
        if len(vols) != len(pool) or not np.isfinite(vols).all() or recent_vol is None or not np.isfinite(recent_vol):
            return None
        median = float(np.median(vols))
        if median <= 0 or recent_vol < 0:
            return None
        scale = float(recent_vol) / median
    steps = 287 - slot
    rng = _rng('session-null-v1', seed, day, block, state, variant)
    if variant in DAY_REMAINDER:
        # One real day's remainder per path, mirrored for half of the draws (up and down swapped).
        drawn = pool[rng.integers(len(pool), size=k), slot + 1:288].copy()
        mirror = rng.random(k) < .5
        drawn[mirror] = -drawn[mirror][:, :, [0, 2, 1]]
        drawn *= scale
    else:
        indices = rng.integers(len(pool), size=(k, steps))
        drawn = pool[indices, np.arange(slot + 1, 288)] * scale
    close_logs = np.cumsum(drawn[:, :, 0], axis=1)
    open_logs = np.concatenate((np.zeros((k, 1)), close_logs[:, :-1]), axis=1)
    closes = start * np.exp(close_logs)
    highs = start * np.exp(open_logs + drawn[:, :, 1])
    lows = start * np.exp(open_logs + drawn[:, :, 2])
    return evaluate_paths(closes, highs, lows, levels)
