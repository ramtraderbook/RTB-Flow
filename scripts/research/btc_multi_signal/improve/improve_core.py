"""Pure causal primitives for the V7 reasoned-information study.

No LightGBM or scikit-learn imports: this module is importable from the Nautilus
test venv. Formulas match scripts/research/btc_multi_signal/improve/DECISIONS.md.
Reuses (without modifying) the V5 stress evaluation code where needed.
"""

from datetime import datetime, timezone
from pathlib import Path
import json
import sys

import numpy as np
import pandas as pd

AN = 2190.0  # four-hour periods per year, frozen

_STRESS_DIR = Path(__file__).resolve().parent.parent / "stress"
if str(_STRESS_DIR) not in sys.path:
    sys.path.insert(0, str(_STRESS_DIR))

import evaluate as ev  # noqa: E402


class OrderViolation(RuntimeError):
    """Attempt to compute B before a valid timestamped A selection file exists."""


F1_COLUMNS = (
    [f"F1_spot_delta_{w}" for w in (4, 24, 72, 168)]
    + [f"F1_perp_minus_spot_{w}" for w in (4, 24, 72, 168)]
    + [f"F1_spot_share_{w}" for w in (24, 168)]
    + [f"F1_premium_mean_{w}" for w in (4, 24, 168)]
    + ["F1_premium_change24"]
)

F2_COLUMNS = (
    ["F2_slope168", "F2_slope720", "F2_agree"]
    + [f"F2_agree_x_{c}" for c in
       ("d_all24", "d_all72", "d_all168", "d_big24", "d_big72", "absorb72")]
    + [f"F2_slope168_x_{c}" for c in ("d_all24", "d_all72", "d_all168")]
)

F3_COLUMNS = (
    [f"F3_dist_buy_{w}" for w in (24, 72, 168)]
    + [f"F3_dist_sell_{w}" for w in (24, 72, 168)]
    + [f"F3_buy_above_{w}" for w in (24, 72, 168)]
    + [f"F3_sell_below_{w}" for w in (24, 72, 168)]
    + [f"F3_buy_minus_sell_{w}" for w in (24, 72, 168)]
)


def _as_utc_naive(idx):
    di = pd.DatetimeIndex(idx)
    if di.tz is not None:
        di = di.tz_convert("UTC").tz_localize(None)
    return di


def align_klines_to_decision(t, df, open_time_col="open_time"):
    """Align Binance 1 h klines to decision close times t (open_time + 1 h)."""
    t_idx = pd.DatetimeIndex(t)
    # Convert to nanoseconds explicitly: parquet timestamps can be datetime64[us],
    # where .asi8 would otherwise be microseconds, shifting every key to NaN.
    t_ns = pd.DatetimeIndex(_as_utc_naive(t_idx)).as_unit("ns")
    t_open_ms = t_ns.asi8 // 1_000_000 - 3_600_000
    work = df.copy()
    ot = work[open_time_col].astype("int64")
    work = work.drop(columns=[open_time_col])
    work.index = ot.to_numpy()
    out = work.reindex(t_open_ms)
    out.index = t_idx
    return out


def zscore(series, W=1440, min_periods=1000):
    """Frozen Z: trailing mean/std (skip-NaN), clipped at +/-4."""
    x = series if isinstance(series, pd.Series) else pd.Series(series)
    m = x.rolling(W, min_periods=min_periods).mean()
    s = x.rolling(W, min_periods=min_periods).std()
    with np.errstate(divide="ignore", invalid="ignore"):
        z = (x - m) / s
    return z.where(s > 0, np.nan).clip(-4, 4)


def _rolling_sum(x, w):
    return x.rolling(w, min_periods=w).sum()


def _plain_ratio(buy, sell, w):
    b = _rolling_sum(buy, w)
    s = _rolling_sum(sell, w)
    tot = b + s
    out = (b - s) / (tot + 1e-9)
    return out.where(tot > 0, np.nan)


def _perp_raw_ratio(tb, ts, w):
    b = _rolling_sum(tb, w)
    s = _rolling_sum(ts, w)
    tot = b + s
    out = (b - s) / (tot + 1e-9)
    return out.where(tot > 0, np.nan)


# --------------------------------------------------------------------------- F1
def f1_raw(t, T, spot, premium,
           delta_windows=(4, 24, 72, 168), share_windows=(24, 168),
           premium_windows=(4, 24, 168)):
    """Raw F1 inputs before Z (all ratio/share/premium series on index t)."""
    t = pd.DatetimeIndex(t)
    n = len(t)
    T = np.asarray(T, dtype=float)
    assert T.shape == (n, 8)
    spot = spot.reindex(t) if not spot.index.equals(t) else spot
    premium = premium.reindex(t) if not premium.index.equals(t) else premium
    s = lambda a: pd.Series(a, index=t)
    tb = s(T[:, :4].sum(axis=1))
    ts = s(T[:, 4:].sum(axis=1))
    spot_buy = spot["taker_buy_volume"].astype(float)
    spot_vol = spot["volume"].astype(float)
    spot_sell = spot_vol - spot_buy
    prem_close = premium["close"].astype(float)

    out = {}
    for w in delta_windows:
        sp = _plain_ratio(spot_buy, spot_sell, w)
        pp = _perp_raw_ratio(tb, ts, w)
        out[f"F1_spot_delta_{w}"] = sp
        out[f"F1_perp_minus_spot_{w}"] = pp - sp
    for w in share_windows:
        sv = _rolling_sum(spot_vol, w)
        pv = _rolling_sum(tb + ts, w)
        tot = sv + pv
        out[f"F1_spot_share_{w}"] = (sv / tot).where(tot > 0, np.nan)
    for w in premium_windows:
        out[f"F1_premium_mean_{w}"] = prem_close.rolling(
            w, min_periods=w).mean()
    m24 = prem_close.rolling(24, min_periods=24).mean()
    out["F1_premium_change24"] = m24 - m24.shift(24)
    return pd.DataFrame(out, index=t)


def build_f1(t, T, spot, premium, W=1440, min_periods=1000, **kw):
    raw = f1_raw(t, T, spot, premium, **kw)
    out = pd.DataFrame(index=raw.index)
    for c in raw.columns:
        out[c] = zscore(raw[c], W=W, min_periods=min_periods)
    # Keep the frozen production order when default windows are used.
    if set(out.columns) == set(F1_COLUMNS):
        out = out[list(F1_COLUMNS)]
    return out


# --------------------------------------------------------------------------- F2
def f2_raw(t, pc, T, base, slope_windows=(168, 720), agree_window=720):
    """Raw F2 slopes and AGREE (Pearson, completed pairs only) before Z."""
    t = pd.DatetimeIndex(t)
    n = len(t)
    T = np.asarray(T, dtype=float)
    assert T.shape == (n, 8)
    pc = pd.Series(np.asarray(pc, dtype=float), index=t)
    s = lambda a: pd.Series(a, index=t)
    tb = s(T[:, :4].sum(axis=1))
    ts = s(T[:, 4:].sum(axis=1))
    r1 = np.log(pc).diff(1)
    delta1 = _perp_raw_ratio(tb, ts, 1)

    out = {}
    for w in slope_windows:
        cov = r1.rolling(w, min_periods=w).cov(delta1)
        var = delta1.rolling(w, min_periods=w).var()
        with np.errstate(divide="ignore", invalid="ignore"):
            slope = cov / var
        out[f"F2_slope{w}"] = slope.where(var > 0, np.nan)

    # AGREE: pairs aligned by completion c = j + 24.
    delta24 = _perp_raw_ratio(tb, ts, 24)
    fwd24 = pc.shift(-24) / pc - 1.0  # at j: pc[j+24]/pc[j]-1
    x_al = delta24.shift(24)
    y_al = fwd24.shift(24)
    out["F2_agree"] = x_al.rolling(
        agree_window, min_periods=agree_window).corr(y_al) if agree_window > 1 \
        else x_al.rolling(agree_window).corr(y_al)
    return pd.DataFrame(out, index=t)


def build_f2(t, pc, T, base, W=1440, min_periods=1000,
             slope_windows=(168, 720), agree_window=720):
    t = pd.DatetimeIndex(t)
    raw = f2_raw(t, pc, T, base, slope_windows=slope_windows,
                 agree_window=agree_window)
    out = pd.DataFrame(index=t)
    slopes_z = {}
    for w in slope_windows:
        z = zscore(raw[f"F2_slope{w}"], W=W, min_periods=min_periods)
        slopes_z[w] = z
        out[f"F2_slope{w}"] = z
    agree = raw["F2_agree"]
    out["F2_agree"] = agree
    b = base.reindex(t) if not base.index.equals(t) else base
    for c in ("d_all24", "d_all72", "d_all168", "d_big24", "d_big72",
              "absorb72"):
        out[f"F2_agree_x_{c}"] = agree * b[c].astype(float)
    first_w = slope_windows[0]
    for c in ("d_all24", "d_all72", "d_all168"):
        out[f"F2_slope{first_w}_x_{c}"] = slopes_z[first_w] * b[c].astype(float)
    if set(out.columns) == set(F2_COLUMNS):
        out = out[list(F2_COLUMNS)]
    return out


# --------------------------------------------------------------------------- F3
def _f3_compute(t, pc, vol, profiles, b_min, b_max,
                windows=(24, 72, 168), bucket_offset=5.0):
    """Rolling bucketed sums -> raw distances (clipped) and raw shares."""
    t = pd.DatetimeIndex(t)
    n = len(t)
    pc_arr = np.asarray(pc, dtype=float)
    vol_arr = np.asarray(vol, dtype=float)
    b_min = int(b_min)
    b_max = int(b_max)
    assert b_min % 10 == 0 and b_max % 10 == 0
    B = (b_max - b_min) // 10 + 1
    grid_prices = b_min + 10.0 * np.arange(B) + float(bucket_offset)
    wlist = tuple(windows)
    win_buy = {w: np.zeros(B, dtype=np.float64) for w in wlist}
    win_sell = {w: np.zeros(B, dtype=np.float64) for w in wlist}
    tot_buy = {w: 0.0 for w in wlist}
    tot_sell = {w: 0.0 for w in wlist}
    wsum_buy = {w: 0.0 for w in wlist}
    wsum_sell = {w: 0.0 for w in wlist}
    cols = {}
    for w in wlist:
        cols[f"F3_dist_buy_{w}"] = np.full(n, np.nan)
        cols[f"F3_dist_sell_{w}"] = np.full(n, np.nan)
        cols[f"F3_buy_above_{w}"] = np.full(n, np.nan)
        cols[f"F3_sell_below_{w}"] = np.full(n, np.nan)
        cols[f"F3_buy_minus_sell_{w}"] = np.full(n, np.nan)

    empty = np.array([], dtype=np.int64)
    for i in range(n):
        prof = profiles[i] if i < len(profiles) else (empty, empty, empty)
        idx, bv, sv = prof
        idx = np.asarray(idx, dtype=np.int64)
        bv = np.asarray(bv, dtype=np.float64)
        sv = np.asarray(sv, dtype=np.float64)
        has = idx.size > 0
        prices_here = grid_prices[idx] if has else None
        for w in wlist:
            if has:
                win_buy[w][idx] += bv
                win_sell[w][idx] += sv
                tot_buy[w] += float(bv.sum())
                tot_sell[w] += float(sv.sum())
                wsum_buy[w] += float((prices_here * bv).sum())
                wsum_sell[w] += float((prices_here * sv).sum())
            if i >= w:
                pj = profiles[i - w]
                ij = np.asarray(pj[0], dtype=np.int64)
                if ij.size > 0:
                    bj = np.asarray(pj[1], dtype=np.float64)
                    sj = np.asarray(pj[2], dtype=np.float64)
                    pj_prices = grid_prices[ij]
                    win_buy[w][ij] -= bj
                    win_sell[w][ij] -= sj
                    tot_buy[w] -= float(bj.sum())
                    tot_sell[w] -= float(sj.sum())
                    wsum_buy[w] -= float((pj_prices * bj).sum())
                    wsum_sell[w] -= float((pj_prices * sj).sum())
            if i + 1 < w:
                continue
            price_i = pc_arr[i]
            dv = vol_arr[i] * np.sqrt(24.0)
            if np.isfinite(price_i):
                if tot_buy[w] > 0.0:
                    avg_b = wsum_buy[w] / tot_buy[w]
                    if np.isfinite(dv) and dv > 0.0 and np.isfinite(avg_b):
                        cols[f"F3_dist_buy_{w}"][i] = float(
                            np.clip((price_i - avg_b) / dv, -6.0, 6.0))
                    k_above = int(np.searchsorted(grid_prices, price_i,
                                                  side="right"))
                    cols[f"F3_buy_above_{w}"][i] = float(
                        win_buy[w][k_above:].sum() / tot_buy[w])
                if tot_sell[w] > 0.0:
                    avg_s = wsum_sell[w] / tot_sell[w]
                    if np.isfinite(dv) and dv > 0.0 and np.isfinite(avg_s):
                        cols[f"F3_dist_sell_{w}"][i] = float(
                            np.clip((price_i - avg_s) / dv, -6.0, 6.0))
                    k_below = int(np.searchsorted(grid_prices, price_i,
                                                  side="left"))
                    cols[f"F3_sell_below_{w}"][i] = float(
                        win_sell[w][:k_below].sum() / tot_sell[w])
                ba = cols[f"F3_buy_above_{w}"][i]
                sb = cols[f"F3_sell_below_{w}"][i]
                if np.isfinite(ba) and np.isfinite(sb):
                    cols[f"F3_buy_minus_sell_{w}"][i] = float(ba - sb)
    return pd.DataFrame(cols, index=t)


def build_f3_from_profiles(t, pc, vol, profiles, b_min, b_max,
                           W=1440, min_periods=1000,
                           windows=(24, 72, 168), bucket_offset=5.0):
    """Build F3 from pre-aggregated hourly profiles (idx, buy, sell)."""
    t = pd.DatetimeIndex(t)
    raw = _f3_compute(t, pc, vol, profiles, b_min, b_max,
                      windows=windows, bucket_offset=bucket_offset)
    out = pd.DataFrame(index=t)
    for w in windows:
        out[f"F3_dist_buy_{w}"] = raw[f"F3_dist_buy_{w}"]
        out[f"F3_dist_sell_{w}"] = raw[f"F3_dist_sell_{w}"]
        for c in ("buy_above", "sell_below", "buy_minus_sell"):
            x = raw[f"F3_{c}_{w}"]
            mean = x.rolling(W, min_periods=min_periods).mean()
            out[f"F3_{c}_{w}"] = x - mean
    if set(out.columns) == set(F3_COLUMNS):
        out = out[list(F3_COLUMNS)]
    return out


def _aggregate_profiles(n, hour_idx, bucket, buy, sell):
    hour_idx = np.asarray(hour_idx, dtype=np.int64)
    bucket = np.asarray(bucket, dtype=np.int64)
    buy = np.asarray(buy, dtype=np.float64)
    sell = np.asarray(sell, dtype=np.float64)
    if bucket.size:
        assert np.all(bucket % 10 == 0), "buckets must be $10 steps"
        b_min = int(bucket.min())
        b_max = int(bucket.max())
    else:
        b_min, b_max = 0, 0
    df = pd.DataFrame({"h": hour_idx, "b": bucket, "buy": buy, "sell": sell})
    agg = df.groupby(["h", "b"], sort=True)[["buy", "sell"]].sum()
    profiles = [(np.array([], dtype=np.int64),
                 np.array([], dtype=np.float64),
                 np.array([], dtype=np.float64)) for _ in range(n)]
    if len(agg):
        hs = agg.index.get_level_values(0).to_numpy()
        bs = agg.index.get_level_values(1).to_numpy()
        idx = (bs - b_min) // 10
        bvals = agg["buy"].to_numpy(dtype=np.float64)
        svals = agg["sell"].to_numpy(dtype=np.float64)
        boundaries = np.r_[0, np.flatnonzero(np.diff(hs) != 0) + 1, len(hs)]
        for a, b in zip(boundaries[:-1], boundaries[1:]):
            h = int(hs[a])
            if 0 <= h < n:
                profiles[h] = (idx[a:b].astype(np.int64),
                               bvals[a:b], svals[a:b])
    return profiles, b_min, b_max


def f3_raw(t, pc, vol, hour_idx, bucket, buy, sell,
           windows=(24, 72, 168), bucket_offset=5.0):
    """Brute/raw F3 shares and clipped distances (shares not yet centred)."""
    t = pd.DatetimeIndex(t)
    n = len(t)
    profiles, b_min, b_max = _aggregate_profiles(n, hour_idx, bucket, buy, sell)
    return _f3_compute(t, pc, vol, profiles, b_min, b_max,
                       windows=windows, bucket_offset=bucket_offset)


def build_f3(t, pc, vol, hour_idx, bucket, buy, sell,
             W=1440, min_periods=1000, windows=(24, 72, 168),
             bucket_offset=5.0):
    t = pd.DatetimeIndex(t)
    n = len(t)
    profiles, b_min, b_max = _aggregate_profiles(n, hour_idx, bucket, buy, sell)
    return build_f3_from_profiles(t, pc, vol, profiles, b_min, b_max,
                                  W=W, min_periods=min_periods,
                                  windows=windows, bucket_offset=bucket_offset)


# ------------------------------------------------------------------- Step 1
def years_above_count(family_annuals, base_annuals):
    a = np.asarray(family_annuals, dtype=float)
    b = np.asarray(base_annuals, dtype=float)
    return int(np.sum(a > b))


def family_passes(metrics, base_metrics, pval, years_above):
    return bool(
        float(metrics["sharpe"]) >= float(base_metrics["sharpe"]) + 0.05
        and float(pval) <= 0.20
        and int(years_above) >= 2
    )


def month_block_bootstrap_p(daily_diff, dates, n_draws=10000, seed=20261225):
    """Month-block bootstrap one-sided p of the daily net difference."""
    x = np.asarray(daily_diff, dtype=float)
    d = pd.DatetimeIndex(pd.to_datetime(dates))
    mo = (d.year.to_numpy() * 12 + d.month.to_numpy())
    uniq = np.unique(mo)
    sums = np.array([x[mo == m].sum() for m in uniq], dtype=float)
    counts = np.array([(mo == m).sum() for m in uniq], dtype=float)
    rng = np.random.default_rng(int(seed))
    idx = rng.integers(0, len(uniq), size=(int(n_draws), len(uniq)))
    stat = sums[idx].sum(axis=1) / counts[idx].sum(axis=1) * AN / 100.0
    p = (1.0 + float(np.sum(stat <= 0.0))) / (int(n_draws) + 1.0)
    observed = float(x.sum() / x.size * AN / 100.0)
    return p, observed


def selection_decision(passed, base_A, combo_metrics,
                       required_extra=0.05):
    """Apply the protocol combination rule given the passing family names."""
    passed = list(passed)
    if len(passed) == 0:
        return {"candidate": None, "selected": False,
                "verdict": "NO IMPROVEMENT"}
    if len(passed) == 1:
        return {"candidate": passed[0], "selected": True, "verdict": None}
    ok = (combo_metrics is not None
          and float(combo_metrics["sharpe"])
          >= float(base_A["sharpe"]) + float(required_extra))
    if ok:
        return {"candidate": "combination", "selected": True, "verdict": None}
    return {"candidate": None, "selected": False,
            "verdict": "NO IMPROVEMENT"}


# ------------------------------------------------------------------- Step 2
def gate_c1(cand_sharpe, base_sharpe, cand_annual, base_annual):
    return bool(float(cand_sharpe) >= float(base_sharpe) + 0.10
                and float(cand_annual) >= float(base_annual))


def gate_c2(subwindow_annual):
    return bool(float(subwindow_annual) >= -4.4)


def gate_c3(cand_drawdown, base_drawdown):
    return bool(float(cand_drawdown) <= float(base_drawdown))


def gate_c4(p_value):
    return bool(float(p_value) <= 0.10)


def gate_c5(annual_after_5ep):
    return bool(float(annual_after_5ep) > 3.38)


def verdict_v7(gates):
    if gates is None:
        return "NO IMPROVEMENT"
    g = {k: bool(v) for k, v in gates.items()}
    if all(g.get(k, False) for k in ("C1", "C2", "C3", "C4", "C5")):
        return "IMPROVES"
    if g.get("C1", False) and g.get("C4", False) and \
            sum(g.get(k, False) for k in ("C2", "C3", "C5")) >= 1:
        return "PROMISING"
    return "NOT CONFIRMED"


def circular_shift_days(n_days, n_draws=40, min_days=30, seed=20261225):
    low = int(min_days)
    high = int(n_days) - int(min_days)
    if high < low:
        raise ValueError("window too short for the declared minimum shift")
    rng = np.random.default_rng(int(seed))
    return rng.integers(low, high + 1, size=int(n_draws))


def c4_p_value(observed, fake_sharpes):
    null = np.asarray(fake_sharpes, dtype=float)
    null = null[np.isfinite(null)]
    return float((1.0 + float(np.sum(null >= observed))) / (len(null) + 1.0))


# ------------------------------------------------------------------- Order
def write_selection(path, selection, timestamp=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(selection)
    payload["timestamp"] = (
        timestamp if timestamp is not None
        else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    tmp = path.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(path)
    return payload


def load_selection_checked(path):
    path = Path(path)
    if not path.exists():
        raise OrderViolation(f"selection file missing: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise OrderViolation(f"unreadable selection file {path}: {exc}") from exc
    if not isinstance(payload, dict) or "chosen" not in payload:
        raise OrderViolation("selection file lacks chosen field")
    ts = payload.get("timestamp")
    if not isinstance(ts, str) or not ts.strip():
        raise OrderViolation("selection file lacks a timestamp")
    return payload


def run_after_selection(selection_path, compute_fn, *args, **kwargs):
    load_selection_checked(selection_path)
    return compute_fn(*args, **kwargs)
