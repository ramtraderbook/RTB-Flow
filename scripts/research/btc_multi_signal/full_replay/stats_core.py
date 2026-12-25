"""Pure statistics primitives for the full-history multi-signal replay.

All returns are in percent of the fixed 100,000 USDT notional (additive) unless
the function name or docstring says otherwise. No I/O is done here.
"""
from __future__ import annotations

import math
from typing import Any, Iterable

import numpy as np

AN_PERIODS = 2190.0  # 4h periods per year (365 * 24 / 4), same as frozen research


def max_drawdown_pct(returns_pct: Iterable[float]) -> float:
    """Max peak-to-trough of the additive cumulative return curve, in % units."""
    r = np.asarray(list(returns_pct), dtype=float)
    if len(r) == 0:
        return 0.0
    cu = np.cumsum(r)
    peak = np.maximum.accumulate(np.r_[0.0, cu])[1:]
    return float(np.max(peak - cu))


def annual_return_simple_pct(returns_pct: Iterable[float], ann: float = AN_PERIODS) -> float:
    """Simple annualized return: mean(per-period return %) * periods_per_year."""
    r = np.asarray(list(returns_pct), dtype=float)
    if len(r) == 0:
        return 0.0
    return float(r.mean() * ann)


def compounded_total_pct(returns_pct: Iterable[float]) -> float:
    """Total compounded return if each period return is reinvested, in % units."""
    r = np.asarray(list(returns_pct), dtype=float)
    if len(r) == 0:
        return 0.0
    factor = float(np.prod(1.0 + r / 100.0))
    return float((factor - 1.0) * 100.0)


def compounded_annual_pct(
    returns_pct: Iterable[float], periods_per_year: float = AN_PERIODS
) -> float | None:
    """Compound annualized return from per-period returns, in % units."""
    r = np.asarray(list(returns_pct), dtype=float)
    if len(r) == 0:
        return None
    factor = float(np.prod(1.0 + r / 100.0))
    if factor <= 0.0:
        return None
    years = len(r) / float(periods_per_year)
    if years <= 0.0:
        return None
    return float((factor ** (1.0 / years) - 1.0) * 100.0)


def sharpe_ratio(returns_pct: Iterable[float], ann: float = AN_PERIODS) -> float | None:
    """Annualized Sharpe with population std, same convention as research metrics."""
    r = np.asarray(list(returns_pct), dtype=float)
    if len(r) == 0:
        return None
    sd = float(r.std())
    if sd <= 0.0 or not math.isfinite(sd):
        return None
    return float(r.mean() / sd * math.sqrt(float(ann)))


def sortino_ratio(
    daily_returns_pct: Iterable[float], periods_per_year: float = 365.0
) -> float | None:
    """Annualized Sortino from daily returns: mean*sqrt(PP)/sqrt(mean(min(r,0)^2))."""
    r = np.asarray(list(daily_returns_pct), dtype=float)
    if len(r) == 0:
        return None
    downside = float(np.sqrt(np.mean(np.minimum(r, 0.0) ** 2)))
    if downside <= 0.0 or not math.isfinite(downside):
        return None
    return float(r.mean() * math.sqrt(float(periods_per_year)) / downside)


def longest_drawdown_span(
    dates: Iterable[str], cumulative_pct: Iterable[float]
) -> dict[str, Any]:
    """Longest consecutive run of days strictly below the prior high-water mark.

    ``cumulative_pct`` is the additive cumulative return in % units. Day 0 is
    compared with the initial high-water mark of 0.0.
    """
    ds = [str(d) for d in dates]
    cu = np.asarray(list(cumulative_pct), dtype=float)
    if len(ds) == 0 or len(cu) != len(ds):
        return {"days": 0, "start": None, "end": None, "open": False}
    peak = 0.0
    best_days = 0
    best_start = None
    best_end = None
    cur_days = 0
    cur_start = None
    last_under = False
    for i, (d, value) in enumerate(zip(ds, cu)):
        peak = max(peak, float(value))
        under = float(value) < peak - 1e-9
        last_under = under
        if under:
            if cur_days == 0:
                cur_start = d
            cur_days += 1
            if cur_days > best_days:
                best_days = cur_days
                best_start = cur_start
                best_end = d
        else:
            cur_days = 0
            cur_start = None
    return {
        "days": int(best_days),
        "start": best_start,
        "end": best_end,
        "open": bool(last_under),
    }


def _side_summary(trades: list[dict[str, Any]]) -> dict[str, Any]:
    pnls = [float(t["pnl_pct"]) for t in trades]
    wins = [p for p in pnls if p > 0.0]
    losses = [p for p in pnls if p <= 0.0]
    dur = [float(t["duration_h"]) for t in trades]
    gross_loss = -sum(losses)
    return {
        "trades": len(pnls),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": (100.0 * len(wins) / len(pnls)) if pnls else None,
        "profit_factor": (sum(wins) / gross_loss) if gross_loss > 0.0 else None,
        "avg_win_pct": float(np.mean(wins)) if wins else None,
        "avg_loss_pct": float(np.mean(losses)) if losses else None,
        "best_trade_pct": max(pnls) if pnls else None,
        "worst_trade_pct": min(pnls) if pnls else None,
        "avg_duration_h": float(np.mean(dur)) if dur else None,
        "median_duration_h": float(np.median(dur)) if dur else None,
    }


def summarize_trades(trades: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Summarize trade episodes (pnl_pct, duration_h, side='long'|'short')."""
    rows = list(trades)
    pnls = [float(t["pnl_pct"]) for t in rows]
    wins = [p for p in pnls if p > 0.0]
    losses = [p for p in pnls if p <= 0.0]
    dur = [float(t["duration_h"]) for t in rows]
    gross_loss = -sum(losses)
    streak = 0
    longest_streak = 0
    for p in pnls:
        if p <= 0.0:
            streak += 1
            longest_streak = max(longest_streak, streak)
        else:
            streak = 0
    out: dict[str, Any] = {
        "trades": len(rows),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": (100.0 * len(wins) / len(rows)) if rows else None,
        "profit_factor": (sum(wins) / gross_loss) if gross_loss > 0.0 else None,
        "avg_win_pct": float(np.mean(wins)) if wins else None,
        "avg_loss_pct": float(np.mean(losses)) if losses else None,
        "best_trade_pct": max(pnls) if pnls else None,
        "worst_trade_pct": min(pnls) if pnls else None,
        "longest_losing_streak": int(longest_streak),
        "avg_duration_h": float(np.mean(dur)) if dur else None,
        "median_duration_h": float(np.median(dur)) if dur else None,
    }
    long_rows = [t for t in rows if t.get("side") == "long"]
    short_rows = [t for t in rows if t.get("side") == "short"]
    out["long"] = _side_summary(long_rows)
    out["short"] = _side_summary(short_rows)
    return out


def allocate_period_components(
    *,
    q_old: float,
    q_new: float,
    p0: float,
    vwap: float | None,
    p1: float,
    fee_usdt: float,
    funding_usdt: float,
) -> dict[str, float]:
    """Split one 4h period's PnL/fee/funding between the closing and opening trade.

    For a period with a fill at ``vwap`` the exact mark-to-market decomposition is
    ``q_old * (vwap - p0)`` (tail of the trade held entering the period) plus
    ``q_new * (p1 - vwap)`` (head of the trade held after the fill). A fee on a
    direct sign flip is split pro rata between closed and opened quantity. Without
    a fill the whole period belongs to the current trade.
    """
    eps = 1e-12
    delta = q_new - q_old
    if vwap is None or abs(delta) <= eps:
        gross = q_new * (p1 - p0)
        return {
            "old_gross": float(gross),
            "new_gross": 0.0,
            "old_fee": float(fee_usdt),
            "new_fee": 0.0,
            "old_funding": float(funding_usdt),
            "new_funding": 0.0,
        }
    old_gross = q_old * (vwap - p0)
    new_gross = q_new * (p1 - vwap)
    if q_old * q_new < 0.0:
        denom = abs(q_old) + abs(q_new)
        old_fee = fee_usdt * (abs(q_old) / denom) if denom > 0 else 0.0
        new_fee = fee_usdt - old_fee
    elif q_old == 0.0:
        old_fee = 0.0
        new_fee = float(fee_usdt)
    else:
        # Same sign continuation or close to flat: belongs to the old trade.
        old_fee = float(fee_usdt)
        new_fee = 0.0
    # Funding is charged on the position held during the period (after the fill).
    if abs(q_new) > eps:
        old_funding = 0.0
        new_funding = float(funding_usdt)
    else:
        old_funding = float(funding_usdt)
        new_funding = 0.0
    return {
        "old_gross": float(old_gross),
        "new_gross": float(new_gross),
        "old_fee": float(old_fee),
        "new_fee": float(new_fee),
        "old_funding": float(old_funding),
        "new_funding": float(new_funding),
    }
