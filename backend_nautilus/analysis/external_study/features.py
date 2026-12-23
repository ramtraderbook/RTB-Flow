"""Causal external-feature calculations (pure, synthetic-testable)."""
from __future__ import annotations

import math
from typing import Mapping, Sequence

import numpy as np

from .inputs import (
    DAY_MS, HOUR_MS, MINUTE_MS, QQQ_SESSION_MS, CmContract, QqqSeries,
    abs_minutes_to_ms,
)

WINDOW_DAYS = 180
REALIZED_RETURNS = 720
REALIZED_MIN_FRACTION = 0.95
DVOL_MAX_AGE_HOURS = 3
Q3_MIN_HOURS = 22
Q3_MIN_DAYS_TO_EXPIRY = 30
Q1_RECENT_MIN = 22
Q1_FULL_MIN = 150
Q4_WEEK_MS = 7 * DAY_MS
Q4_LAG_MS = DAY_MS


def _rows(series):
    return getattr(series, 'rows', series)


def _get(series, key):
    rows = _rows(series)
    value = rows.get(int(key))
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _has(series, key) -> bool:
    rows = _rows(series)
    return int(key) in rows


def _finite(value) -> bool:
    if value is None:
        return False
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number)


class HourlyRing:
    """Bounded ring of hourly perpetual closes keyed by UTC hour open ms."""

    def __init__(self, size: int = 1024):
        self.size = int(size)
        self.keys: list[int | None] = [None] * self.size
        self.values: list[float | None] = [None] * self.size

    def _idx(self, key_ms: int) -> int:
        return int(int(key_ms) // HOUR_MS) % self.size

    def set(self, key_ms: int, value: float | None) -> None:
        key = int(key_ms)
        idx = self._idx(key)
        self.keys[idx] = key
        if value is None:
            self.values[idx] = None
        else:
            number = float(value)
            self.values[idx] = (
                number if math.isfinite(number) and number > 0.0 else None)

    def get(self, key_ms: int) -> float | None:
        key = int(key_ms)
        idx = self._idx(key)
        if self.keys[idx] != key:
            return None
        return self.values[idx]

    def __contains__(self, key_ms: int) -> bool:
        key = int(key_ms)
        idx = self._idx(key)
        return self.keys[idx] == key


# ------------------------------------------------------------------ signals


def q1_signal(d, p10, p90) -> int:
    if not (_finite(d) and _finite(p10) and _finite(p90)):
        return 0
    value = float(d)
    long_ = value >= float(p90)
    short = value <= float(p10)
    if long_ and short:
        return 0
    if long_:
        return 1
    if short:
        return -1
    return 0


def q2_signal(v, p90) -> int:
    if not (_finite(v) and _finite(p90)):
        return 0
    return 1 if float(v) >= float(p90) else 0


def q3_signal(b, p10, p90) -> int:
    if not (_finite(b) and _finite(p10) and _finite(p90)):
        return 0
    value = float(b)
    short = value >= float(p90)
    long_ = value <= float(p10)
    if short and long_:
        return 0
    if short:
        return -1
    if long_:
        return 1
    return 0


def q4_signal(g, p20, p80) -> int:
    if not (_finite(g) and _finite(p20) and _finite(p80)):
        return 0
    value = float(g)
    long_ = value >= float(p80)
    short = value <= float(p20)
    if long_ and short:
        return 0
    if long_:
        return 1
    if short:
        return -1
    return 0


def q5_signal(r, p20, p80) -> int:
    return q4_signal(r, p20, p80)


# ------------------------------------------------------------------ features


def q1_d_value(coinbase, spot, T_abs: int) -> float | None:
    T_ms = abs_minutes_to_ms(int(T_abs))
    recent: list[float] = []
    full: list[float] = []
    for hours_back in range(1, 169):
        ts = T_ms - hours_back * HOUR_MS
        c = _get(coinbase, ts)
        s = _get(spot, ts)
        if c is None or s is None or c <= 0.0 or s <= 0.0:
            continue
        premium = c / s - 1.0
        if not math.isfinite(premium):
            continue
        if hours_back <= 24:
            recent.append(premium)
        full.append(premium)
    if len(recent) < Q1_RECENT_MIN or len(full) < Q1_FULL_MIN:
        return None
    value = float(np.mean(recent) - np.mean(full))
    return value if math.isfinite(value) else None


def _hour_ms(hour_index: int) -> int:
    return int(hour_index) * HOUR_MS


def q2_v_value(dvol, hourly, T_abs: int) -> float | None:
    T_ms = abs_minutes_to_ms(int(T_abs))
    t_idx = T_ms // HOUR_MS
    closes = []
    for n in range(t_idx - REALIZED_RETURNS - 1, t_idx):
        close = _get(hourly, _hour_ms(n))
        closes.append(close if close is not None and close > 0.0 else None)
    returns: list[float] = []
    for k in range(1, REALIZED_RETURNS + 1):
        prev = closes[k - 1]
        cur = closes[k]
        if prev is None or cur is None:
            continue
        r = math.log(cur / prev)
        if math.isfinite(r):
            returns.append(r)
    min_returns = math.ceil(REALIZED_MIN_FRACTION * REALIZED_RETURNS)
    if len(returns) < min_returns or len(returns) < 2:
        return None
    realized = float(np.std(np.asarray(returns, dtype=np.float64),
                            ddof=1) * math.sqrt(24.0 * 365.0) * 100.0)
    if not math.isfinite(realized):
        return None
    # Latest present DVOL row with ts in [T-4h, T-1h]; bar ts is its open,
    # so the close is known at ts+1h <= T and its age is <= 3h.
    dvol_close = None
    for n in range(t_idx - 1, t_idx - DVOL_MAX_AGE_HOURS - 2, -1):
        ts = _hour_ms(n)
        if not _has(dvol, ts):
            continue
        value = _get(dvol, ts)
        if value is None or value <= 0.0:
            return None  # latest present row invalid: do not skip older
        dvol_close = value
        break
    if dvol_close is None:
        return None
    v = float(dvol_close - realized)
    return v if math.isfinite(v) else None


def q3_b_value(perp, contracts: Sequence[CmContract],
               T_abs: int) -> float | None:
    T_ms = abs_minutes_to_ms(int(T_abs))
    eligible = [
        contract for contract in contracts
        if int(contract.expiry_ms) - T_ms >= Q3_MIN_DAYS_TO_EXPIRY * DAY_MS
    ]
    if not eligible:
        return None
    chosen = min(eligible, key=lambda c: (int(c.expiry_ms), str(c.symbol)))
    values: list[float] = []
    for hours_back in range(1, 25):
        ts = abs_minutes_to_ms(int(T_abs) - hours_back * 60)
        q = _get(chosen.rows, ts)
        p = _get(perp, ts)
        if q is None or p is None or q <= 0.0 or p <= 0.0:
            continue
        days = (int(chosen.expiry_ms) - ts) / float(DAY_MS)
        if not (math.isfinite(days) and days > 0.0):
            continue
        basis = (q / p - 1.0) * 365.0 / days
        if math.isfinite(basis):
            values.append(float(basis))
    if len(values) < Q3_MIN_HOURS:
        return None
    value = float(np.mean(values))
    return value if math.isfinite(value) else None


def q4_g_value(supply, T_abs: int) -> float | None:
    T_ms = abs_minutes_to_ms(int(T_abs))
    cutoff = T_ms - Q4_LAG_MS
    rows = _rows(supply)
    latest = None
    for key in rows:
        stamp = int(key)
        if stamp <= cutoff and (latest is None or stamp > latest):
            latest = stamp
    if latest is None:
        return None
    current = _get(supply, latest)
    if current is None or current <= 0.0:
        return None
    prev_ts = latest - Q4_WEEK_MS
    if not _has(supply, prev_ts):
        return None
    previous = _get(supply, prev_ts)
    if previous is None or previous <= 0.0:
        return None
    value = float((current / previous - 1.0) * 100.0)
    return value if math.isfinite(value) else None


def q5_feature_at(sessions: QqqSeries, returns_by_date: Mapping,
                  day, T_abs: int) -> tuple[bool, float | None]:
    T_ms = abs_minutes_to_ms(int(T_abs))
    session = sessions.by_date.get(day)
    if session is None or int(session.close_ms) > T_ms:
        return False, None
    value = returns_by_date.get(day)
    if value is None:
        return True, None
    number = float(value)
    return True, (number if math.isfinite(number) else None)


def q5_threshold_from_history(history: Sequence[tuple[int, float | None]],
                              now_abs: int,
                              levels: Sequence[float]) -> dict | None:
    lower = int(now_abs) - WINDOW_DAYS * 1440
    now = int(now_abs)
    expected = 0
    values: list[float] = []
    for stamp, value in history:
        stamp_i = int(stamp)
        if stamp_i < lower or stamp_i >= now:
            continue
        expected += 1
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            values.append(number)
    if expected <= 0 or len(values) < math.ceil(0.8 * expected):
        return None
    quantiles = np.percentile(np.asarray(values, dtype=np.float64),
                              [float(level) for level in levels])
    return {level: float(q) for level, q in zip(levels,
                                                np.atleast_1d(quantiles))}
