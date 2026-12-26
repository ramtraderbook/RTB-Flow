"""Pure primitives for the V13 final sweep study (families A-F, G targets, I trend).

No LightGBM or scikit-learn imports: importable from the Nautilus test venv
(numpy + pandas only). Reuses (without modifying) the frozen V5/V6/V7/V8/V9/V12
modules in ../{stress,drought,improve,response,unseen,management}.
Formulas follow scripts/research/btc_multi_signal/final/DECISIONS.md.
"""

from __future__ import annotations

import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve().parent
for _p in (
    str(_HERE.parent / "stress"),
    str(_HERE.parent / "drought"),
    str(_HERE.parent / "improve"),
    str(_HERE.parent / "response"),
    str(_HERE.parent / "unseen"),
    str(_HERE.parent / "management"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import evaluate as ev  # noqa: E402
import pipeline as pl  # noqa: E402
import improve_core as ic  # noqa: E402
import unseen_core as uc  # noqa: E402
import mgmt_core as mc  # noqa: E402
import train as trmod  # noqa: E402

HORIZONS = (8, 24, 72)
HORIZONS_LONG = (168, 336)
HORIZONS_G = (8, 24, 72, 168, 336)
PURGE_BASE = 73
PURGE_LONG = 337
COST_BPS = 6.5
Z_W = 1440
Z_MIN = 1000

ReproductionError = mc.ReproductionError
OrderViolation = ic.OrderViolation
IncompleteShiftsError = uc.IncompleteShiftsError

A_COLUMNS = ["A_dist_7", "A_dist_30", "A_dist_90",
             "A_chg24_7", "A_chg24_30", "A_chg24_90"]
B_COLUMNS = ["B_mVAL", "B_mVAH", "B_mVPOC",
             "B_near_above", "B_near_below", "B_count5d"]
C_COLUMNS = ["C_day_24", "C_day_72", "C_day_168",
             "C_week_24", "C_week_72", "C_week_168"]
D_COLUMNS = ["D_pd_7", "D_pd_14", "D_pd_30"]
E_COLUMNS = ["E_stacks_4", "E_stacks_24", "E_stacks_72",
             "E_pocpos_24", "E_pocpos_72", "E_unf_24", "E_unf_72"]
F_COLUMNS = ["F_adx14", "F_eff10", "F_eff30",
             "F_vol5_30", "F_rsi14", "F_va_inside30"]
H_COLUMNS = A_COLUMNS + B_COLUMNS + C_COLUMNS + D_COLUMNS + E_COLUMNS + F_COLUMNS
FAMILY_COLUMNS = {"A": A_COLUMNS, "B": B_COLUMNS, "C": C_COLUMNS,
                  "D": D_COLUMNS, "E": E_COLUMNS, "F": F_COLUMNS,
                  "G": [], "H": H_COLUMNS, "I": []}
CANDIDATES = ("A", "B", "C", "D", "E", "F", "G", "H", "I")

_A_LABELS = {168: "7", 720: "30", 2160: "90"}


# --------------------------------------------------------------- volatility/Z
def daily_volatility(pc, window=720, min_periods=600):
    lp = pd.Series(np.log(np.asarray(pc, dtype=float)))
    return lp.diff().rolling(window, min_periods=min_periods).std().to_numpy(
        dtype=float)


def daily_range_vol(pc):
    """Daily volatility in price units: pc * std(hourly log returns) * sqrt(24).

    Same scale as the frozen features.py `sc = exp(lp) * vol * 24 ** 0.5`
    (relative volatility converted at the current price), so distances divided
    by it share the price unit. See DECISIONS.md correction 2026-12-26.
    """
    return np.asarray(pc, dtype=float) * daily_volatility(pc) * np.sqrt(24.0)


def zscore(series, W=Z_W, min_periods=Z_MIN):
    return ic.zscore(series, W=W, min_periods=min_periods)


# --------------------------------------------------------------- footprint
def hourly_footprint_stats(t, hour_idx, bucket, buy, sell, hi, lo,
                           bucket_offset=5.0):
    """Hourly footprint summaries: volume, price_volume, stacks, poc_pos, unf."""
    t = pd.DatetimeIndex(t)
    n_hours = len(t)
    h = np.asarray(hour_idx, dtype=np.int64)
    b = np.asarray(bucket, dtype=np.int64)
    bu = np.asarray(buy, dtype=float)
    se = np.asarray(sell, dtype=float)
    hi = np.asarray(hi, dtype=float)
    lo = np.asarray(lo, dtype=float)
    out = {k: np.full(n_hours, np.nan, dtype=float)
           for k in ("volume", "price_volume", "stacks", "poc_pos", "unf")}
    keep = (h >= 0) & (h < n_hours)
    if not keep.any():
        return pd.DataFrame(out, index=t)
    df = pd.DataFrame({"h": h[keep], "b": b[keep],
                       "buy": bu[keep], "sell": se[keep]})
    agg = df.groupby(["h", "b"], sort=True)[["buy", "sell"]].sum()
    hs = agg.index.get_level_values(0).to_numpy(dtype=np.int64)
    bs = agg.index.get_level_values(1).to_numpy(dtype=np.int64)
    bv = agg["buy"].to_numpy(dtype=float)
    sv = agg["sell"].to_numpy(dtype=float)
    bounds = np.r_[0, np.flatnonzero(np.diff(hs) != 0) + 1, len(hs)]
    for a, z in zip(bounds[:-1], bounds[1:]):
        hour = int(hs[a])
        hb = bs[a:z]
        hbuy = bv[a:z]
        hsell = sv[a:z]
        tot = hbuy + hsell
        out["volume"][hour] = float(tot.sum())
        out["price_volume"][hour] = float(
            ((hb + float(bucket_offset)) * tot).sum())
        # diagonal imbalance flags (opposite bucket uses step 10; missing = 0)
        idx_m10 = np.searchsorted(hb, hb - 10)
        has_m10 = idx_m10 < len(hb)
        opp_sell = np.where(has_m10, hsell[np.minimum(idx_m10, len(hb) - 1)],
                            0.0)
        opp_sell = np.where(has_m10 & (hb[np.minimum(idx_m10, len(hb) - 1)]
                                       == hb - 10), opp_sell, 0.0)
        idx_p10 = np.searchsorted(hb, hb + 10)
        has_p10 = idx_p10 < len(hb)
        opp_buy = np.where(has_p10, hbuy[np.minimum(idx_p10, len(hb) - 1)],
                           0.0)
        opp_buy = np.where(has_p10 & (hb[np.minimum(idx_p10, len(hb) - 1)]
                                      == hb + 10), opp_buy, 0.0)
        buy_imb = (hbuy > 0.0) & (hbuy >= 3.0 * opp_sell)
        sell_imb = (hsell > 0.0) & (hsell >= 3.0 * opp_buy)
        out["stacks"][hour] = float(
            _count_stacks(hb, buy_imb) - _count_stacks(hb, sell_imb))
        # POC: lowest bucket with maximum total volume
        k = int(np.argmax(tot))
        poc_price = float(hb[k]) + float(bucket_offset)
        if (np.isfinite(hi[hour]) and np.isfinite(lo[hour])
                and hi[hour] > lo[hour]):
            out["poc_pos"][hour] = (poc_price - lo[hour]) / (
                hi[hour] - lo[hour])
        # unfinished high/low at the extreme traded buckets
        active = np.flatnonzero(tot > 0.0)
        if active.size:
            i_top = int(active[-1])
            i_bot = int(active[0])
            uh = bool(hbuy[i_top] > hsell[i_top])
            ul = bool(hsell[i_bot] > hbuy[i_bot])
            out["unf"][hour] = float(int(uh) - int(ul))
    return pd.DataFrame(out, index=t)


def _count_stacks(buckets, flag):
    """Number of maximal runs of >=3 consecutive $10 buckets with flag true."""
    n = len(buckets)
    count = 0
    run = 0
    prev = None
    for k in range(n):
        if flag[k]:
            if prev is not None and buckets[k] == prev + 10:
                run += 1
            else:
                run = 1
        else:
            run = 0
        prev = int(buckets[k])
        if run == 3:
            count += 1
    return count


def monthly_value_areas(day_dates, hour_idx, bucket, buy, sell):
    """Monthly aggregated value areas {(year, month): (VAL, VAH, VPOC)}."""
    dates = pd.DatetimeIndex(day_dates)
    h = np.asarray(hour_idx, dtype=np.int64)
    keep = (h >= 0)
    day = h[keep] // 24
    valid = (day >= 0) & (day < len(dates))
    day = day[valid]
    b = np.asarray(bucket, dtype=np.int64)[keep][valid]
    v = (np.asarray(buy, dtype=float)[keep][valid]
         + np.asarray(sell, dtype=float)[keep][valid])
    if len(day) == 0:
        return {}
    ym = dates.year.to_numpy()[day] * 100 + dates.month.to_numpy()[day]
    df = pd.DataFrame({"m": ym, "b": b, "v": v})
    agg = df.groupby(["m", "b"], sort=True)["v"].sum()
    out = {}
    keys = agg.index.get_level_values(0).to_numpy()
    bs = agg.index.get_level_values(1).to_numpy()
    vs = agg.to_numpy(dtype=float)
    bounds = np.r_[0, np.flatnonzero(np.diff(keys) != 0) + 1, len(keys)]
    for a, z in zip(bounds[:-1], bounds[1:]):
        mk = int(keys[a])
        s = pd.Series(vs[a:z], index=bs[a:z].astype(np.int64))
        va = uc.value_area(s)
        out[(mk // 100, mk % 100)] = tuple(float(x) for x in va)
    return out


# --------------------------------------------------------------- family A
def family_a_raw(t, pc, d, hv, hpv, windows=(168, 720, 2160)):
    t = pd.DatetimeIndex(t)
    pc = np.asarray(pc, dtype=float)
    d = np.asarray(d, dtype=float)
    hv_s = pd.Series(np.asarray(hv, dtype=float))
    hpv_s = pd.Series(np.asarray(hpv, dtype=float))
    vwaps = {}
    for w in windows:
        tot = hv_s.rolling(int(w), min_periods=int(w)).sum()
        pv = hpv_s.rolling(int(w), min_periods=int(w)).sum()
        with np.errstate(divide="ignore", invalid="ignore"):
            vwap = np.where((tot > 0.0) & np.isfinite(tot)
                            & np.isfinite(pv), pv / tot, np.nan)
        vwaps[w] = pd.Series(vwap)
    out = {}
    with np.errstate(divide="ignore", invalid="ignore"):
        for w in windows:
            lab = _A_LABELS.get(int(w), str(int(w)))
            out[f"A_dist_{lab}"] = np.clip(
                (pc - vwaps[w].to_numpy()) / d, -8.0, 8.0)
        for w in windows:
            lab = _A_LABELS.get(int(w), str(int(w)))
            chg = (vwaps[w] - vwaps[w].shift(24)).to_numpy()
            out[f"A_chg24_{lab}"] = np.clip(chg / d, -8.0, 8.0)
    return pd.DataFrame(out, index=t)


def build_family_a(t, pc, d, hv, hpv, windows=(168, 720, 2160)):
    return family_a_raw(t, pc, d, hv, hpv, windows=windows)


# --------------------------------------------------------------- family B
def family_b_raw(t, pc, hi, lo, d, lev, monthly_levels, lookback_days=90,
                 day0=None):
    t = pd.DatetimeIndex(t)
    n = len(t)
    pc = np.asarray(pc, dtype=float)
    hi = np.asarray(hi, dtype=float)
    lo = np.asarray(lo, dtype=float)
    d = np.asarray(d, dtype=float)
    lev = np.asarray(lev, dtype=float)
    if lev.ndim != 2 or lev.shape[1] < 3:
        raise ValueError("lev must be (n_days, >=3) with daily VPOC in col 2")
    n_days = len(lev)
    if day0 is None:
        day0 = pd.Timestamp(t[0]).normalize()
    else:
        day0 = pd.Timestamp(day0)
    dates = pd.date_range(day0, periods=n_days, freq="D")
    day_of = np.arange(n, dtype=np.int64) // 24
    # previous calendar month levels (known only after that month ended)
    yrs = dates.year.to_numpy()[np.minimum(day_of, n_days - 1)]
    mos = dates.month.to_numpy()[np.minimum(day_of, n_days - 1)]
    prev_y = np.where(mos > 1, yrs, yrs - 1)
    prev_m = np.where(mos > 1, mos - 1, 12)
    mval = np.full(n, np.nan)
    mvah = np.full(n, np.nan)
    mvpoc = np.full(n, np.nan)
    for key, tup in monthly_levels.items():
        mask = (prev_y == int(key[0])) & (prev_m == int(key[1]))
        if mask.any():
            mval[mask] = float(tup[0])
            mvah[mask] = float(tup[1])
            mvpoc[mask] = float(tup[2])
    # first touch hour after each day D' ended (day >= D'+1), inclusive
    vpoc = lev[:, 2]
    first_touch = np.full(n_days, n + 1, dtype=np.int64)
    finite_hl = np.isfinite(hi) & np.isfinite(lo)
    for Dp in range(n_days):
        v = vpoc[Dp]
        if not np.isfinite(v):
            continue
        start = 24 * (Dp + 1)
        if start >= n:
            continue
        seg = finite_hl[start:] & (lo[start:] <= v) & (v <= hi[start:])
        if seg.any():
            first_touch[Dp] = start + int(np.argmax(seg))
    near_above = np.full(n, np.nan)
    near_below = np.full(n, np.nan)
    count = np.full(n, np.nan)
    lookback_days = int(lookback_days)
    for D in range(min(n_days, (n + 23) // 24)):
        base = 24 * D
        if base >= n:
            break
        end = min(n, base + 24)
        if D == 0:
            continue  # no completed day before day 0 -> missing
        cand = np.arange(max(0, D - lookback_days), D)
        if cand.size == 0:
            continue
        v = vpoc[cand]
        ft = first_touch[cand]
        i_idx = np.arange(base, end, dtype=np.int64)
        pc_r = pc[base:end]
        d_r = d[base:end]
        valid_v = np.isfinite(v)
        alive = valid_v[None, :] & (ft[None, :] > i_idx[:, None])
        lv = np.broadcast_to(v[None, :], alive.shape)
        if cand.size:
            above = alive & (lv > pc_r[:, None])
            below = alive & (lv < pc_r[:, None])
            lv_ab = np.where(above, lv, np.inf)
            lv_be = np.where(below, lv, -np.inf)
            na = lv_ab.min(axis=1)
            nb = lv_be.max(axis=1)
            with np.errstate(divide="ignore", invalid="ignore"):
                near_above[base:end] = np.clip(
                    (np.where(np.isfinite(na), na, np.nan) - pc_r) / d_r,
                    -8.0, 8.0)
                near_below[base:end] = np.clip(
                    (pc_r - np.where(np.isfinite(nb), nb, np.nan)) / d_r,
                    -8.0, 8.0)
            up = (above & ((lv - pc_r[:, None]) <= 5.0 * d_r[:, None])).sum(
                axis=1)
            dn = (below & ((pc_r[:, None] - lv) <= 5.0 * d_r[:, None])).sum(
                axis=1)
            count[base:end] = (up - dn).astype(float)
    raw = {
        "B_mVAL": np.clip((mval - pc) / d, -8.0, 8.0),
        "B_mVAH": np.clip((mvah - pc) / d, -8.0, 8.0),
        "B_mVPOC": np.clip((mvpoc - pc) / d, -8.0, 8.0),
        "B_near_above": near_above,
        "B_near_below": near_below,
        "B_count5d_raw": count,
    }
    return pd.DataFrame(raw, index=t)


def build_family_b(t, pc, hi, lo, d, lev, monthly_levels, lookback_days=90,
                   day0=None):
    raw = family_b_raw(t, pc, hi, lo, d, lev, monthly_levels,
                       lookback_days=lookback_days, day0=day0)
    out = raw.copy()
    out["B_count5d"] = zscore(raw["B_count5d_raw"])
    return out[list(B_COLUMNS)]


# --------------------------------------------------------------- family C
def previous_day_week_levels(t, hi, lo):
    """Previous calendar day's and previous completed week's high/low per hour."""
    t = pd.DatetimeIndex(t)
    n = len(t)
    hi = np.asarray(hi, dtype=float)
    lo = np.asarray(lo, dtype=float)
    n_days = (n + 23) // 24
    day_of = np.arange(n, dtype=np.int64) // 24
    df = pd.DataFrame({"d": day_of, "hi": hi, "lo": lo})
    g = df.groupby("d")
    dh = g["hi"].max().reindex(range(n_days)).to_numpy(dtype=float)
    dl = g["lo"].min().reindex(range(n_days)).to_numpy(dtype=float)
    day0 = t[0].normalize()
    dates = pd.date_range(day0, periods=n_days, freq="D")
    pdh_day = np.full(n_days, np.nan)
    pdl_day = np.full(n_days, np.nan)
    if n_days > 1:
        pdh_day[1:] = dh[:-1]
        pdl_day[1:] = dl[:-1]
    week_start = dates - pd.to_timedelta(dates.weekday, unit="D")
    weeks = pd.DataFrame({"w": week_start, "hi": dh, "lo": dl})
    wg = weeks.groupby("w")
    wh = wg["hi"].max()
    wl = wg["lo"].min()
    prev_keys = week_start - pd.Timedelta(days=7)
    pwh_day = np.array([wh.get(k, np.nan) for k in prev_keys], dtype=float)
    pwl_day = np.array([wl.get(k, np.nan) for k in prev_keys], dtype=float)
    idx = np.minimum(day_of, n_days - 1)
    return (pdh_day[idx], pdl_day[idx], pwh_day[idx], pwl_day[idx])


def family_c_raw(t, pc, hi, lo, windows=(24, 72, 168)):
    t = pd.DatetimeIndex(t)
    pc = np.asarray(pc, dtype=float)
    hi = np.asarray(hi, dtype=float)
    lo = np.asarray(lo, dtype=float)
    pdh, pdl, pwh, pwl = previous_day_week_levels(t, hi, lo)
    with np.errstate(invalid="ignore"):
        bh_d = ((hi > pdh) & (pc < pdh)).astype(float)
        bl_d = ((lo < pdl) & (pc > pdl)).astype(float)
        bh_w = ((hi > pwh) & (pc < pwh)).astype(float)
        bl_w = ((lo < pwl) & (pc > pwl)).astype(float)
    out = {}
    for w in windows:
        w = int(w)
        out[f"C_day_{w}"] = (
            pd.Series(bh_d).rolling(w, min_periods=w).sum().to_numpy()
            - pd.Series(bl_d).rolling(w, min_periods=w).sum().to_numpy())
    for w in windows:
        w = int(w)
        out[f"C_week_{w}"] = (
            pd.Series(bh_w).rolling(w, min_periods=w).sum().to_numpy()
            - pd.Series(bl_w).rolling(w, min_periods=w).sum().to_numpy())
    return pd.DataFrame(out, index=t)


def build_family_c(t, pc, hi, lo, windows=(24, 72, 168)):
    raw = family_c_raw(t, pc, hi, lo, windows=windows)
    out = pd.DataFrame(index=raw.index)
    for c in raw.columns:
        out[c] = zscore(raw[c])
    return out


# --------------------------------------------------------------- family D
def family_d_raw(t, pc, delta_hourly, windows_days=(7, 14, 30)):
    t = pd.DatetimeIndex(t)
    pc = np.asarray(pc, dtype=float)
    cd = np.cumsum(np.asarray(delta_hourly, dtype=float))
    s_pc = pd.Series(pc)
    s_cd = pd.Series(cd)
    out = {}
    for w in windows_days:
        win = int(w) * 24
        mn_p = s_pc.rolling(win, min_periods=win).min()
        mx_p = s_pc.rolling(win, min_periods=win).max()
        mn_c = s_cd.rolling(win, min_periods=win).min()
        mx_c = s_cd.rolling(win, min_periods=win).max()
        with np.errstate(divide="ignore", invalid="ignore"):
            rp = mx_p - mn_p
            rc = mx_c - mn_c
            pos_p = ((s_pc - mn_p) / rp.where(rp > 0, np.nan))
            pos_c = ((s_cd - mn_c) / rc.where(rc > 0, np.nan))
        out[f"D_pd_{int(w)}"] = (pos_p - pos_c).to_numpy(dtype=float)
    return pd.DataFrame(out, index=t)


def build_family_d(t, pc, delta_hourly, windows_days=(7, 14, 30)):
    return family_d_raw(t, pc, delta_hourly, windows_days=windows_days)


# --------------------------------------------------------------- family E
def family_e_raw(t, stats, windows_stacks=(4, 24, 72),
                 windows_poc=(24, 72), windows_unf=(24, 72)):
    t = pd.DatetimeIndex(t)
    out = {}
    st = pd.Series(np.asarray(stats["stacks"], dtype=float))
    for w in windows_stacks:
        w = int(w)
        out[f"E_stacks_{w}"] = st.rolling(w, min_periods=w).sum().to_numpy()
    pp = pd.Series(np.asarray(stats["poc_pos"], dtype=float))
    for w in windows_poc:
        w = int(w)
        out[f"E_pocpos_{w}"] = pp.rolling(w, min_periods=w).mean().to_numpy()
    uf = pd.Series(np.asarray(stats["unf"], dtype=float))
    for w in windows_unf:
        w = int(w)
        out[f"E_unf_{w}"] = uf.rolling(w, min_periods=w).sum().to_numpy()
    return pd.DataFrame(out, index=t)


def build_family_e(t, stats, windows_stacks=(4, 24, 72),
                   windows_poc=(24, 72), windows_unf=(24, 72)):
    raw = family_e_raw(t, stats, windows_stacks=windows_stacks,
                       windows_poc=windows_poc, windows_unf=windows_unf)
    out = pd.DataFrame(index=raw.index)
    for c in raw.columns:
        out[c] = zscore(raw[c])
    return out


# --------------------------------------------------------------- family F
def daily_bars_from_hourly(t, pc, hi, lo):
    t = pd.DatetimeIndex(t)
    n = len(t)
    n_days = (n + 23) // 24
    day_of = np.arange(n, dtype=np.int64) // 24
    df = pd.DataFrame({"d": day_of, "pc": np.asarray(pc, dtype=float),
                       "hi": np.asarray(hi, dtype=float),
                       "lo": np.asarray(lo, dtype=float)})
    g = df.groupby("d")
    dh = g["hi"].max().reindex(range(n_days)).to_numpy(dtype=float)
    dl = g["lo"].min().reindex(range(n_days)).to_numpy(dtype=float)
    dc = g["pc"].last().reindex(range(n_days)).to_numpy(dtype=float)
    day0 = t[0].normalize()
    days = pd.date_range(day0, periods=n_days, freq="D")
    return days, dh, dl, dc


def daily_regime_raw(dh, dl, dc, prev_val, prev_vah):
    """Daily regime features computed on completed daily bars (through day d)."""
    dh = np.asarray(dh, dtype=float)
    dl = np.asarray(dl, dtype=float)
    dc = np.asarray(dc, dtype=float)
    prev_val = np.asarray(prev_val, dtype=float)
    prev_vah = np.asarray(prev_vah, dtype=float)
    n = len(dc)
    # ---- ADX(14) Wilder
    tr = np.full(n, np.nan)
    pdm = np.full(n, np.nan)
    ndm = np.full(n, np.nan)
    for i in range(1, n):
        h, l, pc_ = dh[i], dl[i], dc[i - 1]
        ph, pl_ = dh[i - 1], dl[i - 1]
        if not (np.isfinite(h) and np.isfinite(l) and np.isfinite(pc_)
                and np.isfinite(ph) and np.isfinite(pl_)):
            continue
        tr[i] = max(h - l, abs(h - pc_), abs(l - pc_))
        up = h - ph
        dn = pl_ - l
        pdm[i] = up if (up > dn and up > 0.0) else 0.0
        ndm[i] = dn if (dn > up and dn > 0.0) else 0.0
    atr = np.full(n, np.nan)
    sp = np.full(n, np.nan)
    sn = np.full(n, np.nan)
    for i in range(14, n):
        if i == 14:
            seg_t, seg_p, seg_n = tr[1:15], pdm[1:15], ndm[1:15]
            if (np.all(np.isfinite(seg_t)) and np.all(np.isfinite(seg_p))
                    and np.all(np.isfinite(seg_n))):
                atr[i] = float(seg_t.sum())
                sp[i] = float(seg_p.sum())
                sn[i] = float(seg_n.sum())
        else:
            if (np.isfinite(atr[i - 1]) and np.isfinite(tr[i])
                    and np.isfinite(pdm[i]) and np.isfinite(ndm[i])):
                atr[i] = atr[i - 1] - atr[i - 1] / 14.0 + tr[i]
                sp[i] = sp[i - 1] - sp[i - 1] / 14.0 + pdm[i]
                sn[i] = sn[i - 1] - sn[i - 1] / 14.0 + ndm[i]
    dx = np.full(n, np.nan)
    for i in range(14, n):
        if (np.isfinite(atr[i]) and atr[i] > 0.0 and np.isfinite(sp[i])
                and np.isfinite(sn[i])):
            pdi = 100.0 * sp[i] / atr[i]
            ndi = 100.0 * sn[i] / atr[i]
            den = pdi + ndi
            if den > 0.0:
                dx[i] = 100.0 * abs(pdi - ndi) / den
    adx = np.full(n, np.nan)
    for i in range(27, n):
        if i == 27:
            seg = dx[14:28]
            if np.all(np.isfinite(seg)):
                adx[i] = float(seg.mean())
        else:
            if np.isfinite(adx[i - 1]) and np.isfinite(dx[i]):
                adx[i] = (adx[i - 1] * 13.0 + dx[i]) / 14.0
    # ---- daily log returns
    lr = np.full(n, np.nan)
    for i in range(1, n):
        if (np.isfinite(dc[i]) and np.isfinite(dc[i - 1])
                and dc[i] > 0.0 and dc[i - 1] > 0.0):
            lr[i] = float(np.log(dc[i] / dc[i - 1]))
    # ---- efficiency 10 / 30 days
    eff = {}
    for w in (10, 30):
        arr = np.full(n, np.nan)
        for i in range(w, n):
            seg = dc[i - w:i + 1]
            if np.all(np.isfinite(seg)):
                num = abs(float(seg[-1] - seg[0]))
                den = float(np.abs(np.diff(seg)).sum())
                if den > 0.0:
                    arr[i] = num / den
        eff[w] = arr
    # ---- vol 5 days over 30 days (last w daily log returns)
    vol = np.full(n, np.nan)
    for i in range(30, n):
        r30 = lr[i - 29:i + 1]
        r5 = lr[i - 4:i + 1]
        if np.all(np.isfinite(r30)) and np.all(np.isfinite(r5)):
            s30 = float(np.std(r30, ddof=1))
            s5 = float(np.std(r5, ddof=1))
            if s30 > 0.0:
                vol[i] = s5 / s30
    # ---- RSI(14) Wilder
    gain = np.where(np.isfinite(lr) & (lr > 0.0), lr, 0.0)
    loss = np.where(np.isfinite(lr) & (lr < 0.0), -lr, 0.0)
    avg_g = np.full(n, np.nan)
    avg_l = np.full(n, np.nan)
    for i in range(14, n):
        if i == 14:
            if np.all(np.isfinite(lr[1:15])):
                avg_g[i] = float(gain[1:15].mean())
                avg_l[i] = float(loss[1:15].mean())
        else:
            if (np.isfinite(avg_g[i - 1]) and np.isfinite(lr[i])):
                avg_g[i] = (avg_g[i - 1] * 13.0 + gain[i]) / 14.0
                avg_l[i] = (avg_l[i - 1] * 13.0 + loss[i]) / 14.0
    rsi = np.full(n, np.nan)
    for i in range(14, n):
        if np.isfinite(avg_g[i]) and np.isfinite(avg_l[i]):
            if avg_l[i] == 0.0:
                rsi[i] = 100.0 if avg_g[i] > 0.0 else 50.0
            else:
                rs = avg_g[i] / avg_l[i]
                rsi[i] = 100.0 - 100.0 / (1.0 + rs)
    # ---- share of last 30 days inside previous day's value area
    inside = np.full(n, np.nan)
    for i in range(n):
        if (np.isfinite(dc[i]) and np.isfinite(prev_val[i])
                and np.isfinite(prev_vah[i])
                and prev_val[i] <= prev_vah[i]):
            inside[i] = 1.0 if prev_val[i] <= dc[i] <= prev_vah[i] else 0.0
    share = np.full(n, np.nan)
    for i in range(30, n):
        seg = inside[i - 29:i + 1]
        if np.all(np.isfinite(seg)):
            share[i] = float(seg.mean())
    return pd.DataFrame({
        "F_adx14": adx,
        "F_eff10": eff[10],
        "F_eff30": eff[30],
        "F_vol5_30": vol,
        "F_rsi14": rsi,
        "F_va_inside30": share,
    })


def family_f_raw(t, pc, hi, lo, lev):
    t = pd.DatetimeIndex(t)
    n = len(t)
    lev = np.asarray(lev, dtype=float)
    n_days = len(lev)
    _, dh, dl, dc = daily_bars_from_hourly(t, pc, hi, lo)
    m = min(len(dc), n_days)
    prev_val = np.full(m, np.nan)
    prev_vah = np.full(m, np.nan)
    if m > 1:
        prev_val[1:] = lev[:m - 1, 0]
        prev_vah[1:] = lev[:m - 1, 1]
    dreg = daily_regime_raw(dh[:m], dl[:m], dc[:m], prev_val, prev_vah)
    day_of = np.arange(n, dtype=np.int64) // 24
    idx = np.where(day_of >= 1, np.minimum(day_of - 1, m - 1), -1)
    out = {}
    for c in F_COLUMNS:
        vals = dreg[c].to_numpy(dtype=float)
        col = np.full(n, np.nan)
        ok = idx >= 0
        col[ok] = vals[idx[ok]]
        out[c] = col
    return pd.DataFrame(out, index=t)


def build_family_f(t, pc, hi, lo, lev):
    raw = family_f_raw(t, pc, hi, lo, lev)
    out = pd.DataFrame(index=raw.index)
    for c in F_COLUMNS:
        out[c] = zscore(raw[c])
    return out


# --------------------------------------------------------------- family H
def build_family_h(t, pc, hi, lo, d, hv, hpv, stats, lev, monthly_levels,
                   delta_hourly):
    a = build_family_a(t, pc, d, hv, hpv)
    b = build_family_b(t, pc, hi, lo, d, lev, monthly_levels)
    c = build_family_c(t, pc, hi, lo)
    dd = build_family_d(t, pc, delta_hourly)
    e = build_family_e(t, stats)
    f = build_family_f(t, pc, hi, lo, lev)
    out = pd.concat([a, b, c, dd, e, f], axis=1)
    return out[list(H_COLUMNS)]


# --------------------------------------------------------------- family G
def target_purge(h):
    return PURGE_LONG if int(h) in HORIZONS_LONG else PURGE_BASE


def build_targets_ext(o5, vol, horizons=HORIZONS_G):
    return uc.build_targets(o5, vol, horizons=tuple(horizons))


def train_mask(ok, t, m, purge_hours, n=None, train_months=None):
    ok = np.asarray(ok, dtype=bool)
    if n is None:
        n = len(t)
    return np.asarray(trmod._train_mask(ok, t, m, purge_hours, n,
                                        train_months=train_months), dtype=bool)


# --------------------------------------------------------------- family I
def trend_signal(pc, lookback_hours=336):
    pc = np.asarray(pc, dtype=float)
    n = len(pc)
    out = np.full(n, np.nan)
    lb = int(lookback_hours)
    if lb < n:
        cur = pc[lb:]
        prev = pc[:n - lb]
        with np.errstate(divide="ignore", invalid="ignore"):
            val = cur / prev - 1.0
        bad = (~np.isfinite(cur) | ~np.isfinite(prev) | (prev <= 0.0))
        val = np.where(bad, np.nan, val)
        out[lb:] = val
    return out


def trend_position(pc, t, av_full, lookback_hours=336, window=1080,
                   min_obs=180):
    t = pd.DatetimeIndex(t)
    k4 = np.flatnonzero(t.hour.to_numpy() % 4 == 0)
    sig = trend_signal(pc, lookback_hours=lookback_hours)
    s = sig[k4]
    pcnt = ev.causal_percentile(s, window=window, min_obs=min_obs)
    pos = ev.twelve_rule_position(pcnt, np.asarray(av_full, dtype=float)[k4])
    return k4, pos


def combine_trend_position(base_position, idx, k4, trend_pos, weight=0.5):
    idx = np.asarray(idx, dtype=np.int64)
    k4 = np.asarray(k4, dtype=np.int64)
    pos = np.asarray(trend_pos, dtype=float)
    where = np.searchsorted(k4, idx)
    if where.size and (where.max() >= len(k4)
                       or not np.array_equal(k4[where], idx)):
        raise ValueError("idx rows are not on the trend decision grid")
    base = np.asarray(base_position, dtype=float)
    return (1.0 - float(weight)) * base + float(weight) * pos[where]


# --------------------------------------------------------------- metrics
def stagnation_days(x, t_dec):
    return int(mc.stagnation_days(x, t_dec))


def daily_series(x, t_dec):
    x = np.asarray(x, dtype=float)
    if len(x) == 0:
        return np.array([], dtype=float)
    d = pd.DatetimeIndex(pd.to_datetime(t_dec)).normalize().to_numpy()
    uniq, inv = np.unique(d, return_inverse=True)
    return np.bincount(inv, weights=x, minlength=len(uniq)).astype(float)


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


def combined_stagnation(x_s, t_s, x_a, t_a):
    ds = daily_series(x_s, t_s)
    da = daily_series(x_a, t_a)
    return _stagnation_from_daily(np.r_[ds, da])


def annual_after_removing_5(x, position):
    after = ev.remove_episodes(np.asarray(x, dtype=float),
                               np.asarray(position, dtype=float),
                               n_best=5, n_worst=0)
    return float(ev.stats(after)[0])


def summary_for(position, R, fu, t_dec, cost_bps=COST_BPS):
    return mc.summary_metrics(position, position, R, fu, t_dec,
                              cost_bps=cost_bps)


# --------------------------------------------------------------- selection
def candidate_eligible(gain_a, gain_s, stag_combined_cand, stag_combined_base):
    return bool(np.isfinite(gain_a) and np.isfinite(gain_s)
                and float(gain_a) >= 0.05
                and float(gain_s) >= 0.0
                and int(stag_combined_cand) <= int(stag_combined_base))


def select_candidate(table, base):
    base_a = float(base["sharpe_A"])
    base_s = float(base["sharpe_S"])
    base_stag = int(base["stag_combined"])
    eligible = {}
    mean_gain = {}
    for name in CANDIDATES:
        if name not in table:
            continue
        m = table[name]
        ga = float(m["sharpe_A"]) - base_a
        gs = float(m["sharpe_S"]) - base_s
        mean_gain[name] = (ga + gs) / 2.0
        eligible[name] = candidate_eligible(
            ga, gs, int(m["stag_combined"]), base_stag)
    chosen = None
    for name in CANDIDATES:
        if not eligible.get(name):
            continue
        if chosen is None or mean_gain[name] > mean_gain[chosen] + 1e-12:
            chosen = name
    return {"chosen": chosen, "eligible": eligible,
            "mean_sharpe_gain": mean_gain}


# --------------------------------------------------------------- gates
def gate_g1(cand_sharpe, base_sharpe, cand_annual, base_annual):
    return bool(float(cand_sharpe) >= float(base_sharpe) + 0.10
                and float(cand_annual) >= float(base_annual))


def gate_g2(cand_drawdown, base_drawdown):
    return bool(float(cand_drawdown) <= float(base_drawdown))


def gate_g3(cand_stagnation, base_stagnation):
    return bool(float(cand_stagnation) <= 0.90 * float(base_stagnation))


def gate_g4(p_value):
    p = float(p_value)
    return bool(np.isfinite(p) and p <= 0.05)


def gate_g5(cand_after5_annual, base_after5_annual):
    return bool(float(cand_after5_annual) > float(base_after5_annual))


def gate_g6(cand_sharpe, base_sharpe, cand_annual, base_annual):
    return bool(float(cand_sharpe) > float(base_sharpe)
                and float(cand_annual) >= float(base_annual))


def verdict_v13(chosen, gates):
    if chosen is None:
        return "NO IMPROVEMENT"
    if gates is None:
        return "NOT CONFIRMED"
    g = {k: bool(gates.get(k, False))
         for k in ("G1", "G2", "G3", "G4", "G5", "G6")}
    if all(g.values()):
        return "IMPROVES"
    if g["G1"] and g["G3"] and g["G4"]:
        return "PROMISING"
    return "NOT CONFIRMED"


def shifts_100(seed=20261225, n_days=2544, min_days=30):
    low = int(min_days)
    high = int(n_days) - int(min_days)
    if high < low:
        raise ValueError("window too short for the declared minimum shift")
    rng = np.random.default_rng(int(seed))
    return rng.integers(low, high + 1, size=100).astype(int)


def g4_p_value(observed, fake_sharpes, expected=100):
    return uc.p_value_complete(float(observed),
                               np.asarray(fake_sharpes, dtype=float),
                               int(expected))


def roll_hourly(data, k_days):
    rows = int(k_days) * 24
    if isinstance(data, pd.DataFrame):
        out = data.copy()
        out.iloc[:] = np.roll(data.to_numpy(copy=True), rows, axis=0)
        return out
    return np.roll(np.asarray(data), rows, axis=0)


def roll_decisions(arr, k_days):
    return np.roll(np.asarray(arr), 6 * int(k_days))


# --------------------------------------------------------------- order/IO
def write_selection(path, selection, timestamp=None):
    return ic.write_selection(path, selection, timestamp=timestamp)


def load_selection_checked(path):
    return ic.load_selection_checked(path)


def run_after_selection(selection_path, compute_fn, *args, **kwargs):
    return ic.run_after_selection(selection_path, compute_fn, *args, **kwargs)


def check_reproduction_metrics(observed, expected, tol=0.01):
    return mc.check_reproduction_metrics(observed, expected, tol=tol)
