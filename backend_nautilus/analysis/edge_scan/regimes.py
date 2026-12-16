"""Causal market-regime assignment for edge scan (S12)."""
from __future__ import annotations

import math

import numpy as np

from backend_nautilus.analysis.edge_scan.columns import window_indices
from backend_nautilus.analysis.edge_scan.models import ColumnarBars, RegimeAssignment

DAY_MS = 86_400_000
TREND_REGIMES = ("BULL", "BEAR", "RANGE")


def build_session_regime_assignment(columns: ColumnarBars) -> RegimeAssignment:
    """Assign sessions by UTC bar-close timestamp, with half-open intervals."""
    hours = (columns.timestamps % DAY_MS) // 3_600_000
    labels = np.select(
        [hours < 8, hours < 13, hours < 21],
        ["ASIA", "EUROPE", "US"], default="LATE",
    ).astype(object)
    return RegimeAssignment(mode="session", labels=labels, regimes=("ASIA", "EUROPE", "US", "LATE"))


def compute_trailing_return_bps(
    columns: ColumnarBars, lookback_days: float
) -> np.ndarray:
    """Causal trailing return over the previous *lookback_days* days of closes.

    For bar i uses only close[i] and the close at timestamp exactly
    ``timestamps[i] - lookback_days*86400000`` (no future bars). Bars without
    that exact lookback bar or with invalid prices return NaN (regime NONE).
    """
    if not isinstance(lookback_days, (int, float)) or not math.isfinite(lookback_days):
        raise ValueError("regime_lookback_days must be a finite number")
    if lookback_days <= 0.0:
        raise ValueError("regime_lookback_days must be > 0")
    n = len(columns)
    if n == 0:
        return np.empty(0, dtype=np.float64)
    lookback_ms = int(round(float(lookback_days) * DAY_MS))
    if lookback_ms <= 0:
        raise ValueError("regime_lookback_days is too small for millisecond timestamps")
    timestamps = columns.timestamps
    close = columns.close
    target = timestamps - lookback_ms
    j = np.searchsorted(timestamps, target)
    in_bounds = j < n
    j_clip = np.minimum(j, n - 1)
    ok = in_bounds & (timestamps[j_clip] == target)
    prev_close = close[j_clip]
    ok = ok & np.isfinite(close) & (close > 0.0)
    ok = ok & np.isfinite(prev_close) & (prev_close > 0.0)
    out = np.full(n, np.nan, dtype=np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        out[ok] = (close[ok] / prev_close[ok] - 1.0) * 10_000.0
    return out


def build_trend_regime_assignment(
    columns: ColumnarBars,
    *,
    design_from: str,
    design_to: str,
    lookback_days: float = 3.0,
) -> RegimeAssignment:
    """Classify bars by trailing return into BULL/BEAR/RANGE using design terciles.

    Thresholds are computed ONLY from valid trailing returns in the design
    window and are then frozen for every bar (including holdout).
    """
    n = len(columns)
    returns = compute_trailing_return_bps(columns, lookback_days)
    labels = np.full(n, None, dtype=object)
    design_idx = window_indices(columns, design_from, design_to)
    design_returns = returns[design_idx]
    design_returns = design_returns[np.isfinite(design_returns)]
    if design_returns.size == 0:
        return RegimeAssignment(
            mode="trend",
            labels=labels,
            regimes=(),
            thresholds=None,
            lookback_days=float(lookback_days),
        )
    q_low, q_high = np.quantile(design_returns, [1.0 / 3.0, 2.0 / 3.0])
    q_low = float(q_low)
    q_high = float(q_high)
    finite = np.isfinite(returns)
    bull = finite & (returns >= q_high)
    bear = finite & (returns <= q_low) & ~bull
    middle = finite & ~bull & ~bear
    labels[bull] = "BULL"
    labels[bear] = "BEAR"
    labels[middle] = "RANGE"
    return RegimeAssignment(
        mode="trend",
        labels=labels,
        regimes=TREND_REGIMES,
        thresholds=(q_low, q_high),
        lookback_days=float(lookback_days),
    )


def build_key_regime_assignment(
    columns: ColumnarBars, *, key: str
) -> RegimeAssignment:
    """Use an existing categorical/boolean registry key as the regime label."""
    kind = columns.key_kinds.get(key)
    if kind is None:
        raise ValueError(f"regime key {key!r} not found in registry columns")
    if kind == "numeric":
        raise ValueError(
            f"regime key {key!r} is numeric; --regime-key expects a categorical/boolean key"
        )
    n = len(columns)
    labels = np.full(n, None, dtype=object)
    if kind == "categorical":
        codes, categories = columns.categorical[key]
        for i, code in enumerate(codes.tolist()):
            if int(code) >= 0:
                labels[i] = categories[int(code)]
    else:
        codes = columns.boolean[key]
        for i, code in enumerate(codes.tolist()):
            if int(code) == 0:
                labels[i] = "false"
            elif int(code) == 1:
                labels[i] = "true"
    regimes = tuple(sorted({label for label in labels if label is not None}))
    return RegimeAssignment(
        mode="key",
        labels=labels,
        regimes=regimes,
        thresholds=None,
        lookback_days=None,
        key=key,
    )
