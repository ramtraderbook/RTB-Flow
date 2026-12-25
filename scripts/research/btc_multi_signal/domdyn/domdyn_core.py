"""Pure causal primitives for the V11 DOM-dynamics study.

No LightGBM or scikit-learn imports. Reuses (without modifying) the frozen V5/V7/V8
modules in ../stress, ../improve and ../response.
"""

from __future__ import annotations

from pathlib import Path
import sys

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve().parent
for _p in (str(_HERE.parent / "improve"), str(_HERE.parent / "stress"),
           str(_HERE.parent / "response")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import improve_core as ic  # noqa: E402
import response_core as rc  # noqa: E402

T0_MS = 1577836800000  # 2020-01-01 00:00:00 UTC, as in data.py
BIN_MS = 300_000
HOUR_MS = 3_600_000
BINS_PER_HOUR = 12
WINDOWS = (4, 24, 72)
STALE_MS = 600_000
ATTACK_WINDOW = 288  # 24 h of 5-minute bins
ATTACK_QUANTILE = 0.75

DOM_COLUMNS = [
    "DOM_HOLD_4", "DOM_HOLD_24", "DOM_HOLD_72",
    "DOM_PULL_4", "DOM_PULL_24", "DOM_PULL_72",
    "DOM_RECOVER_4", "DOM_RECOVER_24", "DOM_RECOVER_72",
    "DOM_FLICKER_4", "DOM_FLICKER_24", "DOM_FLICKER_72",
    "DOM_PERSIST_4", "DOM_PERSIST_24", "DOM_PERSIST_72",
]
C2_COLUMNS = [
    "DOM_HOLD_4", "DOM_HOLD_24", "DOM_HOLD_72",
    "DOM_PULL_4", "DOM_PULL_24", "DOM_PULL_72",
    "DOM_RECOVER_4", "DOM_RECOVER_24", "DOM_RECOVER_72",
]
DEPTH_COLUMNS = ["b5", "b4", "b3", "b2", "b1",
                 "a1", "a2", "a3", "a4", "a5"]

SHIFT_SEED = 20261225
N_SHIFTS = 100
MIN_SHIFT_DAYS = 30
G3_P_THRESHOLD = 0.05


# ------------------------------------------------------------- time helpers
def _to_ms(index):
    di = pd.DatetimeIndex(index)
    if di.tz is not None:
        di = di.tz_convert("UTC").tz_localize(None)
    di = di.as_unit("ns")
    return (di.asi8 // 1_000_000).astype(np.int64)


# ------------------------------------------------------------------ attacks
def attack_flags(net, window=ATTACK_WINDOW, quantile=ATTACK_QUANTILE):
    """Attacks on bid/ask bins using the previous `window` bins only.

    |net| must be strictly above the rolling quantile of the previous `window`
    bins (current bin excluded), and all `window` previous bins must be finite.
    Returns (attack_bid, attack_ask, q75).
    """
    a = np.asarray(net, dtype=float)
    s = pd.Series(a)
    q = s.shift(1).rolling(int(window), min_periods=int(window)).quantile(
        float(quantile)).to_numpy(dtype=float)
    valid = np.isfinite(a) & np.isfinite(q)
    above = valid & (np.abs(a) > q)
    attack_ask = above & (a > 0.0)
    attack_bid = above & (a < 0.0)
    return attack_bid, attack_ask, q


# -------------------------------------------------------------------- stale
def stale_flags(ts_ms, values, window_ms=STALE_MS):
    """Per-side stale flag: same finite value for >= window_ms without change."""
    ts = np.asarray(ts_ms, dtype=np.int64)
    v = np.asarray(values, dtype=float)
    out = np.zeros(len(v), dtype=bool)
    run_start = None
    run_val = None
    for i in range(len(v)):
        x = v[i]
        if not np.isfinite(x):
            run_start = None
            run_val = None
            continue
        if run_val is not None and x == run_val:
            if int(ts[i]) - int(run_start) >= int(window_ms):
                out[i] = True
        else:
            run_val = x
            run_start = int(ts[i])
    return out


# ------------------------------------------------------------------ bins
def snapshot_bin_depths(ts_ms, b1, a1, stale_b, stale_a, origin_ms, n_bins):
    """Last raw snapshot stamped inside [bin_start, bin_end) per 5-minute bin."""
    ts = np.asarray(ts_ms, dtype=np.int64)
    b1 = np.asarray(b1, dtype=float)
    a1 = np.asarray(a1, dtype=float)
    sb = np.asarray(stale_b, dtype=bool)
    sa = np.asarray(stale_a, dtype=bool)
    out_b = np.full(int(n_bins), np.nan, dtype=float)
    out_a = np.full(int(n_bins), np.nan, dtype=float)
    if len(ts) == 0:
        return out_b, out_a
    origin = int(origin_ms)
    end = origin + int(n_bins) * BIN_MS
    b = (ts - origin) // BIN_MS
    mask = (ts >= origin) & (ts < end) & (b >= 0) & (b < int(n_bins))
    if not mask.any():
        return out_b, out_a
    idx = np.flatnonzero(mask)
    bv = b[mask]
    # ts is sorted ascending, so bin ids are non-decreasing: last of each run.
    ends = np.r_[np.flatnonzero(np.diff(bv) != 0), len(bv) - 1]
    bin_ids = bv[ends]
    last_idx = idx[ends]
    valid_b = np.isfinite(b1[last_idx]) & (b1[last_idx] > 0.0) & ~sb[last_idx]
    valid_a = np.isfinite(a1[last_idx]) & (a1[last_idx] > 0.0) & ~sa[last_idx]
    out_b[bin_ids[valid_b]] = b1[last_idx[valid_b]]
    out_a[bin_ids[valid_a]] = a1[last_idx[valid_a]]
    return out_b, out_a


def bin_flicker(ts_ms, depth, stale, origin_ms, n_bins, dt_ms=30_000):
    """Per-bin sample std (ddof=1) of exact-30-second log depth changes."""
    ts = np.asarray(ts_ms, dtype=np.int64)
    d = np.asarray(depth, dtype=float)
    st = np.asarray(stale, dtype=bool)
    out = np.full(int(n_bins), np.nan, dtype=float)
    if len(ts) == 0:
        return out
    origin = int(origin_ms)
    end = origin + int(n_bins) * BIN_MS
    b = (ts - origin) // BIN_MS
    valid = (np.isfinite(d) & (d > 0.0) & ~st & (ts >= origin)
             & (ts < end) & (b >= 0) & (b < int(n_bins)))
    if valid.sum() < 3:
        return out
    tv = ts[valid]
    dv = d[valid]
    bv = b[valid]
    pair = (np.diff(tv) == int(dt_ms)) & (bv[1:] == bv[:-1])
    if not pair.any():
        return out
    changes = np.log(dv[1:][pair] / dv[:-1][pair])
    pbin = bv[1:][pair]
    gp = pd.Series(changes).groupby(pbin)
    cnt = gp.size()
    sd = gp.std(ddof=1)
    ok = (cnt >= 2) & np.isfinite(sd)
    out[sd.index[ok].to_numpy(dtype=int)] = sd[ok].to_numpy(dtype=float)
    return out


def bin_attack_measures(depth, attack):
    """HOLD, PULL and RECOVER per bin for one side on attack bins only."""
    d = np.asarray(depth, dtype=float)
    atk = np.asarray(attack, dtype=bool)
    n = len(d)
    prev1 = np.full(n, np.nan)
    prev3 = np.full(n, np.nan)
    fwd6 = np.full(n, np.nan)
    if n > 1:
        prev1[1:] = d[:-1]
    if n > 3:
        prev3[3:] = d[:-3]
    if n > 6:
        fwd6[:-6] = d[6:]

    def lr(num, den):
        ok = np.isfinite(num) & np.isfinite(den) & (num > 0.0) & (den > 0.0)
        res = np.full(n, np.nan)
        with np.errstate(divide="ignore", invalid="ignore"):
            res[ok] = np.log(num[ok] / den[ok])
        return res

    hold = lr(d, prev1)
    pull = lr(prev1, prev3)
    recover = lr(fwd6, d)
    hold[~atk] = np.nan
    pull[~atk] = np.nan
    recover[~atk] = np.nan
    return hold, pull, recover


# --------------------------------------------------------------- hourly
def _hourly_rolling_means(vals, windows, n_hours):
    mat = vals.reshape(int(n_hours), BINS_PER_HOUR)
    finite = np.isfinite(mat)
    sums = np.where(finite, mat, 0.0).sum(axis=1)
    cnts = finite.sum(axis=1).astype(float)
    ps = np.r_[0.0, np.cumsum(sums)]
    pc = np.r_[0.0, np.cumsum(cnts)]
    h = np.arange(int(n_hours))
    out = {}
    for w in windows:
        a = np.maximum(h + 1 - int(w), 0)
        s = ps[h + 1] - ps[a]
        c = pc[h + 1] - pc[a]
        with np.errstate(divide="ignore", invalid="ignore"):
            out[str(w)] = np.where(c > 0.0, s / np.where(c > 0.0, c, 1.0),
                                   np.nan)
    return out


def hourly_attack_mean(bin_measure, attack_mask, t_index, windows=WINDOWS,
                       recover=False):
    """Mean over finite attack bins in trailing 4/24/72 whole hours.

    For recover=True the current hour contributes only bins 0..5 (the bins whose
    end+30 min is <= the hour close); earlier hours of the window are complete.
    Returns a dict keyed by str(window).
    """
    n_hours = len(t_index)
    n_bins = n_hours * BINS_PER_HOUR
    m = np.asarray(bin_measure, dtype=float)
    atk = np.asarray(attack_mask, dtype=bool)
    if len(m) < n_bins:
        raise ValueError("bin measure shorter than hour grid")
    use = atk[:n_bins] & np.isfinite(m[:n_bins])
    vals = np.where(use, m[:n_bins], np.nan)
    if not recover:
        return _hourly_rolling_means(vals, windows, n_hours)
    mat = vals.reshape(n_hours, BINS_PER_HOUR)
    finite = np.isfinite(mat)
    full_sum = np.where(finite, mat, 0.0).sum(axis=1)
    full_cnt = finite.sum(axis=1).astype(float)
    part_fin = finite[:, :6]
    part_sum = np.where(part_fin, mat[:, :6], 0.0).sum(axis=1)
    part_cnt = part_fin.sum(axis=1).astype(float)
    ps = np.r_[0.0, np.cumsum(full_sum)]
    pc = np.r_[0.0, np.cumsum(full_cnt)]
    h = np.arange(n_hours)
    out = {}
    for w in windows:
        a = np.maximum(h - int(w) + 1, 0)
        # previous hours [a, h-1] full + current hour bins 0..5
        s = (ps[h] - ps[a]) + part_sum
        c = (pc[h] - pc[a]) + part_cnt
        with np.errstate(divide="ignore", invalid="ignore"):
            out[str(w)] = np.where(c > 0.0, s / np.where(c > 0.0, c, 1.0),
                                   np.nan)
    return out


def hourly_flicker_mean(flicker_b, flicker_a, t_index, windows=WINDOWS):
    n_hours = len(t_index)
    n_bins = n_hours * BINS_PER_HOUR
    hb = _hourly_rolling_means(
        np.asarray(flicker_b, dtype=float)[:n_bins], windows, n_hours)
    ha = _hourly_rolling_means(
        np.asarray(flicker_a, dtype=float)[:n_bins], windows, n_hours)
    return {w: hb[str(w)] - ha[str(w)] for w in windows}


def hourly_persist(ts_ms, b1, a1, stale_b, stale_a, t_index, windows=WINDOWS):
    """Signed share of usable snapshots matching the window's mean imbalance."""
    ts = np.asarray(ts_ms, dtype=np.int64)
    b1 = np.asarray(b1, dtype=float)
    a1 = np.asarray(a1, dtype=float)
    sb = np.asarray(stale_b, dtype=bool)
    sa = np.asarray(stale_a, dtype=bool)
    valid = (np.isfinite(b1) & np.isfinite(a1) & (b1 > 0.0) & (a1 > 0.0)
             & ~sb & ~sa)
    vts = ts[valid]
    vb = b1[valid]
    va = a1[valid]
    imb = (vb - va) / (vb + va)
    pref_imb = np.r_[0.0, np.cumsum(imb)]
    pref_pos = np.r_[0, np.cumsum(imb > 0.0)]
    pref_neg = np.r_[0, np.cumsum(imb < 0.0)]
    close_ms = _to_ms(t_index)
    out = {}
    for w in windows:
        lo = close_ms - int(w) * HOUR_MS
        hi = close_ms
        if len(vts) == 0:
            out[str(w)] = np.full(len(close_ms), np.nan)
            continue
        lo_i = np.searchsorted(vts, lo, side="left")
        hi_i = np.searchsorted(vts, hi, side="left")
        c = hi_i - lo_i
        s = pref_imb[hi_i] - pref_imb[lo_i]
        with np.errstate(divide="ignore", invalid="ignore"):
            mean = s / np.where(c > 0, c, 1)
        sign = np.sign(mean)
        pos = pref_pos[hi_i] - pref_pos[lo_i]
        neg = pref_neg[hi_i] - pref_neg[lo_i]
        with np.errstate(divide="ignore", invalid="ignore"):
            share = np.where(sign > 0, pos / np.where(c > 0, c, 1),
                             np.where(sign < 0, neg / np.where(c > 0, c, 1),
                                      np.nan))
        val = sign * share
        val[(c <= 0) | (mean == 0.0)] = np.nan
        out[str(w)] = val
    return out


def standardize_features(raw, W=1440, min_periods=1000):
    out = {}
    for c in raw.columns:
        out[c] = ic.zscore(raw[c].astype(float), W=W, min_periods=min_periods)
    return pd.DataFrame(out, index=raw.index)


def build_domdyn_features(t_index, snapshot_ts, snapshot_b1, snapshot_a1,
                          bin_net, W=1440, min_periods=1000,
                          windows=WINDOWS, attack_window=ATTACK_WINDOW,
                          attack_quantile=ATTACK_QUANTILE):
    """Build the 15 standardized DOM-dynamics columns on the hourly grid."""
    t = pd.DatetimeIndex(t_index)
    n_hours = len(t)
    n_bins = n_hours * BINS_PER_HOUR
    ts = np.asarray(snapshot_ts, dtype=np.int64)
    b1 = np.asarray(snapshot_b1, dtype=float)
    a1 = np.asarray(snapshot_a1, dtype=float)
    if len(ts):
        order = np.argsort(ts, kind="mergesort")
        ts, b1, a1 = ts[order], b1[order], a1[order]
        keep = np.r_[True, ts[1:] != ts[:-1]] if len(ts) > 1 else np.ones(1, bool)
        ts, b1, a1 = ts[keep], b1[keep], a1[keep]
    stale_b = stale_flags(ts, b1)
    stale_a = stale_flags(ts, a1)
    db, da = snapshot_bin_depths(ts, b1, a1, stale_b, stale_a, T0_MS, n_bins)
    fb = bin_flicker(ts, b1, stale_b, T0_MS, n_bins)
    fa = bin_flicker(ts, a1, stale_a, T0_MS, n_bins)
    net = np.asarray(bin_net, dtype=float)
    if len(net) != n_bins:
        raise ValueError(f"bin_net length {len(net)} != {n_bins}")
    att_b, att_a, _q = attack_flags(net, attack_window, attack_quantile)
    hold_b, pull_b, rec_b = bin_attack_measures(db, att_b)
    hold_a, pull_a, rec_a = bin_attack_measures(da, att_a)
    raw = {}
    for tag, mb, ma, is_rec in (
        ("HOLD", hold_b, hold_a, False),
        ("PULL", pull_b, pull_a, False),
        ("RECOVER", rec_b, rec_a, True),
    ):
        hb = hourly_attack_mean(mb, att_b, t, windows, recover=is_rec)
        ha = hourly_attack_mean(ma, att_a, t, windows, recover=is_rec)
        for w in windows:
            raw[f"DOM_{tag}_{w}"] = hb[str(w)] - ha[str(w)]
    fl = hourly_flicker_mean(fb, fa, t, windows)
    for w in windows:
        raw[f"DOM_FLICKER_{w}"] = fl[w]
    per = hourly_persist(ts, b1, a1, stale_b, stale_a, t, windows)
    for w in windows:
        raw[f"DOM_PERSIST_{w}"] = per[str(w)]
    df = pd.DataFrame(raw, index=t)[DOM_COLUMNS]
    return standardize_features(df, W=W, min_periods=min_periods)


def dom_daily_to_hourly(frames):
    """Apply the exact dom.py reconstruction rules to daily daily parquet frames."""
    W = pd.concat(list(frames), ignore_index=True)
    W = W.sort_values("ts", kind="mergesort").reset_index(drop=True)
    W = W[~W["ts"].duplicated(keep="first")].copy()
    bad = ((W[DEPTH_COLUMNS] <= 0).any(axis=1)
           | W[DEPTH_COLUMNS].isna().any(axis=1))
    W = W[~bad].copy()
    W["h"] = (W["ts"].astype("int64") - T0_MS) // HOUR_MS
    g = W.groupby("h")
    H = g[DEPTH_COLUMNS].mean()
    H["n"] = g.size().astype(int)
    return H


# ----------------------------------------------------- selection and gates
def select_in_sample(base_metrics, candidates, extra_sharpe=0.05):
    """Eligibility on IN SAMPLE: Sharpe >= base+0.05 and annual >= base."""
    base_s = float(base_metrics["sharpe"])
    base_a = float(base_metrics["annual"])
    eligible = {}
    for name in ("C1", "C2"):
        if name not in candidates:
            continue
        m = candidates[name]
        s = float(m["sharpe"]) if m.get("sharpe") is not None else float("nan")
        a = float(m["annual"]) if m.get("annual") is not None else float("nan")
        eligible[name] = bool(np.isfinite(s) and np.isfinite(a)
                              and s >= base_s + float(extra_sharpe)
                              and a >= base_a)
    elig = [n for n in ("C1", "C2") if eligible.get(n)]
    if not elig:
        return {"chosen": None, "eligible": eligible}
    chosen = sorted(elig, key=lambda n: (-float(candidates[n]["sharpe"]),
                                         0 if n == "C1" else 1))[0]
    return {"chosen": chosen, "eligible": eligible}


def gate_g1(cand_sharpe, base_sharpe, cand_annual, base_annual):
    return bool(float(cand_sharpe) >= float(base_sharpe) + 0.10
                and float(cand_annual) >= float(base_annual))


def gate_g2(cand_drawdown, base_drawdown):
    return bool(float(cand_drawdown) <= float(base_drawdown))


def gate_g3(p_value):
    return bool(float(p_value) <= G3_P_THRESHOLD)


def gate_g4(cand_annual_after_5, base_annual_after_5):
    return bool(float(cand_annual_after_5) > float(base_annual_after_5))


def gate_g5(delayed_sharpe, base_sharpe):
    return bool(float(delayed_sharpe) - float(base_sharpe) > 0.0)


def verdict_v11(gates, chosen):
    if chosen is None:
        return "NO IMPROVEMENT"
    g = {k: bool(gates.get(k, False)) for k in ("G1", "G2", "G3", "G4", "G5")}
    if all(g.values()):
        return "IMPROVES"
    if g["G1"] and g["G3"] and sum(g[k] for k in ("G2", "G4", "G5")) >= 1:
        return "PROMISING"
    return "NOT CONFIRMED"


def g3_p_value(observed, fake_stats):
    arr = np.asarray(fake_stats, dtype=float).ravel()
    if arr.size != N_SHIFTS:
        raise ValueError(
            f"G3 requires exactly {N_SHIFTS} fake statistics, got {arr.size}")
    if not np.isfinite(float(observed)) or not np.all(np.isfinite(arr)):
        raise ValueError("G3 p-value inputs must be finite")
    return rc.r1_p_value(float(observed), arr, expected=N_SHIFTS)


def log_event_no_early_p(tracker, payload):
    rc.assert_no_early_p_value(tracker, payload)


# -------------------------------------------------------------- extra metrics
def longest_stagnation_days(pnl, period_days=4.0 / 24.0):
    x = np.asarray(pnl, dtype=float)
    if len(x) == 0:
        return 0.0
    cu = np.cumsum(x)
    running_max = 0.0
    peak_idx = -1
    max_intervals = 0
    for i in range(len(cu)):
        if cu[i] >= running_max:
            running_max = float(cu[i])
            peak_idx = i
        else:
            max_intervals = max(max_intervals, i - peak_idx)
    return float(max_intervals * period_days)


def count_trades(position):
    p = np.asarray(position, dtype=float)
    s = np.sign(p)
    n = 0
    for i in range(len(s)):
        if s[i] != 0.0 and (i == 0 or s[i - 1] != s[i]):
            n += 1
    return int(n)


def profit_factor(pnl):
    x = np.asarray(pnl, dtype=float)
    pos = float(x[x > 0.0].sum())
    neg = float(-x[x < 0.0].sum())
    if neg <= 0.0:
        return None
    return float(pos / neg)
