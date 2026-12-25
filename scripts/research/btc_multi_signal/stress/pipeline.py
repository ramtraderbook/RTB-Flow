"""Signal, position and window pipeline (pure numpy/pandas), matching v3eval/v4avg."""

import numpy as np
import pandas as pd

import evaluate as ev


def decision_indices(t, start, stop):
    """Frozen 4 h decision indices in [start, stop), as in evalu.py/v3eval.py."""
    i0 = int(np.argmax(t >= start))
    i1 = int(np.argmax(t >= stop))
    idx = np.arange(i0, i1)
    idx = idx[t[idx].hour % 4 == 0]
    return idx, i1


def signal_v3(Q, prefix):
    """Mean of the 6 N()-standardized predictions, as v3eval.sig."""
    def N(x):
        return x / x.rolling(1440, min_periods=168).std()

    out = []
    for h in (8, 24, 72):
        a = N(Q[f"{prefix}|{h}|ridge"])
        b = N(Q[[f"{prefix}|{h}|gbm{s}" for s in range(5)]].mean(axis=1))
        out += [a, b]
    return np.mean([o.to_numpy() for o in out], axis=0)


def signal_real(Q, prefix="all"):
    """Same construction for pred_real.parquet (single gbm seed per target)."""
    def N(x):
        return x / x.rolling(1440, min_periods=168).std()

    out = []
    for h in (8, 24, 72):
        out.append(N(Q[f"{prefix}_{h}_ridge"]))
        out.append(N(Q[f"{prefix}_{h}_gbm"]))
    return np.mean([o.to_numpy() for o in out], axis=0)


def vol_scale(z):
    """30-day annualized volatility av[i] used for position sizing (evalu.py)."""
    r1 = pd.Series(np.log(z["pc"])).diff()
    return (r1.rolling(720).std() * np.sqrt(8760)).to_numpy()


def percentile_at_decisions(signal_full, t, idx, window=1080, min_obs=180):
    """Causal percentile over the full 4 h decision grid, reindexed onto `idx`."""
    n = len(t)
    k4 = np.arange(n)[t.hour % 4 == 0]
    v = np.asarray(signal_full, dtype=float)[k4]
    pc_full = ev.causal_percentile(v, window=window, min_obs=min_obs)
    return pd.Series(pc_full, index=k4).reindex(idx).to_numpy()


def evaluate_signal(signal_full, z, t, idx, i1, window=1080, cost_bps=6.5, offset=1,
                    av_full=None):
    """Run the frozen 12-rule rule and per-decision pnl for a signal."""
    pc = percentile_at_decisions(signal_full, t, idx, window=window)
    if av_full is None:
        av_full = vol_scale(z)
    av = av_full[idx]
    position = ev.twelve_rule_position(pc, av)
    nx = np.r_[idx[1:], i1]
    R, fu = ev.period_returns_funding(z["o5"], z["F"], idx, nx, offset=offset)
    x = ev.pnl_series(position, R, fu, cost_bps=cost_bps)
    return dict(idx=idx, nx=nx, pc=pc, position=position, R=R, fu=fu, pnl=x)
