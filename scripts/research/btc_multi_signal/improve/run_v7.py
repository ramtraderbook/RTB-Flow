"""Preregistered V7 reasoned-information study runner.

Order enforced in code:
  1. protocol hash check; reproduce frozen B and one retrained base_dom month;
  2. build/check features (causal proof, brute-force F3 check); train A base/families;
     write timestamped selection.json; stop on reproduction failure;
  3. only after a valid selection file exists: B family descriptives, candidate,
     gates C1-C5, attr.py contributions, correlation and results.json.

Resumable per run: prediction parquet files already present are loaded and reused.
One fit at a time, LightGBM n_jobs=4, process priority BELOW_NORMAL verified.
"""

# NOTE: BLAS thread env is deliberately NOT overridden: the frozen pred_v3 ridge
# (sklearn, float32) is not bit-identical under OPENBLAS_NUM_THREADS=4 (1.9e-6
# difference), while the reference was produced with the venv default. LightGBM
# is capped at n_jobs=4 inside stress.train.fit_gbm; process priority is BELOW_NORMAL.
import os

import ctypes
import gc
import hashlib
import json
import re
import shutil
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
STRESS = HERE.parent / "stress"
DROUGHT = HERE.parent / "drought"
for _p in (str(HERE), str(STRESS), str(DROUGHT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import improve_core as ic  # noqa: E402
import drought_core as dc  # noqa: E402
import evaluate as ev  # noqa: E402
import features as ft  # noqa: E402
import pipeline as pl  # noqa: E402
import train as tr  # noqa: E402

RESEARCH = Path("D:/RTB-Flow/results/multi_signal")
OUT = RESEARCH / "improve" / "v7"
DATA = Path("D:/RTB-Flow/results/research_data/btcusdt")
DOM_PATH = RESEARCH / "dom_hourly.parquet"
SPOT_PATH = DATA / "spot_klines_1h.parquet"
PREM_PATH = DATA / "premium_index_1h.parquet"
FP_DIR = DATA / "footprint_1m"
SEL_PATH = OUT / "selection.json"
LOG_PATH = OUT / "run.log"
FEAT_PATH = OUT / "features.parquet"
FEAT_META = OUT / "features_meta.json"

EXPECTED_B = dict(annual=19.321, sharpe=1.3163, drawdown=26.291)
TOL = 0.01
COST = 6.5
AN = ev.AN
T0_MS = int(pd.Timestamp("2020-01-01").value // 1_000_000)
HORIZONS = (8, 24, 72)
A_MS = pd.date_range("2021-01-01", "2023-12-01", freq="MS")
B_MS = tr.MONTH_STARTS
ATTR_MS = pd.date_range("2021-01-01", "2026-12-01", freq="MS")

_LOG_FH = None


def log(*a):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} " + " ".join(str(x) for x in a)
    print(line, flush=True)
    if _LOG_FH is not None:
        _LOG_FH.write(line + "\n")
        _LOG_FH.flush()


def set_low_priority():
    info = {"platform": sys.platform}
    try:
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.SetPriorityClass.restype = wintypes.BOOL
        k32.GetPriorityClass.argtypes = [wintypes.HANDLE]
        k32.GetPriorityClass.restype = wintypes.DWORD
        ok = k32.SetPriorityClass(k32.GetCurrentProcess(), 0x4000)
        cls = int(k32.GetPriorityClass(k32.GetCurrentProcess()))
        info.update({"api": "windows", "set": bool(ok), "class_hex": hex(cls),
                     "below_normal_verified": bool(ok and cls == 0x4000)})
    except Exception as exc:  # pragma: no cover
        info.update({"api": "fallback", "set": False, "error": repr(exc),
                     "below_normal_verified": False})
        try:
            os.nice(10)
            info["nice"] = os.nice(0)
        except Exception:
            pass
    log("priority:", json.dumps(info))
    return info


def _strip(m):
    return {k: float(v) for k, v in m.items() if k not in ("pnl", "position", "R", "fu", "pc", "idx", "nx")}


def save_json(path, obj):
    path = Path(path)
    tmp = path.with_suffix(".tmp.json")
    tmp.write_text(json.dumps(obj, indent=2, default=float), encoding="utf-8")
    tmp.replace(path)


def save_parquet(df, path):
    path = Path(path)
    tmp = path.with_suffix(".tmp.parquet")
    df.to_parquet(tmp)
    tmp.replace(path)


def check_protocol():
    proto = HERE.parent / "reference" / "PROTOCOL_V7_IMPROVE.md"
    h = hashlib.sha256(proto.read_bytes()).hexdigest()
    sealed_text = (RESEARCH / "PROTOCOL_V7_IMPROVE.sha256").read_text(encoding="utf-8")
    m = re.search(r"\b[0-9a-fA-F]{64}\b", sealed_text)
    sealed = m.group(0).lower() if m else ""
    ok = (h == sealed and h == "78669041cae57aae43866949302115972a7a72528b945e7a5c07947db084f15b")
    log(f"protocol sha256 {h}; sealed {sealed}; match={ok}")
    if not ok:
        raise SystemExit("protocol hash mismatch: STOP")
    return h


def data_checks(z, t, spot_raw, prem_raw):
    out = {"hourly": {"n": int(len(t)), "first": str(t[0]), "last": str(t[-1]),
                      "pc_nan": int(np.isnan(z["pc"]).sum()),
                      "o5_nan": int(np.isnan(z["o5"]).sum()),
                      "T_finite": bool(np.isfinite(z["T"]).all()),
                      "M_finite": bool(np.isfinite(z["M"]).all())}}
    for nm, d in (("spot_klines_1h", spot_raw), ("premium_index_1h", prem_raw)):
        ot = d["open_time"].astype("int64")
        idx = ((ot - T0_MS) // 3_600_000).to_numpy()
        inside = (idx >= 0) & (idx < len(t))
        missing = int(len(t) - len(np.unique(idx[inside])))
        last_open = pd.Timestamp(int(ot.iloc[-1]), unit="ms", tz="UTC")
        last_close = pd.Timestamp(int(d["close_time"].iloc[-1]), unit="ms", tz="UTC")
        out[nm] = {
            "rows": int(len(d)), "duplicates": int(ot.duplicated().sum()),
            "monotonic": bool(ot.is_monotonic_increasing),
            "missing_hours_in_hourly": missing,
            "first_open": str(pd.Timestamp(int(ot.iloc[0]), unit="ms", tz="UTC")),
            "last_open": str(last_open),
            "last_close_minus_open_ms": int(d["close_time"].iloc[-1] - ot.iloc[-1]),
            "last_complete_hour": bool(int(d["close_time"].iloc[-1] - ot.iloc[-1]) == 3_599_999),
            "nan_columns": [c for c in d.columns if bool(d[c].isna().any())],
        }
    # footprint daily coverage in the hourly range
    d0 = date(2020, 1, 1)
    d1 = date(2026, 12, 18)
    miss = []
    cur = d0
    total = 0
    while cur <= d1:
        total += 1
        if not (FP_DIR / f"{cur}.fp.parquet").exists():
            miss.append(str(cur))
        cur += timedelta(days=1)
    out["footprint_1m"] = {"days_expected": total, "missing_days": miss,
                           "last_day_used": str(d1)}
    return out


def load_footprint_profiles(t):
    """Read daily 1m footprint files and build hourly sparse profiles."""
    n = len(t)
    profiles = [None] * n
    cur = date(2020, 1, 1)
    d1 = date(2026, 12, 18)
    b_min = 10 ** 12
    b_max = -1
    t_start = time.time()
    empty = (np.array([], dtype=np.int32), np.array([], dtype=np.float64),
             np.array([], dtype=np.float64))
    days = 0
    while cur <= d1:
        path = FP_DIR / f"{cur}.fp.parquet"
        if not path.exists():
            raise RuntimeError(f"missing footprint file {path}")
        f = pd.read_parquet(path, columns=["minute_ms", "bucket", "buy", "sell"])
        h = ((f["minute_ms"].astype("int64").to_numpy() - T0_MS) // 3_600_000)
        b = f["bucket"].astype("int64").to_numpy()
        g = pd.DataFrame({"h": h, "b": b,
                          "buy": f["buy"].to_numpy(dtype=np.float64),
                          "sell": f["sell"].to_numpy(dtype=np.float64)})
        g = g.groupby(["h", "b"], sort=True)[["buy", "sell"]].sum()
        if len(g):
            hs = g.index.get_level_values(0).to_numpy()
            bs = g.index.get_level_values(1).to_numpy()
            bv = g["buy"].to_numpy(dtype=np.float64)
            sv = g["sell"].to_numpy(dtype=np.float64)
            b_min = min(b_min, int(bs.min()))
            b_max = max(b_max, int(bs.max()))
            bounds = np.r_[0, np.flatnonzero(np.diff(hs) != 0) + 1, len(hs)]
            for a, bnd in zip(bounds[:-1], bounds[1:]):
                hh = int(hs[a])
                if 0 <= hh < n:
                    profiles[hh] = (bs[a:bnd].astype(np.int32),
                                    bv[a:bnd].copy(), sv[a:bnd].copy())
        days += 1
        cur += timedelta(days=1)
        if days % 200 == 0:
            log(f"  footprint days read {days} elapsed={time.time()-t_start:.1f}s")
    assert b_min % 10 == 0 and b_max % 10 == 0
    for i in range(n):
        if profiles[i] is None:
            profiles[i] = empty
        else:
            bks, bv, sv = profiles[i]
            profiles[i] = (((bks - b_min) // 10).astype(np.int32), bv, sv)
    log(f"footprint profiles built: {days} days, bucket grid {b_min}..{b_max} "
        f"({(b_max-b_min)//10+1} buckets), {time.time()-t_start:.1f}s")
    return profiles, int(b_min), int(b_max)


def load_footprint_raw(start_hour, end_hour):
    """Load raw 1m footprint rows for absolute hourly rows [start_hour, end_hour]."""
    start_ms = T0_MS + int(start_hour) * 3_600_000
    end_ms = T0_MS + (int(end_hour) + 1) * 3_600_000
    d_start = datetime.utcfromtimestamp(start_ms / 1000).date()
    d_end = datetime.utcfromtimestamp((end_ms - 1) / 1000).date()
    parts = []
    cur = d_start
    while cur <= d_end:
        f = pd.read_parquet(FP_DIR / f"{cur}.fp.parquet",
                            columns=["minute_ms", "bucket", "buy", "sell"])
        mm = f["minute_ms"].astype("int64").to_numpy()
        m = (mm >= start_ms) & (mm < end_ms)
        if m.any():
            h = ((mm[m] - T0_MS) // 3_600_000)
            parts.append(pd.DataFrame({
                "h": h, "bucket": f["bucket"].to_numpy()[m].astype(np.int64),
                "buy": f["buy"].to_numpy()[m].astype(np.float64),
                "sell": f["sell"].to_numpy()[m].astype(np.float64)}))
        cur += timedelta(days=1)
        if len(parts) > 100:
            parts = [pd.concat(parts, ignore_index=True)]
    raw = pd.concat(parts, ignore_index=True)
    raw = raw.sort_values("h", kind="mergesort").reset_index(drop=True)
    return raw


def brute_force_f3_check(t, pc, vol, F3_orig):
    """Independent direct-slice brute force of F3 at two random-like hours."""
    times = ["2021-06-15 12:00", "2025-02-10 08:00"]
    details = []
    max_all = 0.0
    for tss in times:
        ts = pd.Timestamp(tss)
        i = int(np.flatnonzero(t == ts)[0])
        start_i = i - 1439 - 168
        raw = load_footprint_raw(start_i, i)
        hours = raw["h"].to_numpy() - start_i
        bks = raw["bucket"].to_numpy().astype(np.float64)
        buys = raw["buy"].to_numpy()
        sells = raw["sell"].to_numpy()
        prices = bks + 5.0
        pc_sub = np.asarray(pc, dtype=float)[start_i:i + 1]
        vol_sub = np.asarray(vol, dtype=float)[start_i:i + 1]
        # boundaries of sorted hours for direct slice
        order = np.argsort(hours, kind="mergesort")
        hours_s = hours[order]
        buys_s = buys[order]
        sells_s = sells[order]
        prices_s = prices[order]
        L = len(pc_sub)
        # rows whose raw windows are valid (>= w) -> compute raw shares for last 1440
        raw_cols = {w: {c: np.full(1440, np.nan) for c in
                        ("dist_buy", "dist_sell", "buy_above", "sell_below",
                         "buy_minus_sell")} for w in (24, 72, 168)}
        lo_row = L - 1440
        for r in range(lo_row, L):
            pi = pc_sub[r]
            dv = vol_sub[r] * np.sqrt(24.0)
            for w in (24, 72, 168):
                a = int(np.searchsorted(hours_s, r - w + 1, side="left"))
                bnd = int(np.searchsorted(hours_s, r, side="right"))
                if bnd <= a or bnd - a < 1:
                    continue
                b_px = prices_s[a:bnd]
                b_buy = buys_s[a:bnd]
                b_sell = sells_s[a:bnd]
                tb = float(b_buy.sum())
                tsell = float(b_sell.sum())
                j = r - lo_row
                if tb > 0:
                    avg_b = float((b_px * b_buy).sum() / tb)
                    if np.isfinite(dv) and dv > 0:
                        raw_cols[w]["dist_buy"][j] = float(
                            np.clip((pi - avg_b) / dv, -6, 6))
                    raw_cols[w]["buy_above"][j] = float(
                        b_buy[b_px > pi].sum() / tb)
                if tsell > 0:
                    avg_s = float((b_px * b_sell).sum() / tsell)
                    if np.isfinite(dv) and dv > 0:
                        raw_cols[w]["dist_sell"][j] = float(
                            np.clip((pi - avg_s) / dv, -6, 6))
                    raw_cols[w]["sell_below"][j] = float(
                        b_sell[b_px < pi].sum() / tsell)
                ba = raw_cols[w]["buy_above"][j]
                sb = raw_cols[w]["sell_below"][j]
                if np.isfinite(ba) and np.isfinite(sb):
                    raw_cols[w]["buy_minus_sell"][j] = ba - sb
        sample = {"time": tss, "row": i}
        for w in (24, 72, 168):
            for c in ("dist_buy", "dist_sell", "buy_above", "sell_below",
                      "buy_minus_sell"):
                stored = float(F3_orig[f"F3_{c}_{w}"].iloc[i])
                if c.startswith("dist_"):
                    brute = float(raw_cols[w][c][-1])
                else:
                    arr = raw_cols[w][c]
                    fin = np.isfinite(arr)
                    if fin.sum() >= 1000:
                        mean = float(np.nanmean(arr))  # 1440-window mean
                        brute = float(arr[-1] - mean)
                    else:
                        brute = float("nan")
                nan_bad = bool(np.isnan(stored) != np.isnan(brute))
                diff = 0.0 if (np.isnan(stored) and np.isnan(brute)) else (
                    float(abs(stored - brute)) if not nan_bad else float("inf"))
                max_all = max(max_all, diff)
                sample[f"F3_{c}_{w}"] = {"stored": stored, "brute": brute,
                                          "abs_diff": diff, "nan_bad": nan_bad}
        fin_vals = [v["abs_diff"] for k, v in sample.items()
                    if isinstance(v, dict) and np.isfinite(v["abs_diff"])]
        sample["max_abs_diff"] = float(max(fin_vals) if fin_vals else 0.0)
        sample["nan_mismatch"] = sum(1 for k, v in sample.items()
                                     if isinstance(v, dict) and v["nan_bad"])
        details.append(sample)
    return {"samples": details, "max_abs_diff": float(max_all),
            "pass": bool(max_all <= 1e-7), "tolerance": 1e-7}


def build_or_load_features(z, t, A_orig, Bp, Dm, vol, spot_raw, prem_raw):
    n = len(t)
    expected_cols = (list(Bp.columns) + list(Dm.columns)
                     + list(ic.F1_COLUMNS) + list(ic.F2_COLUMNS)
                     + list(ic.F3_COLUMNS))
    assert len(set(expected_cols)) == len(expected_cols), "duplicate feature names"
    if FEAT_PATH.exists() and FEAT_META.exists():
        try:
            meta = json.loads(FEAT_META.read_text(encoding="utf-8"))
            if meta.get("causality", {}).get("pass") and \
                    meta.get("brute_force_f3", {}).get("pass"):
                df = pd.read_parquet(FEAT_PATH)
                if len(df) == n and list(df.columns) == expected_cols:
                    log("features loaded from cache", FEAT_PATH)
                    return df, meta
        except Exception as exc:
            log("feature cache invalid, rebuilding:", repr(exc))

    t0 = time.time()
    spot_al = ic.align_klines_to_decision(t, spot_raw)
    prem_al = ic.align_klines_to_decision(t, prem_raw)
    F1 = ic.build_f1(t, z["T"], spot_al, prem_al)
    assert F1.shape[1] == 14 and list(F1.columns) == list(ic.F1_COLUMNS)
    F2 = ic.build_f2(t, z["pc"], z["T"], Bp)
    assert F2.shape[1] == 12 and list(F2.columns) == list(ic.F2_COLUMNS)
    profiles, b_min, b_max = load_footprint_profiles(t)
    F3 = ic.build_f3_from_profiles(t, z["pc"], np.asarray(vol), profiles,
                                   b_min, b_max)
    assert F3.shape[1] == 15 and list(F3.columns) == list(ic.F3_COLUMNS)
    log(f"family features built in {time.time()-t0:.1f}s: "
        f"F1={F1.shape} F2={F2.shape} F3={F3.shape}")

    # ---------------- causality proof: corrupt ALL inputs after a date ----------
    t_cut = pd.Timestamp("2024-06-15 12:00")
    k = int(np.flatnonzero(t == t_cut)[0])
    z2 = {key: np.array(z[key], copy=True) for key in z.files}
    arr_keys = ("pc", "hi", "lo", "T", "ext", "F", "M", "o5")
    for key in arr_keys:
        if key in z2:
            if z2[key].ndim == 1:
                z2[key][k + 1:] = -9999.0 if key != "pc" else 1e9
            else:
                z2[key][k + 1:] = 99999.0
    for key in ("lev", "wk"):
        if key in z2:
            day_k = k // 24
            z2[key][day_k + 1:] = 99999.0
    spot2 = spot_al.copy()
    prem2 = prem_al.copy()
    for c in ("volume", "taker_buy_volume"):
        spot2.iloc[k + 1:, spot2.columns.get_loc(c)] = 1e9
    prem2.iloc[k + 1:, prem2.columns.get_loc("close")] = 99.0
    profiles2 = list(profiles)
    garbage_idx = np.array([0, 1, 2], dtype=np.int64)
    garbage_b = np.array([1e9, 1e9, 1e9], dtype=np.float64)
    for h in range(k + 1, n):
        profiles2[h] = (garbage_idx, garbage_b, garbage_b)
    dom_df = pd.read_parquet(DOM_PATH)
    dom2 = dom_df.copy()
    dom2.loc[dom2.index > k, :] = 99999.0
    with tempfile.TemporaryDirectory(prefix="rtb_v7_") as td:
        dom2_path = Path(td) / "dom2.parquet"
        dom2.to_parquet(dom2_path)
        A2, Bp2, Dm2, t2, vol2, tb2, ts2 = ft.build_features(
            z2, dom2_path, W=1440)
    F1_2 = ic.build_f1(t, z2["T"], spot2, prem2)
    F2_2 = ic.build_f2(t, z2["pc"], z2["T"], Bp2)
    F3_2 = ic.build_f3_from_profiles(t, z2["pc"], np.asarray(vol2),
                                     profiles2, b_min, b_max)
    blocks = {"base_Bp": (Bp, Bp2), "base_Dm": (Dm, Dm2),
              "F1": (F1, F1_2), "F2": (F2, F2_2), "F3": (F3, F3_2)}
    cause = {"cutoff_time": str(t_cut), "cutoff_row": int(k),
             "corrupted_inputs": "all hourly arrays, DOM, spot/premium, footprint profiles after cutoff",
             "blocks": {}}
    cause_ok = True
    for name, (orig, rec) in blocks.items():
        a = orig.iloc[:k + 1].to_numpy(dtype=float)
        b = rec.iloc[:k + 1].to_numpy(dtype=float)
        nan_mismatch = int(np.sum(np.isnan(a) != np.isnan(b)))
        fin = np.isfinite(a) & np.isfinite(b)
        max_diff = float(np.max(np.abs(a[fin] - b[fin]))) if fin.any() else 0.0
        cause["blocks"][name] = {
            "rows_compared": int(k + 1),
            "nan_mismatch": nan_mismatch,
            "max_abs_diff": max_diff,
            "equal": bool(nan_mismatch == 0 and max_diff <= 1e-12),
        }
        if nan_mismatch != 0 or max_diff > 1e-12:
            cause_ok = False
    cause["pass"] = bool(cause_ok)
    log("causality proof:", json.dumps(cause["blocks"]), "pass", cause_ok)
    if not cause_ok:
        raise RuntimeError("causality proof failed: STOP")

    # ---------------- brute-force F3 check on two hours ------------------------
    t_br = time.time()
    brute = brute_force_f3_check(t, z["pc"], np.asarray(vol), F3)
    log(f"brute-force F3 check: max_abs_diff={brute['max_abs_diff']:.3e} "
        f"pass={brute['pass']} ({time.time()-t_br:.1f}s)")
    if not brute["pass"]:
        raise RuntimeError("brute-force F3 check failed: STOP")

    full = pd.concat([Bp, Dm, F1, F2, F3], axis=1)
    assert list(full.columns) == expected_cols
    meta = {"causality": cause, "brute_force_f3": brute,
            "shapes": {"base": 101, "dom": 31, "F1": 14, "F2": 12, "F3": 15},
            "columns": expected_cols}
    save_parquet(full.astype("float32"), FEAT_PATH)
    save_json(FEAT_META, meta)
    log(f"features saved {FEAT_PATH} shape={full.shape} "
        f"total {time.time()-t0:.1f}s")
    del profiles, profiles2
    gc.collect()
    return full.astype("float32"), meta


def signal_single_seed(Q, prefix):
    def N(x):
        return x / x.rolling(1440, min_periods=168).std()
    out = []
    for h in HORIZONS:
        out.append(N(Q[f"{prefix}|{h}|ridge"]).to_numpy())
        out.append(N(Q[f"{prefix}|{h}|gbm0"]).to_numpy())
    return np.mean(out, axis=0)


def load_or_fit_run(run_key, X, prefix, month_starts, seeds, A_ref, Y):
    path = OUT / f"pred_{run_key}.parquet"
    expected = []
    for h in HORIZONS:
        expected.append(f"{prefix}|{h}|ridge")
        for s in range(seeds):
            expected.append(f"{prefix}|{h}|gbm{s}")
    if path.exists():
        Q = pd.read_parquet(path)
        if len(Q) == len(X) and all(c in Q.columns for c in expected):
            log(f"run {run_key}: loaded cached {path.name}")
            return Q
    t0 = time.time()
    M = X.to_numpy()
    M0 = np.nan_to_num(M)
    ymap = Y
    ridge, gbm = {}, {}
    for h in HORIZONS:
        yv = ymap[h].to_numpy()
        ok = ft.ok_mask_for(A_ref, ymap[h])
        t1 = time.time()
        ridge[h] = tr.fit_ridge(M0, yv, X.index, ok, alpha=5000.0,
                                purge_hours=73, month_starts=month_starts)
        gbm[h] = tr.fit_gbm(M, yv, X.index, ok, purge_hours=73,
                            month_starts=month_starts, seeds=seeds, n_jobs=4)
        log(f"  run {run_key} h={h} done in {time.time()-t1:.1f}s")
    Qd = {}
    for h in HORIZONS:
        Qd[f"{prefix}|{h}|ridge"] = ridge[h]
        for s in range(seeds):
            Qd[f"{prefix}|{h}|gbm{s}"] = gbm[h][s]
    Q = pd.DataFrame(Qd, index=X.index)
    save_parquet(Q, path)
    log(f"run {run_key}: trained/saved in {time.time()-t0:.1f}s -> {path.name}")
    return Q


def eval_run(Q, prefix, z, t, idx, i1, av_full, seeds=5, years=(2021, 2022, 2023)):
    if seeds == 5:
        sig = pl.signal_v3(Q, prefix)
    else:
        sig = signal_single_seed(Q, prefix)
    res = pl.evaluate_signal(sig, z, t, idx, i1, window=1080,
                             cost_bps=COST, offset=1, av_full=av_full)
    x = res["pnl"]
    a, s, d = ev.stats(x)
    yr = t[idx].year.to_numpy()
    ydict = {int(y): float(ev.stats(x[yr == y])[0]) for y in years
             if int((yr == y).sum()) > 0}
    return res, {"annual": float(a), "sharpe": float(s),
                 "drawdown": float(d), "years": ydict}


def subwindow_stats(res, t, idx, start, stop):
    mask = (t[idx] >= pd.Timestamp(start)) & (t[idx] < pd.Timestamp(stop))
    a, s, d = ev.stats(res["pnl"][mask])
    return {"window": [start, stop], "n_decisions": int(mask.sum()),
            "annual": float(a), "sharpe": float(s), "drawdown": float(d)}


def attr_group_contributions(X, t, y72, A_ref, dom_feature_cols):
    from sklearn.linear_model import Ridge
    M0 = np.nan_to_num(X.to_numpy())
    yv = y72.to_numpy()
    ok = ft.ok_mask_for(A_ref, y72)
    dom_cols = set(dom_feature_cols)
    # Determine base+DOM columns by names (X is built from Bp,Dm,+optional families)
    def grp(c):
        if c.startswith("F1_"):
            return "F1 spot/perp"
        if c.startswith("F2_"):
            return "F2 flujo"
        if c.startswith("F3_"):
            return "F3 atrapados"
        if c in dom_cols:
            return "DOM"
        if c.startswith("ret") or c.startswith("pos"):
            return "precio"
        if c.startswith(("rv", "vol")):
            return "volatilidad"
        if c.startswith("x_"):
            return "zonas VP"
        if c.startswith(("d_", "agg", "share")):
            return "delta/footprint"
        if c.startswith("absorb"):
            return "absorcion"
        if c.startswith("fund"):
            return "funding"
        if c.startswith(("oi", "top", "glob")):
            return "OI/ratios"
        return "hora/dia"
    gs = np.array([grp(c) for c in X.columns])
    U = [g for g in ["DOM", "precio", "volatilidad", "zonas VP",
                     "delta/footprint", "absorcion", "funding", "OI/ratios",
                     "hora/dia", "F1 spot/perp", "F2 flujo", "F3 atrapados"]
         if g in set(gs)]
    C = {g: np.full(len(t), np.nan) for g in U}
    for m in ATTR_MS:
        tr_m = ok & (t <= m - pd.Timedelta(hours=73)) & (np.arange(len(t)) % 2 == 0)
        te = (t > m) & (t <= m + pd.offsets.MonthBegin(1))
        if int(tr_m.sum()) < 1000 or not te.any():
            continue
        mm = Ridge(alpha=5000.0).fit(M0[tr_m], yv[tr_m])
        for g in U:
            mask = gs == g
            C[g][te] = M0[te][:, mask] @ mm.coef_[mask]
    C = pd.DataFrame(C, index=t)
    tot = C.sum(axis=1, min_count=1)
    periods = [("21-23", "2021-01-01", "2024-01-01"),
               ("24-01..25-03", "2024-01-01", "2025-04-01"),
               ("SEQUIA", "2025-04-01", "2026-08-01"),
               ("26-08..12", "2026-08-01", "2026-12-12")]
    out = {}
    for g in U + ["TOTAL"]:
        v = tot if g == "TOTAL" else C[g]
        row = {}
        for name, a, b in periods:
            q = (t >= a) & (t < b)
            ic_v = v[q].corr(y72[q], method="spearman")
            wt = (v[q].std() / tot[q].std()) if g != "TOTAL" else 1.0
            row[name] = {"ic": float(ic_v) if np.isfinite(ic_v) else None,
                         "weight": float(wt) if np.isfinite(wt) else None}
        out[g] = row
    return out


def main():
    global _LOG_FH
    OUT.mkdir(parents=True, exist_ok=True)
    _LOG_FH = open(LOG_PATH, "w", encoding="utf-8")
    t_start_all = time.time()
    log("arv V7 reasoned-information study; output", OUT)
    priority_info = set_low_priority()
    proto_hash = check_protocol()
    shutil.copyfile(HERE / "DECISIONS.md", OUT / "DECISIONS.md")
    log("DECISIONS copied to output")

    # ---------------- data load ----------------
    z = np.load(RESEARCH / "hourly.npz")
    Q_v3 = pd.read_parquet(RESEARCH / "pred_v3.parquet")
    t = Q_v3.index
    n = len(t)
    assert n == len(z["pc"]) == 61056
    spot_raw = pd.read_parquet(SPOT_PATH)
    prem_raw = pd.read_parquet(PREM_PATH)
    dchecks = data_checks(z, t, spot_raw, prem_raw)
    log("data checks:", json.dumps(dchecks["hourly"]))
    for nm in ("spot_klines_1h", "premium_index_1h"):
        log(" ", nm, json.dumps(dchecks[nm]))
    log("  footprint", json.dumps(dchecks["footprint_1m"]))
    av_full = pl.vol_scale(z)

    # ---------------- stage 1: reproduction --------------------------------
    idxB, i1B = pl.decision_indices(t, "2024-01-01", "2026-12-15")
    log(f"B window decisions {len(idxB)} i1 {i1B}; A window will be decimalized later")
    sigB = pl.signal_v3(Q_v3, "base_dom")
    baseB_res = pl.evaluate_signal(sigB, z, t, idxB, i1B, window=1080,
                                   cost_bps=COST, offset=1, av_full=av_full)
    baseB_met = {"annual": float(ev.stats(baseB_res["pnl"])[0]),
                 "sharpe": float(ev.stats(baseB_res["pnl"])[1]),
                 "drawdown": float(ev.stats(baseB_res["pnl"])[2])}
    log("frozen B reproduction metrics:", baseB_met,
        "expected", EXPECTED_B)
    bisect = {k: abs(baseB_met[k] - EXPECTED_B[k]) for k in EXPECTED_B}
    log("reproduction diffs:", bisect)
    if any(not np.isfinite(v) or v > TOL for v in bisect.values()):
        raise SystemExit("frozen B reproduction outside tolerance: STOP")
    # Retrained month base_dom for 2024-01 == pred_v3
    t_f0 = time.time()
    A_orig, Bp, Dm, t_feat, vol, tb_f, ts_f = ft.build_features(
        z, DOM_PATH, W=1440)
    assert (t_feat == t).all()
    assert A_orig.shape[1] == 88 and Bp.shape[1] == 101 and Dm.shape[1] == 31
    log(f"base features built in {time.time()-t_f0:.1f}s")
    Y = ft.build_targets(z, t, vol, HORIZONS)
    base_dom = pd.concat([Bp, Dm], axis=1)
    m_test = pd.Timestamp("2024-01-01")
    te_m = (t > m_test) & (t <= m_test + pd.offsets.MonthBegin(1))
    M_bd = base_dom.to_numpy()
    M_bd0 = np.nan_to_num(M_bd)
    month_diffs = {}
    for h in HORIZONS:
        yv = Y[h].to_numpy()
        ok = ft.ok_mask_for(A_orig, Y[h])
        pr = tr.fit_ridge(M_bd0, yv, t, ok, alpha=5000.0, purge_hours=73,
                          month_starts=[m_test])
        pg = tr.fit_gbm(M_bd, yv, t, ok, purge_hours=73,
                        month_starts=[m_test], seeds=5, n_jobs=4)
        month_diffs[f"base_dom|{h}|ridge"] = float(np.nanmax(
            np.abs(pr[te_m] - Q_v3.loc[te_m, f"base_dom|{h}|ridge"].to_numpy())))
        for s in range(5):
            col = f"base_dom|{h}|gbm{s}"
            month_diffs[col] = float(np.nanmax(
                np.abs(pg[s][te_m] - Q_v3.loc[te_m, col].to_numpy())))
    max_month_diff = max(month_diffs.values())
    log("retrained month base_dom 2024-01 max_abs_diff:", max_month_diff,
        f"({time.time()-t_f0:.1f}s total)")
    if not np.isfinite(max_month_diff) or max_month_diff > 1e-9:
        raise SystemExit("base_dom month reproduction mismatch: STOP")
    reproduction = {
        "B_frozen": {**baseB_met, "expected": EXPECTED_B,
                     "abs_diff": bisect, "tolerance": TOL,
                     "window": ["2024-01-01", "2026-12-15"],
                     "n_decisions": int(len(idxB)), "ok": True},
        "one_month_base_dom": {"month": "2024-01", "max_abs_diff": max_month_diff,
                               "tolerance": 1e-9,
                               "per_column": month_diffs, "ok": True},
    }
    save_json(OUT / "reproduction.json", reproduction)

    # ---------------- features + causality + brute -------------------------
    features, fmeta = build_or_load_features(z, t, A_orig, Bp, Dm, vol,
                                             spot_raw, prem_raw)
    F1 = features[list(ic.F1_COLUMNS)]
    F2 = features[list(ic.F2_COLUMNS)]
    F3 = features[list(ic.F3_COLUMNS)]
    base_dom = pd.concat([features[list(Bp.columns)],
                          features[list(Dm.columns)]], axis=1)
    log("features ready:", features.shape)

    # ---------------- stage 2: A only --------------------------------------
    log("stage 2: A models (2021-01-01..2024-01-01)")
    idxA, i1A = pl.decision_indices(t, "2021-01-01", "2024-01-01")
    log(f"A window decisions {len(idxA)} i1 {i1A}")
    A_runs = {}
    X_A_base = features[list(Bp.columns)]
    Q_Abase = load_or_fit_run("A_base", X_A_base, "base", A_MS, 5, A_orig, Y)
    res_Abase, met_Abase = eval_run(Q_Abase, "base", z, t, idxA, i1A,
                                    av_full, seeds=5, years=(2021, 2022, 2023))
    log("A base:", met_Abase)
    A_runs["base"] = met_Abase
    families = {"F1": F1, "F2": F2, "F3": F3}
    base_cols_A = list(Bp.columns)
    fam_metrics_A = {}
    fam_details_A = {}
    for fk in ("F1", "F2", "F3"):
        Xk = pd.concat([features[base_cols_A], features[list(families[fk].columns)]], axis=1)
        Qk = load_or_fit_run(f"A_{fk}", Xk, fk, A_MS, 5, A_orig, Y)
        resk, metk = eval_run(Qk, fk, z, t, idxA, i1A, av_full,
                              seeds=5, years=(2021, 2022, 2023))
        fam_metrics_A[fk] = metk
        # bootstrap p on daily net difference
        datesA = t[idxA].normalize().to_numpy()
        daily_base, uA = ev.daily_sums(res_Abase["pnl"], datesA)
        daily_k, uA2 = ev.daily_sums(resk["pnl"], datesA)
        assert np.array_equal(uA, uA2)
        pval, obs_diff = ic.month_block_bootstrap_p(daily_k - daily_base, uA)
        yb = [met_Abase["years"][str(y)] if str(y) in met_Abase["years"]
              else met_Abase["years"][y] for y in (2021, 2022, 2023)]
        yk = [metk["years"][str(y)] if str(y) in metk["years"]
              else metk["years"][y] for y in (2021, 2022, 2023)]
        ya = ic.years_above_count(yk, yb)
        passed = ic.family_passes(metk, met_Abase, pval, ya)
        fam_details_A[fk] = {
            "metrics": metk, "bootstrap_p": float(pval),
            "observed_daily_diff_annual_pct": float(obs_diff),
            "years_above": int(ya), "years_family": yk, "years_base": yb,
            "pass": bool(passed),
        }
        log(f"A {fk}: annual={metk['annual']:.4f} sharpe={metk['sharpe']:.4f} "
            f"dd={metk['drawdown']:.4f} p={pval:.4f} years_above={ya} pass={passed}")
    passed_fams = [fk for fk in ("F1", "F2", "F3")
                   if fam_details_A[fk]["pass"]]
    combo_met = None
    combo_detail = None
    if len(passed_fams) > 1:
        cols = list(Bp.columns)
        for fk in passed_fams:
            cols += list(families[fk].columns)
        Xc = features[cols]
        Qc = load_or_fit_run("A_combo", Xc, "combo", A_MS, 5, A_orig, Y)
        resc, metc = eval_run(Qc, "combo", z, t, idxA, i1A, av_full,
                              seeds=5, years=(2021, 2022, 2023))
        datesA = t[idxA].normalize().to_numpy()
        daily_base, uA = ev.daily_sums(res_Abase["pnl"], datesA)
        daily_c, uA2 = ev.daily_sums(resc["pnl"], datesA)
        pc_, obs_c = ic.month_block_bootstrap_p(daily_c - daily_base, uA2)
        combo_met = metc
        combo_detail = {"metrics": metc, "bootstrap_p": float(pc_),
                        "observed_daily_diff_annual_pct": float(obs_c)}
        log(f"A combination {passed_fams}: annual={metc['annual']:.4f} "
            f"sharpe={metc['sharpe']:.4f} dd={metc['drawdown']:.4f} p={pc_:.4f}")
    decision = ic.selection_decision(passed_fams, met_Abase, combo_met)
    candidate = decision["candidate"]
    selection_payload = {
        "chosen": candidate,
        "candidate": candidate,
        "passed_families": passed_fams,
        "selected": bool(decision["selected"]),
        "verdict_if_no_candidate": decision.get("verdict"),
        "base_A": met_Abase,
        "families_A": {fk: fam_details_A[fk] for fk in ("F1", "F2", "F3")},
        "combination_A": combo_detail,
        "rule": ("family passes if Sharpe >= base+0.05, month-block bootstrap "
                 "one-sided p <= 0.20, annual > base in >=2 of 2021-2023; "
                 "combination needs Sharpe >= base+0.05 when >1 pass"),
    }
    written = ic.write_selection(SEL_PATH, selection_payload)
    log(f"SELECTION written BEFORE any B candidate/descriptive: chosen={candidate} "
        f"passed={passed_fams} timestamp={written['timestamp']} path={SEL_PATH}")

    # ---------------- stage 3: B stage only after selection file ------------
    b_out = {}

    def do_b_stage():
        log("stage 3: B stage (selection verified)")
        # descriptive family models on B (every family, after selection)
        b_tables = {"base_frozen": {
            **baseB_met,
            "years": {int(y): float(ev.stats(baseB_res["pnl"][t[idxB].year.to_numpy() == y])[0])
                      for y in (2024, 2025, 2026)},
            "subwindow_2025_04_2026_07": subwindow_stats(
                baseB_res, t, idxB, "2025-04-01", "2026-08-01"),
        }}
        b_res_cache = {"base_frozen": (baseB_res, baseB_met)}
        b_dom_cols = list(Bp.columns) + list(Dm.columns)
        b_pref = {}
        for fk in ("F1", "F2", "F3"):
            Xk = pd.concat([features[b_dom_cols],
                            features[list(families[fk].columns)]], axis=1)
            Qk = load_or_fit_run(f"B_{fk}", Xk, f"B_{fk}", B_MS, 5, A_orig, Y)
            resk, metk = eval_run(Qk, f"B_{fk}", z, t, idxB, i1B, av_full,
                                  seeds=5, years=(2024, 2025, 2026))
            b_pref[fk] = (Qk, resk, metk, Xk)
            b_tables[fk] = {**metk,
                            "subwindow_2025_04_2026_07": subwindow_stats(
                                resk, t, idxB, "2025-04-01", "2026-08-01")}
            log(f"B descriptive {fk}: annual={metk['annual']:.4f} "
                f"sharpe={metk['sharpe']:.4f} dd={metk['drawdown']:.4f}")
        # candidate evaluation
        cand_res = cand_met = None
        if candidate is not None:
            cand_cols = list(Bp.columns) + list(Dm.columns)
            for fk in passed_fams:
                cand_cols += list(families[fk].columns)
            Xcand = features[cand_cols]
            if len(passed_fams) == 1 and candidate == passed_fams[0]:
                Qcand, rescand, metcand, _ = b_pref[candidate]
                log("B candidate reuses family run", candidate)
            else:
                Qcand = load_or_fit_run("B_candidate", Xcand, "B_candidate",
                                        B_MS, 5, A_orig, Y)
                rescand, metcand = eval_run(Qcand, "B_candidate", z, t,
                                            idxB, i1B, av_full, seeds=5,
                                            years=(2024, 2025, 2026))
            cand_res, cand_met = rescand, metcand
            b_tables["candidate"] = {
                **metcand,
                "subwindow_2025_04_2026_07": subwindow_stats(
                    rescand, t, idxB, "2025-04-01", "2026-08-01"),
                "features": [f"base_dom+{'+'.join(passed_fams)}"],
            }
            log(f"B candidate: annual={metcand['annual']:.4f} "
                f"sharpe={metcand['sharpe']:.4f} dd={metcand['drawdown']:.4f}")
            # gates C1-C3 and C5
            c1 = ic.gate_c1(metcand["sharpe"], baseB_met["sharpe"],
                            metcand["annual"], baseB_met["annual"])
            sub = subwindow_stats(rescand, t, idxB, "2025-04-01", "2026-08-01")
            c2 = ic.gate_c2(sub["annual"])
            c3 = ic.gate_c3(metcand["drawdown"], baseB_met["drawdown"])
            x5 = ev.remove_episodes(rescand["pnl"], rescand["position"],
                                    n_best=5, n_worst=0)
            a5, s5, d5 = ev.stats(x5)
            c5 = ic.gate_c5(a5)
            # base after best 5 episodes (descriptive comparison)
            xb5 = ev.remove_episodes(baseB_res["pnl"], baseB_res["position"],
                                     n_best=5, n_worst=0)
            ab5, sb5, db5 = ev.stats(xb5)
            log(f"C1={c1} C2={c2} (sub {sub['annual']:.4f}) C3={c3} "
                f"C5={c5} (after5={a5:.4f} base_after5={ab5:.4f})")
            # C4 one seed real + 40 circular shifts
            log("C4: real one-seed model + 40 circular shifts ...")
            Qreal = load_or_fit_run("C4_real", Xcand, "C4real", B_MS, 1,
                                    A_orig, Y)
            res_real, met_real = eval_run(Qreal, "C4real", z, t, idxB, i1B,
                                          av_full, seeds=1, years=(2024, 2025, 2026))
            log(f"C4 real one-seed: sharpe={met_real['sharpe']:.4f} "
                f"annual={met_real['annual']:.4f}")
            n_days = len(t) // 24
            shifts = ic.circular_shift_days(n_days, n_draws=40, min_days=30,
                                            seed=20261225)
            add_cols = []
            for fk in passed_fams:
                add_cols += list(families[fk].columns)
            fake = []
            for j, kdays in enumerate(shifts):
                shift_rows = int(kdays) * 24
                key = f"C4_shift_{j:02d}"
                path = OUT / f"pred_{key}.parquet"
                pref = f"C4s{j:02d}"
                expected = [f"{pref}|{h}|ridge" for h in HORIZONS] + \
                           [f"{pref}|{h}|gbm0" for h in HORIZONS]
                if path.exists():
                    Qs = pd.read_parquet(path)
                    if len(Qs) != len(Xcand) or not all(c in Qs.columns for c in expected):
                        Qs = None
                else:
                    Qs = None
                if Qs is None:
                    Xs = Xcand.copy()
                    for c in add_cols:
                        Xs[c] = np.roll(Xcand[c].to_numpy(), shift_rows)
                    Qs = load_or_fit_run(key, Xs, pref, B_MS, 1, A_orig, Y)
                res_s, met_s = eval_run(Qs, pref, z, t, idxB, i1B, av_full,
                                        seeds=1, years=(2024, 2025, 2026))
                fake.append({"index": j, "shift_days": int(kdays),
                             "sharpe": met_s["sharpe"],
                             "annual": met_s["annual"]})
                log(f"  C4 shift {j+1}/40 days={int(kdays)} "
                    f"sharpe={met_s['sharpe']:.4f}")
            p4 = ic.c4_p_value(met_real["sharpe"],
                               [f["sharpe"] for f in fake])
            c4 = ic.gate_c4(p4)
            log(f"C4 p={p4:.5f} pass={c4}")
            gates_bool = {"C1": c1, "C2": c2, "C3": c3, "C4": c4, "C5": c5}
            verdict = ic.verdict_v7(gates_bool)
            b_out["gates"] = {
                "C1": {
                    "description": "Sharpe >= base + 0.10 and annual >= base",
                    "candidate_sharpe": metcand["sharpe"],
                    "base_sharpe": baseB_met["sharpe"],
                    "sharpe_plus_0.10": baseB_met["sharpe"] + 0.10,
                    "candidate_annual": metcand["annual"],
                    "base_annual": baseB_met["annual"],
                    "pass": bool(c1)},
                "C2": {"description": "2025-04-01..2026-07-31 annual >= -4.4%/yr",
                       "observed_annual": sub["annual"],
                       "n_decisions": sub["n_decisions"],
                       "threshold": -4.4, "pass": bool(c2)},
                "C3": {"description": "max drawdown <= base drawdown",
                       "candidate_drawdown": metcand["drawdown"],
                       "base_drawdown": baseB_met["drawdown"],
                       "pass": bool(c3)},
                "C4": {
                    "description": "40 circular shifts of added families, one seed, "
                                   "one-sided p of Sharpe <= 0.10",
                    "observed_sharpe_one_seed": met_real["sharpe"],
                    "observed_annual_one_seed": met_real["annual"],
                    "candidate_5seed_sharpe": metcand["sharpe"],
                    "p_one_sided": float(p4),
                    "n_shifts": 40, "seed": 20261225, "min_shift_days": 30,
                    "shifts_days": [int(x) for x in shifts],
                    "fakes": fake,
                    "threshold": 0.10, "pass": bool(c4)},
                "C5": {
                    "description": "annual after removing best 5 episodes > 3.38%",
                    "candidate_annual_after_5_best_episodes": float(a5),
                    "sharpe_after_5": float(s5), "drawdown_after_5": float(d5),
                    "base_annual_after_5_best_episodes": float(ab5),
                    "threshold": 3.38, "pass": bool(c5)},
            }
            b_out["verdict"] = verdict
            b_out["gates_bool"] = gates_bool
        else:
            b_out["gates"] = None
            b_out["verdict"] = "NO IMPROVEMENT"
            b_out["gates_bool"] = None
        b_out["tables"] = b_tables
        # correlation with base profit
        if candidate is not None:
            xc = cand_res["pnl"]
            xb = baseB_res["pnl"]
            b_out["candidate_vs_base_profit_correlation"] = {
                "pearson_per_decision": float(np.corrcoef(xc, xb)[0, 1]),
                "spearman_per_decision": float(pd.Series(xc).corr(
                    pd.Series(xb), method="spearman")),
            }
        # attr.py-style group contributions (reproduce base diagnosis and candidate)
        log("attr.py group contributions: base_dom ...")
        t_attr0 = time.time()
        y72 = Y[72]
        attr_out = {"base_dom": attr_group_contributions(
            pd.concat([features[list(Bp.columns)], features[list(Dm.columns)]],
                      axis=1), t, y72, A_orig, list(Dm.columns))}
        log(f"  base_dom attr done {time.time()-t_attr0:.1f}s")
        if candidate is not None:
            log("attr.py group contributions: candidate ...")
            cols = list(Bp.columns) + list(Dm.columns)
            for fk in passed_fams:
                cols += list(families[fk].columns)
            attr_out["candidate"] = attr_group_contributions(
                features[cols], t, y72, A_orig, list(Dm.columns))
            log(f"  candidate attr done {time.time()-t_attr0:.1f}s")
        b_out["attr_group_contributions"] = attr_out
        return True

    ic.run_after_selection(SEL_PATH, do_b_stage)
    log("selection file verified before B; B stage completed")

    results = {
        "protocol": {"source": str(HERE.parent / "reference" / "PROTOCOL_V7_IMPROVE.md"),
                     "sha256": proto_hash,
                     "sealed_sha256_file": str(RESEARCH / "PROTOCOL_V7_IMPROVE.sha256")},
        "decisions_file": str(HERE / "DECISIONS.md"),
        "machine": {"priority": priority_info, "lightgbm_n_jobs": 4,
                    "blas_env": "venv default (reference-matching)",
                    "omp_threads": os.environ.get("OMP_NUM_THREADS")},
        "data_checks": dchecks,
        "reproduction": reproduction,
        "features": {"path": str(FEAT_PATH), "shape": list(features.shape),
                     "family_counts": {"F1": 14, "F2": 12, "F3": 15},
                     "causality": fmeta["causality"],
                     "brute_force_f3": fmeta["brute_force_f3"]},
        "A": {"window": ["2021-01-01", "2024-01-01"],
              "n_decisions": int(len(idxA)),
              "base": met_Abase,
              "families": {fk: fam_details_A[fk] for fk in ("F1", "F2", "F3")},
              "combination": combo_detail,
              "passed_families": passed_fams},
        "selection": {"path": str(SEL_PATH), **written},
        "B": b_out,
        "verdict": b_out.get("verdict") if candidate is not None else "NO IMPROVEMENT",
        "elapsed_seconds": float(time.time() - t_start_all),
    }
    save_json(OUT / "results.json", results)
    log("wrote results.json; elapsed", round(time.time() - t_start_all, 1), "s")
    log("VERDICT", results["verdict"])
    if _LOG_FH is not None:
        _LOG_FH.close()
        _LOG_FH = None


if __name__ == "__main__":
    main()
