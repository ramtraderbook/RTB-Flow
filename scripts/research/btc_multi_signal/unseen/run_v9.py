"""V9 unseen BTC (spot 2018-2019) study runner.

Order enforced in code:
  1. protocol hash/copy check, BELOW_NORMAL priority verified, fixed plan saved;
  2. Step 1 reproduce frozen v1 base_dom one month vs pred_v3 + frozen headline;
  3. Exam 1 (BACKCAST + WALK-FORWARD, M1/M2/M3 verdict) completed, written
     atomically to exam1.json with timestamp and complete=true;
  4. only after valid exam1.json: Exam 2 (F1/F3/F4 5-seed, F2 200 separate-period
     fakes, p only after all complete), verdict, exam2.json;
  5. descriptives, results.json, final DONE/FAILED log line.

Resumable per run: predictions parquet and one JSON per fake are atomic and
reused only when valid. LightGBM n_jobs=4, one fit at a time.
"""

from __future__ import annotations

import ctypes
import gc
import hashlib
import json
import os
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
for _p in (
    str(HERE),
    str(HERE.parent / "stress"),
    str(HERE.parent / "drought"),
    str(HERE.parent / "improve"),
    str(HERE.parent / "response"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import unseen_core as uc  # noqa: E402
import improve_core as ic  # noqa: E402
import evaluate as ev  # noqa: E402
import features as ft  # noqa: E402
import pipeline as pl  # noqa: E402
import train as trmod  # noqa: E402
import drought_core as dc  # noqa: E402

RESEARCH = Path("D:/RTB-Flow/results/multi_signal")
OUT = RESEARCH / "unseen" / "v9"
PRED_DIR = OUT / "pred"
FAKE_DIR = OUT / "fakes"
LOG_PATH = OUT / "run.log"
PLAN_PATH = OUT / "plan.json"
REPRO_PATH = OUT / "reproduction.json"
EXAM1_PATH = OUT / "exam1.json"
EXAM2_PATH = OUT / "exam2.json"
RESULTS_PATH = OUT / "results.json"
DECISIONS_PATH = HERE / "DECISIONS.md"
REF_PROTO = HERE.parent / "reference" / "PROTOCOL_V9_UNSEEN_BTC.md"
SRC_PROTO = RESEARCH / "PROTOCOL_V9_UNSEEN_BTC.md"
SEALED_SHA = RESEARCH / "PROTOCOL_V9_UNSEEN_BTC.sha256"
EXPECTED_HASH = "24244720ff71911956ced472c2dc4259b03008f41a0d216aa52d67f8ff7b1509"
DOM_PATH = RESEARCH / "dom_hourly.parquet"
COST = 6.5
N_JOBS = 4
HORIZONS = (8, 24, 72)
SEEDS5 = (1, 2, 3, 4, 5)
WF_MONTHS = pd.date_range("2018-01-01", "2019-12-01", freq="MS")
BACK_END = pd.Timestamp("2024-01-01 00:00")
PURGE_H = 73
LOG_FH = None


def utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(*a):
    line = f"{utc()} " + " ".join(str(x) for x in a)
    print(line, flush=True)
    if LOG_FH is not None:
        LOG_FH.write(line + "\n")
        LOG_FH.flush()


def final_line(text):
    print(text, flush=True)
    if LOG_FH is not None:
        LOG_FH.write(text + "\n")
        LOG_FH.flush()


def log_event(payload, completed=None, expected=None):
    if completed is not None and expected is not None:
        uc.assert_no_early_p_value(completed, expected, payload)
    log(json.dumps(payload, default=float))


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
        info["error"] = repr(exc)
        info["below_normal_verified"] = False
    log("priority:", json.dumps(info))
    if not info.get("below_normal_verified"):
        raise RuntimeError(f"below-normal priority not verified: {info}")
    return info


def check_protocol():
    h = hashlib.sha256(REF_PROTO.read_bytes()).hexdigest()
    sealed_text = SEALED_SHA.read_text(encoding="utf-8")
    m = __import__("re").search(r"\b[0-9a-fA-F]{64}\b", sealed_text)
    sealed = m.group(0).lower() if m else ""
    identical = SRC_PROTO.exists() and REF_PROTO.read_bytes() == SRC_PROTO.read_bytes()
    ok = (h == sealed and h == EXPECTED_HASH and identical)
    log(f"protocol sha256 {h}; sealed {sealed}; copy_identical={identical}; "
        f"match={ok}")
    if not ok:
        raise RuntimeError("protocol hash/copy mismatch: STOP")
    return h


# ------------------------------------------------------------------ data state
Z_PERP = Z_SPOT = A_PERP = A_SPOT = F2_PERP = F2_SPOT = None
Y_PERP = Y_SPOT = None
T_PERP = T_SPOT = None
AV_SPOT = AV_PERP = None
IDX_SPOT = I1_SPOT = None
IDX_WF = I1_WF = None
IDX_B = I1_B = None
BASE_COLS = FLOW_COLS = PRICE_COLS = None
PLAN = None
SEED_CACHE = {}


def load_data():
    global Z_PERP, Z_SPOT, A_PERP, A_SPOT, F2_PERP, F2_SPOT
    global Y_PERP, Y_SPOT, T_PERP, T_SPOT, AV_SPOT, AV_PERP
    global IDX_SPOT, I1_SPOT, IDX_WF, I1_WF, IDX_B, I1_B, BASE_COLS
    global FLOW_COLS, PRICE_COLS
    Z_PERP = np.load(RESEARCH / "hourly.npz")
    Qv3 = pd.read_parquet(RESEARCH / "pred_v3.parquet")
    T_PERP = Qv3.index
    n_perp = len(T_PERP)
    assert n_perp == len(Z_PERP["pc"]) == 61056
    A_PERP = uc.build_flow_features(
        T_PERP, Z_PERP["pc"], Z_PERP["hi"], Z_PERP["lo"],
        Z_PERP["T"], Z_PERP["ext"], Z_PERP["lev"], Z_PERP["wk"])
    assert A_PERP.shape[1] == 88
    F2_PERP = uc.build_f2_features(
        T_PERP, Z_PERP["pc"], Z_PERP["T"], A_PERP)
    vol_p = pd.Series(np.log(Z_PERP["pc"]), index=T_PERP).diff().rolling(
        720, min_periods=600).std()
    o5_p = pd.Series(Z_PERP["o5"], index=T_PERP)
    Y_PERP = uc.build_targets(o5_p, vol_p, HORIZONS)
    AV_PERP = pl.vol_scale(Z_PERP)

    Z_SPOT = np.load(OUT / "hourly_spot.npz")
    n_spot = len(Z_SPOT["pc"])
    assert n_spot == 20808
    T_SPOT = pd.date_range("2017-08-17 01:00", periods=n_spot, freq="h")
    A_SPOT = uc.build_flow_features(
        T_SPOT, Z_SPOT["pc"], Z_SPOT["hi"], Z_SPOT["lo"],
        Z_SPOT["T"], Z_SPOT["ext"], Z_SPOT["lev"], Z_SPOT["wk"])
    assert A_SPOT.shape[1] == 88
    F2_SPOT = uc.build_f2_features(
        T_SPOT, Z_SPOT["pc"], Z_SPOT["T"], A_SPOT)
    vol_s = pd.Series(np.log(Z_SPOT["pc"]), index=T_SPOT).diff().rolling(
        720, min_periods=600).std()
    o5_s = pd.Series(Z_SPOT["o5"], index=T_SPOT)
    Y_SPOT = uc.build_targets(o5_s, vol_s, HORIZONS)
    AV_SPOT = pl.vol_scale(Z_SPOT)

    IDX_SPOT, I1_SPOT = pl.decision_indices(T_SPOT, "2018-02-01", "2019-12-29")
    IDX_WF, I1_WF = pl.decision_indices(T_SPOT, "2018-07-01", "2019-12-29")
    IDX_B, I1_B = pl.decision_indices(T_PERP, "2024-01-01", "2026-12-15")
    BASE_COLS = list(A_PERP.columns)
    FLOW_COLS = [c for c in BASE_COLS if c.startswith(
        ("d_all", "d_big", "d_1m", "d_small", "d_big_small", "absorb",
         "agg_lo", "agg_hi", "vol", "share_big"))]
    PRICE_COLS = [c for c in BASE_COLS if c not in set(FLOW_COLS)]
    assert len(FLOW_COLS) + len(PRICE_COLS) == 88
    log(f"data loaded: perp n={n_perp} spot n={n_spot} "
        f"exam_decisions={len(IDX_SPOT)} wf_decisions={len(IDX_WF)} "
        f"B_decisions={len(IDX_B)} F2_cols={F2_SPOT.shape[1]} "
        f"flow_cols={len(FLOW_COLS)} price_cols={len(PRICE_COLS)}")


def build_or_load_plan():
    global PLAN
    n_days_train = int(((T_PERP > pd.Timestamp("2020-01-01 00:00")) &
                        (T_PERP <= pd.Timestamp("2024-01-01 00:00"))).sum()) // 24
    n_days_exam = len(T_SPOT) // 24
    assert n_days_train == 1461 and n_days_exam == 867
    kt, ke = uc.sample_period_shifts(
        n_days_train, n_days_exam, n_draws=uc.F2_DRAWS,
        min_days=uc.F2_MIN_DAYS, seed=uc.SEED)
    plan = {
        "protocol_sha256": EXPECTED_HASH,
        "created_utc": utc(),
        "seed": uc.SEED,
        "m2": {"n_draws": uc.M2_DRAWS,
               "min_decision_shift": uc.M2_MIN_DECISIONS,
               "seed": uc.SEED, "cost_bps": COST},
        "f2": {"n_draws": uc.F2_DRAWS, "min_days": uc.F2_MIN_DAYS,
               "n_days_train": n_days_train, "n_days_exam": n_days_exam,
               "train_shifts_days": kt.tolist(),
               "exam_shifts_days": ke.tolist(),
               "train_segment": "perp t in (2020-01-01 00:00, 2024-01-01 00:00]",
               "exam_segment": "spot full grid 20808 rows (867 days)"},
        "gbm_seeds_5": list(SEEDS5),
        "lightgbm_n_jobs": N_JOBS,
        "thresholds": {"M1_annual_gt": 0.0, "M1_sharpe_ge": 0.5,
                       "M2_p_le": 0.10, "M3_corr_gt": 0.0,
                       "F2_p_le": 0.05},
        "windows": {"exam": ["2018-02-01", "2019-12-29"],
                    "walkforward_test": ["2018-07-01", "2019-12-29"],
                    "walkforward_months": [str(x.date()) for x in WF_MONTHS]},
    }
    if PLAN_PATH.exists():
        old = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
        if old.get("f2", {}).get("train_shifts_days") != kt.tolist() or \
           old.get("f2", {}).get("exam_shifts_days") != ke.tolist():
            raise RuntimeError("existing plan shifts differ: STOP")
        if old.get("protocol_sha256") != EXPECTED_HASH:
            raise RuntimeError("existing plan protocol hash differs: STOP")
        log("plan loaded (fixed before fits):", PLAN_PATH)
        PLAN = old
        return old
    uc.atomic_write_json(PLAN_PATH, plan)
    log("plan saved BEFORE first fit:", PLAN_PATH,
        "train_shift_days_hash=",
        hashlib.sha256(json.dumps(kt.tolist()).encode()).hexdigest()[:16],
        "exam_shift_days_hash=",
        hashlib.sha256(json.dumps(ke.tolist()).encode()).hexdigest()[:16])
    PLAN = plan
    return plan


# ------------------------------------------------------------------ model fits
def expected_cols(prefix, seeds):
    cols = []
    for h in HORIZONS:
        cols.append(f"{prefix}|{h}|ridge")
        for s in range(int(seeds)):
            cols.append(f"{prefix}|{h}|gbm{s}")
    return cols


def _load_cached_Q(name, prefix, seeds):
    path = PRED_DIR / f"pred_{name}.parquet"
    cols = expected_cols(prefix, seeds)
    q = uc.load_valid_predictions(path, len(T_SPOT), cols)
    if q is not None:
        try:
            if not q.index.equals(T_SPOT):
                return None
        except Exception:
            return None
    return q


def fit_backcast_arrays(Xtr, yv, tr_mask, Xpred, seeds):
    """Pooled backcast fit on perpetual rows; returns predictions on Xpred."""
    from sklearn.linear_model import Ridge
    import lightgbm as lgb
    M0tr = np.nan_to_num(Xtr[tr_mask])
    M0pr = np.nan_to_num(Xpred)
    ridge = Ridge(alpha=5000.0).fit(M0tr, yv[tr_mask]).predict(M0pr)
    params = dict(trmod.FROZEN_GBM)
    params["n_jobs"] = N_JOBS
    gbms = []
    for sd in range(int(seeds)):
        gbms.append(
            lgb.LGBMRegressor(random_state=sd + 1, **params)
            .fit(Xtr[tr_mask], yv[tr_mask]).predict(Xpred))
    return ridge, gbms


def backcast_mask(ok, seeds=5):
    idx_p = np.arange(len(T_PERP))
    return (ok & (idx_p % 2 == 0) &
            (T_PERP <= BACK_END - pd.Timedelta(hours=PURGE_H)))


def fit_or_load_backcast(name, prefix, X_train_cols, X_spot_cols,
                         seeds=5, train_arrays=None, spot_arrays=None):
    cached = _load_cached_Q(name, prefix, seeds)
    if cached is not None:
        log(f"run {name} completed (cached) elapsed=0.0s")
        return cached
    t0 = time.time()
    if train_arrays is None:
        Xtr = X_train_cols.to_numpy(dtype=np.float32)
        Xsp = X_spot_cols.to_numpy(dtype=np.float32)
    else:
        Xtr, Xsp = train_arrays, spot_arrays
    out = {}
    for h in HORIZONS:
        yv = Y_PERP[h].to_numpy()
        ok = uc.ok_mask_for(A_PERP["ret168"].to_numpy(), Y_PERP[h])
        trm = backcast_mask(ok)
        ridge, gbms = fit_backcast_arrays(Xtr, yv, trm, Xsp, seeds)
        out[f"{prefix}|{h}|ridge"] = ridge
        for sd in range(int(seeds)):
            out[f"{prefix}|{h}|gbm{sd}"] = gbms[sd]
        log(f"  {name} h={h} rows={int(trm.sum())} elapsed={time.time()-t0:.1f}s")
    Q = pd.DataFrame(out, index=T_SPOT)
    uc.atomic_write_parquet(Q, PRED_DIR / f"pred_{name}.parquet")
    el = time.time() - t0
    log(f"run {name} completed elapsed={el:.1f}s")
    del Xtr, Xsp
    gc.collect()
    return Q


def fit_or_load_walkforward(name, prefix, X_spot_cols, seeds=5):
    cached = _load_cached_Q(name, prefix, seeds)
    if cached is not None:
        log(f"run {name} completed (cached) elapsed=0.0s")
        return cached
    t0 = time.time()
    M = X_spot_cols.to_numpy(dtype=np.float32)
    M0 = np.nan_to_num(M)
    out = {}
    for h in HORIZONS:
        yv = Y_SPOT[h].to_numpy()
        ok = uc.ok_mask_for(A_SPOT["ret168"].to_numpy(), Y_SPOT[h])
        t1 = time.time()
        ridge = trmod.fit_ridge(M0, yv, T_SPOT, ok, alpha=5000.0,
                                purge_hours=PURGE_H, month_starts=WF_MONTHS)
        gbms = trmod.fit_gbm(M, yv, T_SPOT, ok, purge_hours=PURGE_H,
                             month_starts=WF_MONTHS, seeds=seeds,
                             n_jobs=N_JOBS)
        out[f"{prefix}|{h}|ridge"] = ridge
        for sd in range(int(seeds)):
            out[f"{prefix}|{h}|gbm{sd}"] = gbms[sd]
        log(f"  {name} h={h} decade_done elapsed={time.time()-t1:.1f}s")
    Q = pd.DataFrame(out, index=T_SPOT)
    uc.atomic_write_parquet(Q, PRED_DIR / f"pred_{name}.parquet")
    el = time.time() - t0
    log(f"run {name} completed elapsed={el:.1f}s")
    del M, M0
    gc.collect()
    return Q


def signal_1seed_from_Q(Q, prefix):
    def N(x):
        return x / x.rolling(1440, min_periods=168).std()
    out = []
    for h in HORIZONS:
        out.append(N(Q[f"{prefix}|{h}|ridge"]).to_numpy())
        out.append(N(Q[f"{prefix}|{h}|gbm0"]).to_numpy())
    return np.mean(out, axis=0)


def signal_1seed_from_preds(preds):
    out = []
    for h in HORIZONS:
        for kind in ("ridge", "gbm0"):
            x = pd.Series(preds[(h, kind)])
            out.append((x / x.rolling(1440, min_periods=168).std()).to_numpy())
    return np.mean(out, axis=0)


def eval_signal_spot(sig, idx, i1, cost_bps=COST):
    res = pl.evaluate_signal(sig, Z_SPOT, T_SPOT, idx, i1, window=1080,
                             cost_bps=cost_bps, offset=1, av_full=AV_SPOT)
    a, s, d = ev.stats(res["pnl"])
    yr = T_SPOT[idx].year.to_numpy()
    years = {int(y): float(ev.stats(res["pnl"][yr == y])[0])
             for y in np.unique(yr)}
    return res, {"annual": float(a), "sharpe": float(s),
                 "drawdown": float(d), "years": years,
                 "n_decisions": int(len(idx)),
                 "position_mean_abs": float(np.abs(res["position"]).mean()),
                 "position_net": float(res["position"].mean()),
                 "turnover_per_year": float(
                     np.abs(np.diff(res["position"], prepend=0)).sum() /
                     len(res["position"]) * ev.AN)}


def eval_run_spot(Q, prefix, seeds, idx, i1):
    sig = pl.signal_v3(Q, prefix) if int(seeds) == 5 \
        else signal_1seed_from_Q(Q, prefix)
    res, met = eval_signal_spot(sig, idx, i1, cost_bps=COST)
    return sig, res, met


# ------------------------------------------------------------------ Step 1
def reproduction_stage():
    if REPRO_PATH.exists():
        try:
            cached = json.loads(REPRO_PATH.read_text(encoding="utf-8"))
            if cached.get("ok") is True and cached.get("complete") is True and \
               cached.get("protocol_sha256") == EXPECTED_HASH:
                log("reproduction cached ok:", REPRO_PATH)
                return cached
        except Exception:
            pass
    t0 = time.time()
    Qv3 = pd.read_parquet(RESEARCH / "pred_v3.parquet")
    t = T_PERP
    A_orig, Bp, Dm, t_feat, vol, _tb, _ts = ft.build_features(
        Z_PERP, DOM_PATH, W=1440)
    assert (t_feat == t).all()
    # also assert our 88 feature builder matches frozen A exactly
    a_diff = float(np.nanmax(np.abs(
        A_orig.to_numpy() - A_PERP.to_numpy()))) if \
        np.array_equal(np.isnan(A_orig.to_numpy()), np.isnan(A_PERP.to_numpy())) \
        else float("nan")
    log(f"feature parity A frozen vs unseen: max_abs_diff={a_diff}")
    if not np.isfinite(a_diff) or a_diff != 0.0:
        raise RuntimeError(f"flow feature parity mismatch: {a_diff}")

    base_dom = pd.concat([Bp, Dm], axis=1).astype("float32")
    M = base_dom.to_numpy()
    M0 = np.nan_to_num(M)
    m = pd.Timestamp("2024-01-01")
    te = (t > m) & (t <= m + pd.offsets.MonthBegin(1))
    Y = ft.build_targets(Z_PERP, t, vol, HORIZONS)
    diffs = {}
    for h in HORIZONS:
        yv = Y[h].to_numpy()
        ok = ft.ok_mask_for(A_orig, Y[h])
        t1 = time.time()
        pr = trmod.fit_ridge(M0, yv, t, ok, alpha=5000.0, purge_hours=PURGE_H,
                             month_starts=[m])
        pg = trmod.fit_gbm(M, yv, t, ok, purge_hours=PURGE_H,
                           month_starts=[m], seeds=5, n_jobs=N_JOBS)
        diffs[f"base_dom|{h}|ridge"] = float(np.nanmax(np.abs(
            pr[te] - Qv3.loc[te, f"base_dom|{h}|ridge"].to_numpy())))
        for s in range(5):
            col = f"base_dom|{h}|gbm{s}"
            diffs[col] = float(np.nanmax(np.abs(
                pg[s][te] - Qv3.loc[te, col].to_numpy())))
        log(f"  reproduction month 2024-01 h={h} elapsed={time.time()-t1:.1f}s")
    max_diff = max(diffs.values())
    ok_month = bool(np.isfinite(max_diff) and max_diff <= 1e-9 and
                    all(np.isfinite(v) for v in diffs.values()))
    log(f"reproduction month base_dom 2024-01 max_abs_diff={max_diff} ok={ok_month}")

    # frozen headline reproduction
    sig = pl.signal_v3(Qv3, "base_dom")
    resB = pl.evaluate_signal(sig, Z_PERP, t, IDX_B, I1_B, window=1080,
                              cost_bps=COST, offset=1, av_full=AV_PERP)
    x = resB["pnl"]
    annual, sharpe, dd = ev.stats(x)
    yr = t[IDX_B].year.to_numpy()
    years = {int(y): float(ev.stats(x[yr == y])[0]) for y in (2024, 2025, 2026)}
    reference = dict(annual=19.320595475925682, sharpe=1.3163464994955492,
                     drawdown=26.290560457592147,
                     y2024=28.40827301448646, y2025=1.190851915968119,
                     y2026=28.77825760314196)
    exact = {"annual": abs(annual - reference["annual"]),
             "sharpe": abs(sharpe - reference["sharpe"]),
             "drawdown": abs(dd - reference["drawdown"]),
             "y2024": abs(years[2024] - reference["y2024"]),
             "y2025": abs(years[2025] - reference["y2025"]),
             "y2026": abs(years[2026] - reference["y2026"])}
    ok_head = bool(max(exact.values()) <= 1e-9)
    log(f"reproduction headline annual={annual} sharpe={sharpe} dd={dd} "
        f"years={years} ok={ok_head}")
    out = {
        "protocol_sha256": EXPECTED_HASH,
        "generated_utc": utc(),
        "feature_parity_A_max_abs_diff": a_diff,
        "one_month_base_dom": {
            "month": "2024-01", "max_abs_diff": float(max_diff),
            "tolerance": 1e-9, "per_column": diffs, "ok": ok_month},
        "headline_base_dom": {
            "window": ["2024-01-01", "2026-12-15"],
            "annual": float(annual), "sharpe": float(sharpe),
            "drawdown": float(dd), "years": years,
            "reference_exact": reference, "abs_diff": exact,
            "tolerance": 1e-9, "ok": ok_head},
        "ok": bool(ok_month and ok_head),
        "complete": True,
        "elapsed_seconds": time.time() - t0,
    }
    uc.atomic_write_json(REPRO_PATH, out)
    if not out["ok"]:
        raise RuntimeError("reproduction failed: STOP")
    return out


# ------------------------------------------------------------------ Exam 1
def score_next72_corr(sig_full, idx_spot):
    out = {}
    for year in (2018, 2019):
        mask = T_SPOT[idx_spot].year.to_numpy() == year
        ii = np.asarray(idx_spot)[mask]
        sc = np.asarray(sig_full, dtype=float)[ii]
        ok = (ii + 1 + 72) < len(Z_SPOT["o5"])
        ret = np.full(len(ii), np.nan, dtype=float)
        o5 = np.asarray(Z_SPOT["o5"], dtype=float)
        ent = o5[ii[ok] + 1]
        ex = o5[ii[ok] + 1 + 72]
        with np.errstate(divide="ignore", invalid="ignore"):
            ret[ok] = ex / ent - 1.0
        good = np.isfinite(sc) & np.isfinite(ret)
        corr = dc.spearman(sc[good], ret[good]) if good.sum() >= 2 else float("nan")
        out[f"corr_{year}"] = float(corr)
        out[f"n_{year}"] = int(good.sum())
    return out


def exam1_stage():
    ensure_base_runs()
    if EXAM1_PATH.exists():
        try:
            cached = uc.load_exam1_complete(EXAM1_PATH)
            log("exam1 cached complete:", EXAM1_PATH)
            return cached
        except Exception as exc:
            log("exam1 cache invalid, recomputing:", repr(exc))
    # backcast base 5-seed
    Qb = _cached_required("back_base", "back_base", 5)
    sigb, resb, metb = eval_run_spot(Qb, "back_base", 5, IDX_SPOT, I1_SPOT)
    # walk-forward base 5-seed
    Qw = _cached_required("wf_base", "wf_base", 5)
    sigw, resw, metw = eval_run_spot(Qw, "wf_base", 5, IDX_WF, I1_WF)
    log(f"exam1 backcast base5: {json.dumps(metb, default=float)}")
    log(f"exam1 walkforward base5: {json.dumps(metw, default=float)}")

    m1 = uc.gate_m1(metb["annual"], metb["sharpe"])
    t0 = time.time()
    m2_detail = uc.circular_shift_p_value(
        resb["position"], resb["R"], resb["fu"],
        n_draws=uc.M2_DRAWS, min_decision_shift=uc.M2_MIN_DECISIONS,
        cost_bps=COST, seed=uc.SEED)
    log(f"exam1 M2 timing 5000 shifts elapsed={time.time()-t0:.1f}s "
        f"observed_mean={m2_detail['observed_mean']} "
        f"null_mean={m2_detail['null_mean']} p_value={m2_detail['p_value']}")
    m2 = uc.gate_m2(m2_detail["p_value"])
    corr = score_next72_corr(sigb, IDX_SPOT)
    m3 = uc.gate_m3(corr["corr_2018"], corr["corr_2019"])
    log(f"exam1 M3 rank corr: {json.dumps(corr, default=float)} pass={m3}")
    gates = {"M1": bool(m1), "M2": bool(m2), "M3": bool(m3)}
    passed = sum(gates.values())
    verdict = uc.verdict_exam1(passed)
    payload = {
        "complete": True,
        "M1": bool(m1), "M2": bool(m2), "M3": bool(m3),
        "M1_detail": {"annual": metb["annual"], "sharpe": metb["sharpe"],
                      "rule": "annual > 0 and Sharpe >= 0.5"},
        "M2_detail": {**m2_detail, "rule": "one-sided p <= 0.10"},
        "M3_detail": {**corr, "rule": "Spearman > 0 in 2018 and 2019"},
        "passed_count": int(passed),
        "verdict": verdict,
        "backcast_5seed": metb,
        "walkforward_5seed": metw,
        "backcast_window": ["2018-02-01", "2019-12-29"],
        "walkforward_window": ["2018-07-01", "2019-12-29"],
        "cost_bps": COST,
        "no_funding": True,
    }
    uc.write_exam1_complete(EXAM1_PATH, payload)
    log(f"EXAM1_WRITTEN verdict={verdict} passed={passed}/3")
    return uc.load_exam1_complete(EXAM1_PATH)


def ensure_base_runs():
    """Load or fit the base runs needed by both exams (exam 1 owns them)."""
    if "back_base" not in SEED_CACHE:
        Q = fit_or_load_backcast("back_base", "back_base", A_PERP, A_SPOT,
                                 seeds=5)
        SEED_CACHE["back_base"] = Q
    if "wf_base" not in SEED_CACHE:
        Q = fit_or_load_walkforward("wf_base", "wf_base", A_SPOT, seeds=5)
        SEED_CACHE["wf_base"] = Q


def _cached_required(name, prefix, seeds):
    if name in SEED_CACHE:
        return SEED_CACHE[name]
    Q = _load_cached_Q(name, prefix, seeds)
    if Q is None:
        raise RuntimeError(f"required cached predictions missing: {name}")
    SEED_CACHE[name] = Q
    return Q


# ------------------------------------------------------------------ Exam 2
def fake_required_keys():
    return ("index", "k_train_days", "k_exam_days", "sharpe", "annual",
            "drawdown", "gain", "complete")


def load_fake(j):
    path = FAKE_DIR / f"fake_{j:03d}.json"
    if not path.exists():
        return None
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(d, dict) or d.get("complete") is not True:
        return None
    if int(d.get("index", -1)) != int(j):
        return None
    if any(k not in d for k in fake_required_keys()):
        return None
    try:
        if not all(np.isfinite(float(d[k])) for k in
                   ("sharpe", "annual", "drawdown", "gain")):
            return None
    except Exception:
        return None
    return d


def train_exam_masks():
    train_mask_p = (T_PERP > pd.Timestamp("2020-01-01 00:00")) & \
                   (T_PERP <= pd.Timestamp("2024-01-01 00:00"))
    exam_mask_s = np.ones(len(T_SPOT), dtype=bool)
    train_mask_p = np.asarray(train_mask_p, dtype=bool)
    assert int(train_mask_p.sum()) == 1461 * 24
    assert int(exam_mask_s.sum()) == 867 * 24
    return train_mask_p, exam_mask_s


def exam2_stage():
    if EXAM2_PATH.exists():
        try:
            uc.load_exam1_complete(EXAM1_PATH)
            d = json.loads(EXAM2_PATH.read_text(encoding="utf-8"))
            if d.get("complete") is True and \
               d.get("protocol_sha256") == EXPECTED_HASH:
                log("exam2 cached complete:", EXAM2_PATH,
                    "verdict=", d.get("verdict"))
                return d
        except Exception:
            pass
    return uc.run_exam2_after_exam1(EXAM1_PATH, _compute_exam2)


def _compute_exam2():
    exam1 = uc.load_exam1_complete(EXAM1_PATH)
    Qb = _cached_required("back_base", "back_base", 5)
    Qw = _cached_required("wf_base", "wf_base", 5)
    Qf = fit_or_load_backcast("back_f2", "back_f2",
                              pd.concat([A_PERP, F2_PERP.astype("float32")], axis=1),
                              pd.concat([A_SPOT, F2_SPOT.astype("float32")], axis=1),
                              seeds=5)
    Qwf = fit_or_load_walkforward(
        "wf_f2", "wf_f2",
        pd.concat([A_SPOT, F2_SPOT.astype("float32")], axis=1), seeds=5)

    sigb, resb, metb = eval_run_spot(Qb, "back_base", 5, IDX_SPOT, I1_SPOT)
    sigf, resf, metf = eval_run_spot(Qf, "back_f2", 5, IDX_SPOT, I1_SPOT)
    sigwb, reswb, metwb = eval_run_spot(Qw, "wf_base", 5, IDX_WF, I1_WF)
    sigwf, reswf, metwf = eval_run_spot(Qwf, "wf_f2", 5, IDX_WF, I1_WF)
    log(f"exam2 backcast base5 sharpe={metb['sharpe']} f2={metf['sharpe']}")
    log(f"exam2 walkforward base5 sharpe={metwb['sharpe']} f2={metwf['sharpe']}")

    f1 = uc.gate_f1(metf["sharpe"], metb["sharpe"])
    f3 = uc.gate_f3(metf["drawdown"], metb["drawdown"])
    wf_gain = float(metwf["sharpe"] - metwb["sharpe"])
    f4 = uc.gate_f4(wf_gain)

    # F2: 1-seed real and 200 fakes, separate-period shifts
    sigb1 = signal_1seed_from_Q(Qb, "back_base")
    resb1, metb1 = eval_signal_spot(sigb1, IDX_SPOT, I1_SPOT)
    sigf1 = signal_1seed_from_Q(Qf, "back_f2")
    resf1, metf1 = eval_signal_spot(sigf1, IDX_SPOT, I1_SPOT)
    real_gain = float(metf1["sharpe"] - metb1["sharpe"])
    log(f"F2 one-seed base sharpe={metb1['sharpe']} real_f2={metf1['sharpe']} "
        f"gain={real_gain}")
    kt = np.asarray(PLAN["f2"]["train_shifts_days"], dtype=int)
    ke = np.asarray(PLAN["f2"]["exam_shifts_days"], dtype=int)
    train_mask_p, exam_mask_s = train_exam_masks()
    FAKE_DIR.mkdir(parents=True, exist_ok=True)
    base_train_mat = A_PERP.to_numpy(dtype=np.float32)
    base_spot_mat = A_SPOT.to_numpy(dtype=np.float32)
    n_base_cols = base_train_mat.shape[1]
    f2p_mat = F2_PERP.to_numpy()
    f2s_mat = F2_SPOT.to_numpy()

    completed = 0
    gains = []
    for j in range(uc.F2_DRAWS):
        cached = load_fake(j)
        if cached is not None:
            completed += 1
            gains.append(float(cached["gain"]))
            continue
        t0 = time.time()
        F2p_df = pd.DataFrame(f2p_mat, index=T_PERP, columns=list(ic.F2_COLUMNS))
        F2s_df = pd.DataFrame(f2s_mat, index=T_SPOT, columns=list(ic.F2_COLUMNS))
        sh_p = uc.roll_f2_within_periods(
            F2p_df, train_mask_p, np.zeros(len(T_PERP), dtype=bool),
            int(kt[j]), 0)
        sh_s = uc.roll_f2_within_periods(
            F2s_df, np.zeros(len(T_SPOT), dtype=bool), exam_mask_s,
            0, int(ke[j]))
        Xtr = np.empty((len(T_PERP), n_base_cols + 12), dtype=np.float32)
        Xtr[:, :n_base_cols] = base_train_mat
        Xtr[:, n_base_cols:] = sh_p.to_numpy(dtype=np.float32)
        Xsp = np.empty((len(T_SPOT), n_base_cols + 12), dtype=np.float32)
        Xsp[:, :n_base_cols] = base_spot_mat
        Xsp[:, n_base_cols:] = sh_s.to_numpy(dtype=np.float32)
        preds = {}
        for h in HORIZONS:
            yv = Y_PERP[h].to_numpy()
            ok = uc.ok_mask_for(A_PERP["ret168"].to_numpy(), Y_PERP[h])
            trm = backcast_mask(ok)
            ridge, gbms = fit_backcast_arrays(Xtr, yv, trm, Xsp, 1)
            preds[(h, "ridge")] = ridge
            preds[(h, "gbm0")] = gbms[0]
        sig = signal_1seed_from_preds(preds)
        _res, met = eval_signal_spot(sig, IDX_SPOT, I1_SPOT)
        gain = float(met["sharpe"] - metb1["sharpe"])
        if not np.isfinite(gain):
            raise RuntimeError(f"fake {j} non-finite gain")
        payload = {
            "complete": True, "index": int(j),
            "k_train_days": int(kt[j]), "k_exam_days": int(ke[j]),
            "sharpe": float(met["sharpe"]), "annual": float(met["annual"]),
            "drawdown": float(met["drawdown"]), "gain": gain,
            "elapsed_seconds": time.time() - t0,
            "saved_utc": utc(),
        }
        uc.atomic_write_json(FAKE_DIR / f"fake_{j:03d}.json", payload)
        completed += 1
        gains.append(gain)
        log_event({"fake": j + 1, "total": uc.F2_DRAWS,
                   "k_train_days": int(kt[j]), "k_exam_days": int(ke[j]),
                   "sharpe": float(met["sharpe"]),
                   "gain": gain, "elapsed_seconds": time.time() - t0},
                  completed=completed, expected=uc.F2_DRAWS)
        del Xtr, Xsp, preds, sh_p, sh_s
        gc.collect()
    if completed != uc.F2_DRAWS:
        raise RuntimeError(f"fakes incomplete {completed}/{uc.F2_DRAWS}")
    p_f2 = uc.p_value_complete(real_gain, gains, uc.F2_DRAWS)
    f2 = uc.gate_f2(p_f2)
    log(f"F2 timing all 200 fakes complete: p_value={p_f2} pass={f2}")
    gates = {"F1": bool(f1), "F2": bool(f2), "F3": bool(f3), "F4": bool(f4)}
    verdict = uc.verdict_exam2(f1, f2, f3, f4)
    payload = {
        "complete": True,
        "protocol_sha256": EXPECTED_HASH,
        "generated_utc": utc(),
        "F1": bool(f1), "F2": bool(f2), "F3": bool(f3), "F4": bool(f4),
        "F1_detail": {"sharpe_f2": metf["sharpe"],
                      "sharpe_base": metb["sharpe"],
                      "gain": float(metf["sharpe"] - metb["sharpe"]),
                      "rule": "BACKCAST 5-seed Sharpe with F2 > without F2"},
        "F2_detail": {"p_value": p_f2, "n_draws": uc.F2_DRAWS,
                      "real_gain": real_gain,
                      "base_1seed_sharpe": metb1["sharpe"],
                      "real_f2_1seed_sharpe": metf1["sharpe"],
                      "fake_gain_mean": float(np.mean(gains)),
                      "fake_gain_std": float(np.std(gains)),
                      "fake_gain_max": float(np.max(gains)),
                      "n_fake_ge_real": int(np.sum(np.asarray(gains) >= real_gain)),
                      "rule": "one-sided p <= 0.05 over 200 separate-period shifts"},
        "F3_detail": {"drawdown_f2": metf["drawdown"],
                      "drawdown_base": metb["drawdown"],
                      "rule": "F2 max drawdown <= base"},
        "F4_detail": {"walkforward_sharpe_f2": metwf["sharpe"],
                      "walkforward_sharpe_base": metwb["sharpe"],
                      "gain": wf_gain,
                      "rule": "WALK-FORWARD Sharpe gain > 0"},
        "passed_count": int(sum(gates.values())),
        "verdict": verdict,
        "backcast_base_5seed": metb,
        "backcast_f2_5seed": metf,
        "walkforward_base_5seed": metwb,
        "walkforward_f2_5seed": metwf,
        "backcast_base_1seed": metb1,
        "backcast_f2_1seed": metf1,
        "fakes_complete": int(completed),
    }
    uc.atomic_write_json(EXAM2_PATH, payload)
    log(f"EXAM2_WRITTEN verdict={verdict} passed={sum(gates.values())}/4")
    return payload


# ------------------------------------------------------------------ descriptives
def group_train_eval(name, cols, seeds=5):
    cached = _load_cached_Q(name, name, seeds)
    if cached is None:
        cached = fit_or_load_backcast(
            name, name,
            A_PERP[cols], A_SPOT[cols], seeds=seeds)
    sig, res, met = eval_run_spot(cached, name, seeds, IDX_SPOT, I1_SPOT)
    return met


def descriptive_block(met, res, label):
    idx = res["idx"]
    pnl = res["pnl"]
    yr = T_SPOT[idx].year.to_numpy()
    by_year = {}
    for y in (2018, 2019):
        m = yr == y
        if m.any():
            a, s, d = ev.stats(pnl[m])
            by_year[str(int(y))] = {"annual": float(a), "sharpe": float(s),
                                    "drawdown": float(d), "n": int(m.sum())}
    labels, r60 = ev.market_state_labels(
        Z_SPOT["pc"], idx, lookback=1440, up=0.15, down=-0.15)
    by_state = {}
    for st in ("up", "sideways", "down"):
        m = labels == st
        if m.any():
            a, s, d = ev.stats(pnl[m])
            by_state[st] = {"annual": float(a), "sharpe": float(s),
                            "drawdown": float(d), "n": int(m.sum())}
        else:
            by_state[st] = {"annual": None, "sharpe": None,
                            "drawdown": None, "n": 0}
    R = res["R"]
    fu = res["fu"]
    pos = res["position"]
    cost0 = ev.pnl_series(pos, R, fu, cost_bps=0.0)
    cost13 = ev.pnl_series(pos, R, fu, cost_bps=13.0)
    a0, s0, d0 = ev.stats(cost0)
    a13, s13, d13 = ev.stats(cost13)
    # buy and hold: constant long 1 on same decision returns
    bh0 = ev.pnl_series(np.ones(len(idx)), R, fu, cost_bps=0.0)
    bh1 = ev.pnl_series(np.ones(len(idx)), R, fu, cost_bps=COST)
    ab0, sb0, db0 = ev.stats(bh0)
    ab1, sb1, db1 = ev.stats(bh1)
    total_ret = float((np.prod(1.0 + R / 1e4) - 1.0) * 100.0)
    return {
        "label": label,
        "metrics_6.5bps": met,
        "by_year": by_year,
        "by_market_state": by_state,
        "market_state_60d_return_thresholds": {"up": 0.15, "down": -0.15},
        "no_cost": {"annual": float(a0), "sharpe": float(s0),
                    "drawdown": float(d0)},
        "cost_13bps": {"annual": float(a13), "sharpe": float(s13),
                       "drawdown": float(d13)},
        "buy_and_hold_btc": {
            "total_compounded_return_pct": total_ret,
            "no_cost": {"annual": float(ab0), "sharpe": float(sb0),
                        "drawdown": float(db0)},
            "entry_cost_6.5bps": {"annual": float(ab1), "sharpe": float(sb1),
                                  "drawdown": float(db1)},
        },
    }


def final_stage(exam1, exam2):
    if RESULTS_PATH.exists():
        try:
            d = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
            if d.get("complete") is True and \
               d.get("protocol_sha256") == EXPECTED_HASH:
                log("results.json cached complete")
                return d
        except Exception:
            pass
    Qb = _cached_required("back_base", "back_base", 5)
    Qf = _cached_required("back_f2", "back_f2", 5)
    sigb, resb, metb = eval_run_spot(Qb, "back_base", 5, IDX_SPOT, I1_SPOT)
    sigf, resf, metf = eval_run_spot(Qf, "back_f2", 5, IDX_SPOT, I1_SPOT)
    desc = {
        "backcast_base_5seed": descriptive_block(metb, resb, "backcast_base"),
        "backcast_f2_5seed": descriptive_block(metf, resf, "backcast_f2"),
    }
    log("descriptive flow/price group models ...")
    flow_met = group_train_eval("back_flowgrp", FLOW_COLS, seeds=5)
    price_met = group_train_eval("back_pricegrp", PRICE_COLS, seeds=5)
    desc["feature_groups"] = {
        "FLOW": {"columns": FLOW_COLS, "n_features": len(FLOW_COLS),
                 "metrics_6.5bps": flow_met},
        "PRICE": {"columns": PRICE_COLS, "n_features": len(PRICE_COLS),
                  "metrics_6.5bps": price_met},
    }
    # walk-forward yearly/basic detail for F2 and base already in exam2
    out = {
        "complete": True,
        "protocol_sha256": EXPECTED_HASH,
        "generated_utc": utc(),
        "exam1": exam1,
        "exam2": exam2,
        "descriptives": desc,
        "plan": PLAN,
    }
    uc.atomic_write_json(RESULTS_PATH, out)
    log("results.json written")
    return out


def main():
    global LOG_FH
    OUT.mkdir(parents=True, exist_ok=True)
    LOG_FH = open(LOG_PATH, "a", encoding="utf-8")
    try:
        log("V9 unseen BTC study start; output", OUT)
        if RESULTS_PATH.exists():
            try:
                d = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
                if d.get("complete") is True and \
                   d.get("protocol_sha256") == EXPECTED_HASH:
                    log("results.json already complete; nothing to do")
                    final_line("DONE")
                    return
            except Exception:
                pass
        check_protocol()
        set_low_priority()
        if not (OUT / "DECISIONS.md").exists():
            import shutil
            shutil.copyfile(DECISIONS_PATH, OUT / "DECISIONS.md")
        load_data()
        build_or_load_plan()
        reproduction_stage()
        exam1 = exam1_stage()
        exam2 = exam2_stage()
        final_stage(exam1, exam2)
        final_line("DONE")
    except Exception:
        tb = traceback.format_exc()
        log("EXCEPTION:\n" + tb)
        final_line("FAILED")
        raise


if __name__ == "__main__":
    main()
