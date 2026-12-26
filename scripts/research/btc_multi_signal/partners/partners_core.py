"""Pure primitives for the V14 partner strategies study (PROTOCOL_V14_PARTNERS.md).

No LightGBM or scikit-learn imports (importable from the Nautilus test venv).
Reuses, unmodified, the frozen modules in ../{stress,improve,response,unseen,final}.
Formulas follow scripts/research/btc_multi_signal/partners/DECISIONS.md.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve().parent
for _p in (
    str(_HERE),
    str(_HERE.parent / "stress"),
    str(_HERE.parent / "drought"),
    str(_HERE.parent / "improve"),
    str(_HERE.parent / "response"),
    str(_HERE.parent / "unseen"),
    str(_HERE.parent / "final"),
    str(_HERE.parent / "management"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import evaluate as ev  # noqa: E402
import pipeline as pl  # noqa: E402
import improve_core as ic  # noqa: E402
import unseen_core as uc  # noqa: E402
import final_core as fc  # noqa: E402

AN_4H = 2190.0
AN_HOURLY = 8760.0
AN_DAILY = 365.0
COST_BPS = 6.5

# P1 (published rules read from Zarattini, Pagani, Barbon 2025; protocol sizing)
LOOKBACKS = (5, 10, 20, 30, 60, 90, 150, 250, 360)
DAILY_VOL_WINDOW = 30
DAILY_TARGET_VOL = 0.20
P1_SIZE_CAP = 1.0
REBAL_THRESHOLD = 0.20

# P2 / P5 hourly machinery
PERCENTILE_WINDOW_HOURS = 4320  # 180 days of hourly scores
PERCENTILE_MIN_OBS = 180
FORCED_EXIT_HOURS = 24
HOURLY_N_WINDOW = 1440
HOURLY_N_MIN = 168
ENTRIES = (0.80, 0.85, 0.90, 0.95)
EXITS = (0.40, 0.50, 0.60)
P2_HORIZONS = (1, 2, 4)
P2_PURGE = 5
P5_HORIZON = 8
P5_PURGE = 9

# P3 / P4
P3_WINDOW_HOURS = 720  # 30 days of hourly samples
P3_THRESHOLD = 2.0
P3_HOLD_HOURS = 4
P4_HOURS = (21, 22)

# P5 sideways flag
ER_LOOKBACK_HOURS = 240  # 10 days
SIDEWAYS_WINDOW_HOURS = 4320  # 180 days
SIDEWAYS_CUT = 1.0 / 3.0

# P6
P6_SIZE = 0.40
P6_ENTRY_BPS = 15.0
P6_EXIT_BPS = 15.0
P6_ROUND_TRIP_BPS = 30.0

# portfolio
SCALE_WINDOW_DAYS = 90
SCALE_RATIO = 0.5
SCALE_CAP = 2.0
EXPOSURE_CAP = 1.0
MARGIN_BUFFER = 0.20
MARGIN_RATE = 1.0

# G5
G5_DRAWS = 2000
G5_MIN_SHIFT_DAYS = 30
G5_SEED = 20261225

# Step windows
WINDOW_2018 = ("2018-02-01", "2019-12-29")
WINDOW_2021 = ("2021-01-01", "2024-01-01")
WINDOW_2024 = ("2024-01-01", "2026-12-15")
EXPECTED_2018 = {"annual": 20.68, "sharpe": 1.265, "drawdown": 11.32, "trades": 192}
EXPECTED_2021 = {"annual": 21.837, "sharpe": 1.469, "drawdown": 15.276, "trades": 171}
EXPECTED_2024 = {"annual": 19.3206, "sharpe": 1.3163, "drawdown": 26.2906,
                 "trades": 221, "stagnation_days": 564}

# re-exported order helpers (unmodified improve_core)
OrderViolation = ic.OrderViolation
write_selection = ic.write_selection
load_selection_checked = ic.load_selection_checked
run_after_selection = ic.run_after_selection


class ReproductionError(RuntimeError):
    """Reproduction outside the predeclared tolerance or mismatch."""


# ------------------------------------------------------------------ index helpers
def hourly_indices(t, start, stop):
    """Hourly decision indices in [start, stop) and the exclusive stop row."""
    t = pd.DatetimeIndex(t)
    i0 = int(np.argmax(t >= pd.Timestamp(start)))
    i1 = int(np.argmax(t >= pd.Timestamp(stop)))
    if i1 <= i0:
        raise ValueError("empty window")
    return np.arange(i0, i1, dtype=np.int64), i1


def day_indices(t, start, stop):
    """Hourly decisions in window restricted to `t.hour == 0` (daily close rows)."""
    t = pd.DatetimeIndex(t)
    idx, i1 = hourly_indices(t, start, stop)
    didx = idx[t[idx].hour.to_numpy() == 0]
    # next decision row after the last daily decision is the stop row (t >= stop)
    return didx, int(i1)


def hourly_grid_periods(z, t, start, stop):
    """Hourly window indices, nx, R, fu from the frozen helper (offset 1)."""
    idx, i1 = hourly_indices(t, start, stop)
    nx = np.r_[idx[1:], i1]
    R, fu = ev.period_returns_funding(z["o5"], z["F"], idx, nx, offset=1)
    return idx, nx, R, fu


def daily_grid_periods(z, t, start, stop):
    """Daily-close decision indices, next indices and frozen-helper R/fu."""
    didx, i1 = day_indices(t, start, stop)
    nx = np.r_[didx[1:], i1]
    R, fu = ev.period_returns_funding(z["o5"], z["F"], didx, nx, offset=1)
    return didx, nx, R, fu


def hourly_vol_scale(pc, window=720, ann=AN_HOURLY):
    """Frozen `pipeline.vol_scale` equivalent (hourly series, sqrt(8760))."""
    r1 = pd.Series(np.log(np.asarray(pc, dtype=float))).diff()
    return (r1.rolling(window).std() * math.sqrt(ann)).to_numpy(dtype=float)


# ------------------------------------------------------------------------ P1
def p1_lookback_position(daily_close, n):
    """One published Donchian lookback (long-only, mid-channel trailing stop)."""
    C = np.asarray(daily_close, dtype=float)
    D = len(C)
    n = int(n)
    pos = np.zeros(D, dtype=float)
    mid = np.full(D, np.nan, dtype=float)
    trail = np.nan
    prev = 0.0
    for j in range(D):
        if j < n - 1 or not np.isfinite(C[j]):
            pos[j] = 0.0
            prev = 0.0
            trail = np.nan
            continue
        win = C[j - n + 1:j + 1]
        if not np.all(np.isfinite(win)):
            pos[j] = 0.0
            prev = 0.0
            trail = np.nan
            continue
        up = float(win.max())
        down = float(win.min())
        m = 0.5 * (up + down)
        mid[j] = m
        if C[j] >= up:
            pos[j] = 1.0
            trail = m  # footnote 3: initial stop = midpoint at entry
        elif prev == 1.0 and np.isfinite(trail) and C[j] <= trail:
            pos[j] = 0.0
            trail = np.nan
        else:
            pos[j] = 1.0 if prev == 1.0 else 0.0
            if pos[j] == 1.0 and np.isfinite(trail):
                trail = max(trail, m)
        prev = pos[j]
    return pos, mid


def p1_signal_state(daily_close, lookbacks=LOOKBACKS):
    C = np.asarray(daily_close, dtype=float)
    cols = [p1_lookback_position(C, n)[0] for n in lookbacks]
    M = np.column_stack(cols) if cols else np.zeros((len(C), 0))
    frac = M.mean(axis=1) if M.size else np.zeros(len(C))
    return M, frac


def p1_vol(daily_close, window=DAILY_VOL_WINDOW):
    C = pd.Series(np.asarray(daily_close, dtype=float))
    r = np.log(C).diff()
    return (r.rolling(window).std() * math.sqrt(365.0)).to_numpy(dtype=float)


def p1_size_from_sigma(sigma, target_vol=DAILY_TARGET_VOL, cap=P1_SIZE_CAP):
    s = np.asarray(sigma, dtype=float)
    out = np.zeros_like(s, dtype=float)
    ok = np.isfinite(s) & (s > 0.0)
    with np.errstate(divide="ignore", invalid="ignore"):
        out[ok] = np.minimum(float(cap), float(target_vol) / s[ok])
    return out


def p1_apply_rebalance(target, states, threshold=REBAL_THRESHOLD):
    """20% threshold on volatility-driven changes; signal-state changes immediate."""
    tgt = np.nan_to_num(np.asarray(target, dtype=float), nan=0.0)
    st = np.asarray(states)
    if st.ndim == 1:
        st = st[:, None]
    D = len(tgt)
    w = np.zeros(D, dtype=float)
    cur = 0.0
    prev_state = np.zeros(st.shape[1], dtype=st.dtype)
    for j in range(D):
        state_changed = not np.array_equal(st[j], prev_state)
        if state_changed:
            cur = float(tgt[j])
        else:
            if cur > 0.0:
                if abs(float(tgt[j]) - cur) > float(threshold) * cur:
                    cur = float(tgt[j])
            else:
                if abs(float(tgt[j])) > 0.0:
                    cur = float(tgt[j])
        w[j] = cur
        prev_state = st[j]
    return w


def p1_weights(daily_close, lookbacks=LOOKBACKS, vol_window=DAILY_VOL_WINDOW,
               target_vol=DAILY_TARGET_VOL, threshold=REBAL_THRESHOLD):
    C = np.asarray(daily_close, dtype=float)
    M, frac = p1_signal_state(C, lookbacks)
    sigma = p1_vol(C, vol_window)
    size = p1_size_from_sigma(sigma, target_vol=target_vol)
    max_lb = max(lookbacks) if lookbacks else 1
    warm = np.zeros(len(C), dtype=bool)
    if len(C) >= max_lb:
        warm[max_lb - 1:] = True
    target = np.where(warm & np.isfinite(sigma), frac * size, 0.0)
    states = M.copy()
    states[~warm] = 0.0
    w = p1_apply_rebalance(target, states, threshold=threshold)
    w[~warm] = 0.0
    return w


# ------------------------------------------------------------------------ P3
def p3_signal_inputs(pc, window_hours=P3_WINDOW_HOURS):
    p = np.asarray(pc, dtype=float)
    n = len(p)
    r4 = np.full(n, np.nan, dtype=float)
    if n > 4:
        with np.errstate(divide="ignore", invalid="ignore"):
            cur = p[4:]
            prev = p[:-4]
            bad = (~np.isfinite(cur) | ~np.isfinite(prev) | (prev <= 0.0))
            val = cur / prev - 1.0
            r4[4:] = np.where(bad, np.nan, val)
    sigma = pd.Series(r4).rolling(int(window_hours)).std().to_numpy(dtype=float)
    return r4, sigma


def p3_positions_from_signal(r4, sigma, idx, hold=P3_HOLD_HOURS,
                             threshold=P3_THRESHOLD):
    r4 = np.asarray(r4, dtype=float)
    sg = np.asarray(sigma, dtype=float)
    idx = np.asarray(idx, dtype=np.int64)
    out = np.zeros(len(idx), dtype=float)
    remaining = 0
    side = 0.0
    for k, i in enumerate(idx):
        if remaining > 0:
            out[k] = side
            remaining -= 1
            continue
        if (np.isfinite(r4[i]) and np.isfinite(sg[i]) and sg[i] > 0.0
                and abs(r4[i]) > float(threshold) * sg[i]):
            side = -1.0 if r4[i] > 0.0 else 1.0
            out[k] = side
            remaining = int(hold) - 1
        else:
            out[k] = 0.0
            side = 0.0
    return out


def p3_position(pc, idx, window_hours=P3_WINDOW_HOURS, hold=P3_HOLD_HOURS,
                threshold=P3_THRESHOLD):
    r4, sigma = p3_signal_inputs(pc, window_hours=window_hours)
    return p3_positions_from_signal(r4, sigma, idx, hold=hold,
                                    threshold=threshold)


# ------------------------------------------------------------------------ P4
def p4_position(t):
    h = pd.DatetimeIndex(t).hour.to_numpy()
    return np.isin(h, np.asarray(P4_HOURS)).astype(float)


# ------------------------------------------------------------------------ P5
def efficiency_ratio(pc, lookback_hours=ER_LOOKBACK_HOURS):
    p = np.asarray(pc, dtype=float)
    n = len(p)
    er = np.full(n, np.nan, dtype=float)
    lb = int(lookback_hours)
    if lb < 1 or n <= lb:
        return er
    with np.errstate(divide="ignore", invalid="ignore"):
        lp = np.log(p)
    good = np.isfinite(lp)
    if not np.all(good):
        # segments with non-finite log prices stay missing
        pass
    abs_r = np.zeros(n, dtype=float)
    abs_r[1:] = np.abs(np.diff(lp))
    abs_r[~np.isfinite(abs_r)] = np.nan
    csum = np.r_[0.0, np.cumsum(np.nan_to_num(abs_r, nan=0.0))]
    nan_cum = np.r_[0, np.cumsum(~np.isfinite(abs_r).astype(np.int64))]
    for i in range(lb, n):
        if not np.isfinite(lp[i]) or not np.isfinite(lp[i - lb]):
            continue
        if nan_cum[i + 1] - nan_cum[i - lb + 1] > 0:
            continue
        den = csum[i + 1] - csum[i - lb + 1]
        num = abs(lp[i] - lp[i - lb])
        if np.isfinite(den) and den > 0.0 and np.isfinite(num):
            er[i] = num / den
    return er


def bottom_third_flags(er, window_hours=SIDEWAYS_WINDOW_HOURS, cut=SIDEWAYS_CUT):
    er = np.asarray(er, dtype=float)
    n = len(er)
    W = int(window_hours)
    out = np.zeros(n, dtype=bool)
    if W <= 0:
        return out
    fin = np.isfinite(er)
    fin_cum = np.r_[0, np.cumsum(fin.astype(np.int64))]
    for i in range(W, n):
        if not fin[i]:
            continue
        if fin_cum[i] - fin_cum[i - W] != W:
            continue
        prev = er[i - W:i]
        out[i] = bool(float(np.sum(prev < er[i])) / float(W) < float(cut))
    return out


def sideways_flag(pc, lookback_hours=ER_LOOKBACK_HOURS,
                  window_hours=SIDEWAYS_WINDOW_HOURS, cut=SIDEWAYS_CUT):
    er = efficiency_ratio(pc, lookback_hours=lookback_hours)
    return bottom_third_flags(er, window_hours=window_hours, cut=cut)


# -------------------------------------------------------------- P2 / P5 signals
def _n_scale_series(x, window=HOURLY_N_WINDOW, min_periods=HOURLY_N_MIN):
    s = x if isinstance(x, pd.Series) else pd.Series(x)
    return s / s.rolling(int(window), min_periods=int(min_periods)).std()


def combine_hourly_predictions(Q, horizons, n_seeds=5, window=HOURLY_N_WINDOW,
                               min_periods=HOURLY_N_MIN):
    """Mean of N(ridge_h) and N(mean_seeds(gbm_h)) over horizons (NaN propagates)."""
    comps = []
    for h in horizons:
        ridge = _n_scale_series(Q[f"ridge_{h}"].astype(float), window, min_periods)
        gcols = [f"gbm{s}_{h}" for s in range(int(n_seeds))]
        gmean = Q[gcols].astype(float).mean(axis=1)
        gbm = _n_scale_series(gmean, window, min_periods)
        comps.append(ridge.to_numpy(dtype=float))
        comps.append(gbm.to_numpy(dtype=float))
    if not comps:
        return pd.Series(np.nan, index=Q.index)
    sig = np.mean(np.stack(comps, axis=0), axis=0)
    return pd.Series(sig, index=Q.index)


def percentile_hourly(signal, window=PERCENTILE_WINDOW_HOURS,
                      min_obs=PERCENTILE_MIN_OBS):
    return ev.causal_percentile(np.asarray(signal, dtype=float),
                                window=int(window), min_obs=int(min_obs))


def hourly_rule_position(pct, av, entry, exit_, forced_exit_hours=FORCED_EXIT_HOURS,
                         allowed_mask=None):
    """One frozen threshold rule on hourly percentile with forced exit timer."""
    pct = np.asarray(pct, dtype=float)
    av = np.asarray(av, dtype=float)
    allow = (None if allowed_mask is None
             else np.asarray(allowed_mask, dtype=bool))
    n = len(pct)
    out = np.zeros(n, dtype=float)
    c = 0.0
    last_long = -10 ** 9
    last_short = -10 ** 9
    fe = int(forced_exit_hours)
    for i in range(n):
        if allow is not None and not bool(allow[i]):
            c = 0.0
            last_long = -10 ** 9
            last_short = -10 ** 9
            out[i] = 0.0
            continue
        u = pct[i]
        if np.isfinite(u):
            if u >= entry:
                last_long = i
            if u <= 1.0 - entry:
                last_short = i
            a = (min(1.0, 0.2 / av[i])
                 if (np.isfinite(av[i]) and av[i] > 0.0) else 0.0)
            if u >= entry and c <= 0.0:
                c = a
            elif u <= 1.0 - entry and c >= 0.0:
                c = -a
            elif ((c > 0.0 and u < exit_) or (c < 0.0 and u > 1.0 - exit_)):
                c = 0.0
        if c > 0.0 and (i - last_long) >= fe:
            c = 0.0
        elif c < 0.0 and (i - last_short) >= fe:
            c = 0.0
        out[i] = c
    return out


def hourly_twelve_rule_position(pct, av, forced_exit_hours=FORCED_EXIT_HOURS,
                                allowed_mask=None, entries=ENTRIES, exits=EXITS):
    cols = [hourly_rule_position(pct, av, e, x,
                                 forced_exit_hours=forced_exit_hours,
                                 allowed_mask=allowed_mask)
            for e in entries for x in exits]
    return np.mean(np.stack(cols, axis=0), axis=0)


def training_mask(ok, t, month_start, purge_hours):
    """Frozen train mask: ok & t <= m - purge & even row index."""
    t = pd.DatetimeIndex(t)
    ok = np.asarray(ok, dtype=bool)
    m = pd.Timestamp(month_start)
    return ok & (t <= m - pd.Timedelta(hours=int(purge_hours))) \
        & (np.arange(len(t)) % 2 == 0)


def forward_target(o5, vol, h):
    """Frozen target: log(ent.shift(-h)/ent)/(vol*sqrt(h)) clipped, ent=o5.shift(-1)."""
    o5 = pd.Series(np.asarray(o5, dtype=float))
    v = pd.Series(np.asarray(vol, dtype=float))
    ent = o5.shift(-1)
    with np.errstate(divide="ignore", invalid="ignore"):
        y = np.log(ent.shift(-int(h)) / ent) / (v * math.sqrt(float(h)))
    return y.clip(-5.0, 5.0).to_numpy(dtype=float)


# ------------------------------------------------------------------------- P6
def p6_unit_returns(spot_ret_bps, perp_ret_bps, fu_bps):
    """Per unit size: long spot + short perp + funding received by the short."""
    return (np.asarray(spot_ret_bps, dtype=float)
            - np.asarray(perp_ret_bps, dtype=float)
            + np.asarray(fu_bps, dtype=float))


def p6_net_from_unit(unit, size=P6_SIZE, entry_bps=P6_ENTRY_BPS,
                     exit_bps=P6_EXIT_BPS):
    x = float(size) * np.asarray(unit, dtype=float)
    n = len(x)
    if n == 0:
        return x
    x[0] -= float(entry_bps) * float(size)
    x[-1] -= float(exit_bps) * float(size)
    return x


def p6_net_series(spot_ret_bps, perp_ret_bps, fu_bps, size=P6_SIZE,
                  entry_bps=P6_ENTRY_BPS, exit_bps=P6_EXIT_BPS):
    unit = p6_unit_returns(spot_ret_bps, perp_ret_bps, fu_bps)
    return p6_net_from_unit(unit, size=size, entry_bps=entry_bps,
                            exit_bps=exit_bps)


def p6_hourly_unit(spot_close, perp_close, idx, nx, fu_bps):
    spot_close = np.asarray(spot_close, dtype=float)
    perp_close = np.asarray(perp_close, dtype=float)
    idx = np.asarray(idx, dtype=np.int64)
    nx = np.asarray(nx, dtype=np.int64)
    with np.errstate(divide="ignore", invalid="ignore"):
        rs = (spot_close[nx] / spot_close[idx] - 1.0) * 1e4
        rp = (perp_close[nx] / perp_close[idx] - 1.0) * 1e4
    return p6_unit_returns(rs, rp, fu_bps)


# ------------------------------------------------------- scaling / cap / margin
def trailing_vol_scale(v1_daily, partner_daily, window=SCALE_WINDOW_DAYS,
                       min_days=SCALE_WINDOW_DAYS, ratio=SCALE_RATIO,
                       cap=SCALE_CAP):
    """Scale per day from the strictly prior `window` daily results (past only)."""
    v1 = np.asarray(v1_daily, dtype=float)
    p = np.asarray(partner_daily, dtype=float)
    if len(v1) != len(p):
        raise ValueError("daily arrays must have equal length")
    n = len(v1)
    out = np.zeros(n, dtype=float)
    w = int(window)
    md = int(min_days)
    for d in range(n):
        if d == 0:
            continue
        a = v1[max(0, d - w):d]
        b = p[max(0, d - w):d]
        a = a[np.isfinite(a)]
        b = b[np.isfinite(b)]
        # both windows must be the same completed days; require finite counts >= md
        if len(a) < md or len(b) < md:
            continue
        if len(a) < min(w, d) or len(b) < min(w, d):
            continue
        s1 = float(np.std(a, ddof=1)) if len(a) > 1 else 0.0
        s2 = float(np.std(b, ddof=1)) if len(b) > 1 else 0.0
        if not (np.isfinite(s1) and np.isfinite(s2)) or s1 <= 0.0 or s2 <= 0.0:
            continue
        out[d] = float(np.clip(float(ratio) * s1 / s2, 0.0, float(cap)))
    return out


def apply_net_cap(v1_pos, partner_positions, cap=EXPOSURE_CAP):
    """Scale all partner exposures by one lambda so signed net exposure <= cap."""
    v1 = np.asarray(v1_pos, dtype=float)
    parts = [np.asarray(p, dtype=float) for p in partner_positions]
    n = len(v1)
    cap = float(cap)
    if not parts:
        return [], np.ones(n, dtype=float)
    psum = np.sum(np.stack(parts, axis=0), axis=0)
    net = v1 + psum
    lam = np.ones(n, dtype=float)
    mask = np.abs(net) > cap
    safe = mask & (np.abs(psum) > 1e-15)
    if safe.any():
        target = np.sign(net[safe]) * cap
        lam[safe] = np.clip((target - v1[safe]) / psum[safe], 0.0, 1.0)
    lam[mask & ~safe] = 0.0
    finals = [lam * p for p in parts]
    return finals, lam


def p6_margin_size(gross, max_size=P6_SIZE, buffer=MARGIN_BUFFER,
                   margin_rate=MARGIN_RATE):
    g = np.asarray(gross, dtype=float)
    mr = float(margin_rate)
    avail = (1.0 - float(buffer)) - mr * g
    s = avail / (1.0 + mr)
    return np.clip(s, 0.0, float(max_size))


def assemble_portfolio(x_v1_4h, u_v1_h, v_list, R_h, fu_h, p6_unit_h=None,
                       p6_eligible=False, cost_bps=COST_BPS,
                       p6_cost_mult=1.0, shift_hours=0, block=4):
    """Assemble the 4 h portfolio P&L from precomputed hourly components."""
    x_v1_4h = np.asarray(x_v1_4h, dtype=float)
    u_v1_h = np.asarray(u_v1_h, dtype=float)
    R_h = np.asarray(R_h, dtype=float)
    fu_h = np.asarray(fu_h, dtype=float)
    vs = [np.asarray(v, dtype=float) for v in v_list]
    if shift_hours:
        vs = [np.roll(v, int(shift_hours)) for v in vs]
    for v in vs:
        if len(v) != len(u_v1_h):
            raise ValueError("hourly exposures length mismatch")
    finals, lam = apply_net_cap(u_v1_h, vs, cap=EXPOSURE_CAP)
    hourly_add = np.zeros(len(u_v1_h), dtype=float)
    partner_nets = []
    for f in finals:
        cost = float(cost_bps) * np.abs(np.diff(f, prepend=0.0))
        net = f * (R_h - fu_h) - cost
        partner_nets.append(net)
        hourly_add += net
    s6 = np.zeros(len(u_v1_h), dtype=float)
    p6_net = np.zeros(len(u_v1_h), dtype=float)
    if p6_eligible and p6_unit_h is not None and len(u_v1_h):
        gross = np.abs(u_v1_h) + (np.sum(np.stack([np.abs(f) for f in finals], axis=0),
                                         axis=0) if finals else 0.0)
        s6 = p6_margin_size(gross)
        p6_net = s6 * np.asarray(p6_unit_h, dtype=float)
        p6_net[0] -= P6_ENTRY_BPS * float(p6_cost_mult) * s6[0]
        p6_net[-1] -= P6_EXIT_BPS * float(p6_cost_mult) * s6[-1]
        hourly_add += p6_net
    pnl4 = aggregate_blocks(x_v1_4h, hourly_add, block=block)
    return {
        "pnl4": pnl4,
        "lambda": lam,
        "final_partner_positions": finals,
        "partner_nets": partner_nets,
        "p6_size": s6,
        "p6_net": p6_net,
        "hourly_add": hourly_add,
    }


def aggregate_blocks(x_v1_4h, hourly_add, block=4):
    x = np.asarray(x_v1_4h, dtype=float)
    h = np.asarray(hourly_add, dtype=float)
    b = int(block)
    if len(h) != len(x) * b:
        raise ValueError(f"hourly length {len(h)} != {b} * {len(x)}")
    return x + h.reshape(len(x), b).sum(axis=1)


# --------------------------------------------------------------------- metrics
def daily_sums(x, t_dec):
    x = np.asarray(x, dtype=float)
    if len(x) == 0:
        return np.array([], dtype="datetime64[ns]"), np.array([], dtype=float)
    dates = pd.DatetimeIndex(pd.to_datetime(t_dec)).normalize().to_numpy()
    uniq, inv = np.unique(dates, return_inverse=True)
    sums = np.bincount(inv, weights=x, minlength=len(uniq)).astype(float)
    return uniq, sums


def daily_correlation(x_a, t_a, x_b, t_b):
    da, sa = daily_sums(x_a, t_a)
    db, sb = daily_sums(x_b, t_b)
    common, ia, ib = np.intersect1d(da, db, return_indices=True)
    if len(common) < 2:
        return float("nan")
    va, vb = sa[ia], sb[ib]
    if np.std(va) == 0.0 or np.std(vb) == 0.0:
        return float("nan")
    return float(np.corrcoef(va, vb)[0, 1])


def _stagnation_from_daily(daily):
    if len(daily) == 0:
        return 0
    cu = np.cumsum(np.asarray(daily, dtype=float))
    peak = np.maximum.accumulate(np.r_[0.0, cu])[1:]
    under = cu < peak - 1e-9
    mx = c = 0
    for u in under:
        c = c + 1 if bool(u) else 0
        if c > mx:
            mx = c
    return int(mx)


def stagnation_days(x, t_dec):
    _, d = daily_sums(x, t_dec)
    return _stagnation_from_daily(d)


def underwater_stats(x, t_dec):
    _, d = daily_sums(x, t_dec)
    d = np.asarray(d, dtype=float)
    if len(d) == 0:
        return {"avg_days": 0.0, "fraction_under_water": 0.0,
                "max_days": 0, "spells": 0}
    cu = np.cumsum(d)
    peak = np.maximum.accumulate(np.r_[0.0, cu])[1:]
    under = (cu < peak - 1e-9)
    runs = []
    c = 0
    for u in under:
        if bool(u):
            c += 1
        else:
            if c:
                runs.append(c)
            c = 0
    if c:
        runs.append(c)
    return {
        "avg_days": float(np.mean(runs)) if runs else 0.0,
        "fraction_under_water": float(under.mean()) if len(under) else 0.0,
        "max_days": int(max(runs)) if runs else 0,
        "spells": int(len(runs)),
    }


def metrics_on_grid(x, t_dec, ann):
    x = np.asarray(x, dtype=float)
    n = len(x)
    mean = float(np.mean(x)) if n else float("nan")
    sd = float(np.std(x)) if n else float("nan")
    annual = mean * float(ann) / 100.0
    sharpe = (mean / sd * math.sqrt(float(ann))) if sd > 0 else float("nan")
    cu = np.cumsum(x)
    peak = np.maximum.accumulate(np.r_[0.0, cu])[1:]
    dd = float((peak - cu).max() / 100.0) if n else float("nan")
    return {
        "annual": annual,
        "sharpe": sharpe,
        "drawdown": dd,
        "stagnation_days": stagnation_days(x, t_dec),
        "total": float(x.sum()) if n else 0.0,
        "n_periods": int(n),
    }


def trade_metrics(position, R, fu, t_dec, cost_bps=COST_BPS):
    import mgmt_core as mc  # local; pure module (management dir on sys.path)
    pos = np.asarray(position, dtype=float)
    recs = mc.trade_records(pos, pos, R, fu, t_dec, cost_bps=cost_bps)
    st = mc.trade_stats(recs)
    return {"trades": int(st["trades"]), "win_rate": float(st["win_rate"]),
            "profit_factor": st["profit_factor"]}


def drift_vol_match_stagnation(port_x, port_t, v1_x, v1_t):
    _, p = daily_sums(port_x, port_t)
    _, v = daily_sums(v1_x, v1_t)
    sp = float(np.std(p, ddof=1)) if len(p) > 1 else 0.0
    sv = float(np.std(v, ddof=1)) if len(v) > 1 else 0.0
    factor = (sv / sp) if (sp > 0.0 and np.isfinite(sv)) else float("nan")
    st_p = _stagnation_from_daily(p)
    scaled = p * factor if np.isfinite(factor) else p
    st_s = _stagnation_from_daily(scaled)
    return {
        "factor": float(factor),
        "stagnation_port": int(st_p),
        "stagnation_port_scaled": int(st_s),
        "stagnation_v1": int(_stagnation_from_daily(v)),
        "invariant": bool(st_p == st_s),
    }


def pair_daily_blend(x_a, t_a, x_b, t_b):
    da, sa = daily_sums(x_a, t_a)
    db, sb = daily_sums(x_b, t_b)
    common, ia, ib = np.intersect1d(da, db, return_indices=True)
    blend = 0.5 * sa[ia] + 0.5 * sb[ib]
    return common, blend


# ------------------------------------------------------ eligibility / gates
def directional_eligible(sharpe_2021, annual_2018, corr_2021):
    vals = (sharpe_2021, annual_2018, corr_2021)
    if any(v is None or not np.isfinite(float(v)) for v in vals):
        return False
    return bool(float(sharpe_2021) >= 0.5 and float(annual_2018) >= 0.0
                and float(corr_2021) <= 0.3)


def p6_eligible(annual_by_year):
    if not isinstance(annual_by_year, dict):
        return False
    for y in (2021, 2022, 2023):
        if y not in annual_by_year:
            return False
        v = annual_by_year[y]
        if v is None or not np.isfinite(float(v)) or float(v) <= 0.0:
            return False
    return True


def gate_g1(port_annual, v1_annual):
    return bool(np.isfinite(port_annual) and np.isfinite(v1_annual)
                and float(port_annual) >= float(v1_annual))


def gate_g2(port_sharpe, v1_sharpe):
    return bool(np.isfinite(port_sharpe) and np.isfinite(v1_sharpe)
                and float(port_sharpe) >= float(v1_sharpe) + 0.15)


def gate_g3(port_stag, v1_stag):
    return bool(np.isfinite(port_stag) and np.isfinite(v1_stag)
                and float(port_stag) <= 0.75 * float(v1_stag))


def gate_g4(port_dd, v1_dd):
    return bool(np.isfinite(port_dd) and np.isfinite(v1_dd)
                and float(port_dd) <= float(v1_dd))


def gate_g5_p(p):
    return bool(p is not None and np.isfinite(float(p)) and float(p) <= 0.05)


def gate_g5_p6(annual_by_year):
    if not isinstance(annual_by_year, dict):
        return False
    for y in (2024, 2025, 2026):
        if y not in annual_by_year:
            return False
        v = annual_by_year[y]
        if v is None or not np.isfinite(float(v)) or float(v) <= 0.0:
            return False
    return True


def gate_g6(port_h1, v1_h1, port_h2, v1_h2):
    for v in (port_h1, v1_h1, port_h2, v1_h2):
        if v is None or not np.isfinite(float(v)):
            return False
    return bool(float(port_h1) > float(v1_h1) and float(port_h2) > float(v1_h2))


def gate_g7(port_sharpe_doublecost, v1_sharpe):
    return bool(np.isfinite(port_sharpe_doublecost)
                and np.isfinite(v1_sharpe)
                and float(port_sharpe_doublecost) > float(v1_sharpe))


def verdict(any_eligible, gates):
    if not any_eligible:
        return "NO PARTNER FOUND"
    if gates is None:
        return "NOT CONFIRMED"
    g = {k: bool(gates.get(k, False))
         for k in ("G1", "G2", "G3", "G4", "G5", "G6", "G7")}
    if all(g.values()):
        return "IMPROVES"
    if g["G2"] and g["G3"] and g["G5"]:
        return "PROMISING"
    return "NOT CONFIRMED"


def check_reproduction(observed, expected, tol=0.02, expected_trades=None):
    for k, v in expected.items():
        if k == "trades" or k == "stagnation_days":
            continue
        if k not in observed:
            raise ReproductionError(f"missing metric {k}")
        diff = abs(float(observed[k]) - float(v))
        if not np.isfinite(diff) or diff > float(tol):
            raise ReproductionError(
                f"{k}: observed {observed[k]} vs expected {v} "
                f"(diff {diff} > tol {tol})")
    if "stagnation_days" in expected and "stagnation_days" in observed:
        if int(observed["stagnation_days"]) != int(expected["stagnation_days"]):
            raise ReproductionError(
                f"stagnation_days: {observed['stagnation_days']} != "
                f"{expected['stagnation_days']}")
    tr = expected_trades if expected_trades is not None else expected.get("trades")
    if tr is not None and "trades" in observed:
        if int(observed["trades"]) != int(tr):
            raise ReproductionError(
                f"trades: observed {observed['trades']} vs expected {tr}")
    return True
