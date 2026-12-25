"""Pure evaluation primitives for the V5 stress test.

No LightGBM or scikit-learn imports: this module is importable from the Nautilus test
venv. Formulas mirror the frozen reference (`evalu.py`, `v3eval.py`, `v4avg.py`).
"""

import numpy as np
import pandas as pd

AN = 2190.0  # 4-hour periods per year (365 * 24 / 4), as in evalu.py


def period_returns_funding(o5, F, idx, nx, offset=1):
    """Return per-decision BTC return (bps) and funding (bps) for an execution offset.

    offset=1 is the frozen execution 5 minutes after the decision hour; offset=2 and
    offset=5 are 1 h and 4 h late. Both entry/exit and the funding hour range shift by
    the same offset.
    """
    idx = np.asarray(idx, dtype=int)
    nx = np.asarray(nx, dtype=int)
    o5 = np.asarray(o5, dtype=float)
    F = np.asarray(F, dtype=float)
    ent = o5[idx + offset]
    ex = o5[nx + offset]
    R = (ex / ent - 1.0) * 1e4
    cf = np.concatenate([[0.0], np.cumsum(F)])
    fu = cf[nx + offset + 1] - cf[idx + offset + 1]
    return R, fu


def pnl_series(position, R, fu, cost_bps=6.5):
    """Net per-decision result: p*R - p*funding - cost*|change of position|."""
    p = np.asarray(position, dtype=float)
    R = np.asarray(R, dtype=float)
    fu = np.asarray(fu, dtype=float)
    return p * R - p * fu - cost_bps * np.abs(np.diff(p, prepend=0.0))


def stats(x, ann=AN):
    """Simple annualized return (%), annualized Sharpe and max drawdown (%) as in evalu.py."""
    x = np.asarray(x, dtype=float)
    mean = x.mean()
    sd = x.std()
    annual = mean * ann / 100.0
    sharpe = mean / sd * np.sqrt(ann) if sd > 0 else float("nan")
    cu = np.cumsum(x)
    peak = np.maximum.accumulate(np.r_[0.0, cu])[1:]
    dd = (peak - cu).max() / 100.0
    return annual, sharpe, dd


def episode_slices(position):
    """Maximal runs of consecutive decisions with the same sign (zero is its own sign)."""
    p = np.asarray(position, dtype=float)
    s = np.sign(p)
    change = np.r_[0, np.flatnonzero(np.diff(s) != 0) + 1, len(s)]
    return [(int(change[j]), int(change[j + 1])) for j in range(len(change) - 1)]


def episode_totals(x, position):
    x = np.asarray(x, dtype=float)
    sl = episode_slices(position)
    return sl, np.array([x[a:b].sum() for a, b in sl])


def remove_episodes(x, position, n_best=5, n_worst=0):
    """Zero the per-decision pnl of the n_best best and n_worst worst episodes."""
    x = np.asarray(x, dtype=float)
    out = x.copy()
    sl, totals = episode_totals(x, position)
    order = np.argsort(totals, kind="stable")
    chosen = []
    if n_best > 0:
        chosen.extend(int(j) for j in order[::-1][:n_best])
    if n_worst > 0:
        rest = [int(j) for j in order if int(j) not in set(chosen)]
        chosen.extend(rest[:n_worst])
    for j in chosen:
        a, b = sl[j]
        out[a:b] = 0.0
    return out


def market_state_labels(close, idx, lookback=1440, up=0.15, down=-0.15):
    """Past-60-day return at each decision, using only prices known at that decision."""
    close = np.asarray(close, dtype=float)
    idx = np.asarray(idx, dtype=int)
    r = close[idx] / close[idx - lookback] - 1.0
    labels = np.where(r > up, "up", np.where(r < down, "down", "sideways"))
    return labels, r


def causal_percentile(values, window=1080, min_obs=180):
    """Percentile of each value against the previous `window` values only (strict <)."""
    v = np.asarray(values, dtype=float)
    out = np.full(len(v), np.nan)
    for i in range(len(v)):
        if not np.isfinite(v[i]):
            continue
        w = v[max(0, i - window):i]
        w = w[np.isfinite(w)]
        if len(w) >= min_obs:
            out[i] = (w < v[i]).mean()
    return out


def rule_position(pc, av, entry, exit_):
    """One threshold rule, exactly as v4avg.py `ps`."""
    pc = np.asarray(pc, dtype=float)
    av = np.asarray(av, dtype=float)
    q = np.zeros(len(pc))
    c = 0.0
    for i, u in enumerate(pc):
        if np.isfinite(u):
            a = min(1.0, 0.2 / av[i])
            if u >= entry and c <= 0:
                c = a
            elif u <= 1.0 - entry and c >= 0:
                c = -a
            elif (c > 0 and u < exit_) or (c < 0 and u > 1.0 - exit_):
                c = 0.0
        q[i] = c
    return q


def twelve_rule_position(pc, av, entries=(0.8, 0.85, 0.9, 0.95), exits=(0.4, 0.5, 0.6)):
    """Mean of the 12 fixed threshold rules (frozen position rule)."""
    return np.mean([rule_position(pc, av, e, x) for e in entries for x in exits], axis=0)


def n_scale(series, window=1440, min_periods=168):
    """Prediction scaling N(x) = x / rolling(window).std(), min_periods=168."""
    s = pd.Series(series) if not isinstance(series, pd.Series) else series
    return s / s.rolling(window, min_periods=min_periods).std()


def daily_sums(values, dates):
    """Sum per-period values by date, in chronological order."""
    values = np.asarray(values, dtype=float)
    dates = np.asarray(dates)
    uniq, inv = np.unique(dates, return_inverse=True)
    sums = np.bincount(inv, weights=values, minlength=len(uniq)).astype(float)
    return sums, uniq


def newey_west_alpha(y, x, lags=10):
    """OLS y = alpha + beta*x, Newey-West (Bartlett, `lags`) small-sample corrected.

    Returns (alpha, se_alpha, t_alpha, beta).
    """
    y = np.asarray(y, dtype=float)
    x = np.asarray(x, dtype=float)
    T = len(y)
    X = np.column_stack([np.ones(T), x])
    xtx_inv = np.linalg.inv(X.T @ X)
    beta = xtx_inv @ (X.T @ y)
    e = y - X @ beta
    u = X * e[:, None]
    meat = u.T @ u
    for l in range(1, lags + 1):
        w = 1.0 - l / (lags + 1.0)
        g = u[l:].T @ u[:-l]
        meat = meat + w * (g + g.T)
    cov = xtx_inv @ meat @ xtx_inv * (T / (T - 2.0))
    alpha = float(beta[0])
    se = float(np.sqrt(cov[0, 0])) if cov[0, 0] > 0 else float("nan")
    t = alpha / se if se > 0 else float("nan")
    return alpha, se, t, float(beta[1])


def drawdown_pct(x):
    """Max drawdown (%) of a cumulative periodic return series (bps units)."""
    x = np.asarray(x, dtype=float)
    cu = np.cumsum(x)
    peak = np.maximum.accumulate(np.r_[0.0, cu])[1:]
    return float((peak - cu).max() / 100.0)
