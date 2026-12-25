"""V11 DOM-dynamics sealed study runner.

Order enforced in code:
  1. protocol hash check, priority BELOW_NORMAL verified, DECISIONS copy, plan saved;
  2. reproduce v1 on 2024-01-01..2026-12-15 and one retrained base_dom month 2024-01;
  3. build 15 DOM-dynamics columns + real-data garbage-future causality proof;
  4. IN SAMPLE selection on 2024-01-01..2025-07-01, sixth timestamped selection.json;
  5. only after a valid timestamped selection file: OUT OF SAMPLE 2025-07-01..2026-12-15
     table v1/C1/C2, gates G1..G5 for the chosen candidate, 100 shift fakes for G3
     (p-value only after all 100 complete), verdict and results.json.

Resumable: prediction parquets are reused only if readable/full length/all expected
columns; each G3 shift result is stored atomically by response_core.ShiftStore and
reused only if complete. LightGBM n_jobs=3, one fit at a time.
"""

from __future__ import annotations

import gc
import hashlib
import json
import os
import re
import shutil
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
for _p in (str(HERE), str(HERE.parent / "improve"),
           str(HERE.parent / "stress"), str(HERE.parent / "response"),
           str(HERE.parent / "drought")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import domdyn_core as dc  # noqa: E402
import data_prep as dp  # noqa: E402
import improve_core as ic  # noqa: E402
import response_core as rc  # noqa: E402
import run_v7 as r7  # noqa: E402
import evaluate as ev  # noqa: E402
import features as ft  # noqa: E402
import pipeline as pl  # noqa: E402
import train as tr  # noqa: E402

RESEARCH = Path("D:/RTB-Flow/results/multi_signal")
OUT = RESEARCH / "domdyn" / "v11"
PRED_DIR = OUT / "pred"
SHIFTS_DIR = OUT / "shifts"
LOG_PATH = OUT / "run.log"
PLAN_PATH = OUT / "plan.json"
REPRO_PATH = OUT / "reproduction.json"
RESULTS_PATH = OUT / "results.json"
SEL_PATH = OUT / "selection.json"
FEAT_PATH = OUT / "features_domdyn.parquet"
FEAT_META = OUT / "features_meta.json"
REF_PROTO = HERE.parent / "reference" / "PROTOCOL_V11_DOM_DYNAMICS.md"
SEALED_SHA = RESEARCH / "PROTOCOL_V11_DOM_DYNAMICS.sha256"
EXPECTED_PROTOCOL_HASH = (
    "82af5e9cb05409629a199f8a4cdfc43e3a1a28a60d751c7c24ae13600dc8fe85"
)
EXPECTED_B = dict(annual=19.321, sharpe=1.3163, drawdown=26.291)
TOL = 0.01
COST = 6.5
HORIZONS = (8, 24, 72)
N_JOBS = 3
B_MS = tr.MONTH_STARTS
IS_MS = pd.date_range("2023-07-01", "2025-06-01", freq="MS")
OOS_MS = pd.date_range("2024-12-01", "2026-12-01", freq="MS")

_LOG_FH = None
_TRACKER = rc.ShiftTracker(expected=dc.N_SHIFTS)
_PLAN_SHIFTS = []

# loaded global state
_Z = _T = _AV = _A_ORIG = None
_Y = _BASE_DOM = _FEATURES = _BASE = None


def _utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(*a):
    line = f"{_utc()} " + " ".join(str(x) for x in a)
    print(line, flush=True)
    if _LOG_FH is not None:
        _LOG_FH.write(line + "\n")
        _LOG_FH.flush()


def final_line(text):
    print(text, flush=True)
    if _LOG_FH is not None:
        _LOG_FH.write(text + "\n")
        _LOG_FH.flush()


def artifact_magic():
    return {
        "python": sys.version.split()[0],
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "lightgbm_n_jobs": N_JOBS,
        "one_fit_at_a_time": True,
        "blas_env": "venv default (reference-matching); BLAS env not overridden",
        "omp_threads": os.environ.get("OMP_NUM_THREADS"),
    }


def set_priority():
    info = r7.set_low_priority()
    if not info.get("below_normal_verified"):
        raise RuntimeError(f"below-normal priority not verified: {info}")
    log("priority verified:", json.dumps(info, default=float))
    return info


def check_protocol():
    h = hashlib.sha256(REF_PROTO.read_bytes()).hexdigest()
    sealed_text = SEALED_SHA.read_text(encoding="utf-8")
    lines = [ln.strip() for ln in sealed_text.splitlines() if ln.strip()]
    m = re.search(r"\b[0-9a-fA-F]{64}\b", sealed_text)
    sealed = m.group(0).lower() if m else ""
    src = RESEARCH / "PROTOCOL_V11_DOM_DYNAMICS.md"
    identical = src.exists() and REF_PROTO.read_bytes() == src.read_bytes()
    ok = (h == sealed and h == EXPECTED_PROTOCOL_HASH and identical)
    log(f"protocol sha256 {h}; sealed {sealed}; copy_identical={identical}; "
        f"timestamp_line={lines[0] if lines else ''}; match={ok}")
    if not ok:
        raise RuntimeError("protocol hash/copy mismatch: STOP")
    return {"sha256": h, "sealed": sealed, "copy_identical": bool(identical),
            "timestamp_line": lines[0] if lines else ""}


def expected_run_columns(prefix, seeds):
    cols = []
    for h in HORIZONS:
        cols.append(f"{prefix}|{h}|ridge")
        for s in range(int(seeds)):
            cols.append(f"{prefix}|{h}|gbm{s}")
    return cols


def build_or_load_plan():
    n_days = len(_T) // 24
    shifts = rc.sample_shifts(n_days, n_draws=dc.N_SHIFTS,
                              min_days=dc.MIN_SHIFT_DAYS, seed=dc.SHIFT_SEED)
    plan = {
        "protocol_sha256": EXPECTED_PROTOCOL_HASH,
        "created_utc": _utc(),
        "n_days": int(n_days),
        "g3": {
            "n_shifts": dc.N_SHIFTS,
            "min_days": dc.MIN_SHIFT_DAYS,
            "shift_seed": dc.SHIFT_SEED,
            "shifts_days": shifts,
            "tree_seeds": [1],
            "statistic": "OOS Sharpe of one-seed model",
            "p_threshold": dc.G3_P_THRESHOLD,
        },
        "gbm_seeds_5": [1, 2, 3, 4, 5],
        "lightgbm_n_jobs": N_JOBS,
        "windows": {"in_sample": ["2024-01-01", "2025-07-01"],
                    "out_of_sample": ["2025-07-01", "2026-12-15"],
                    "reproduction": ["2024-01-01", "2026-12-15"]},
        "month_schedules": {
            "candidate_5seed": [str(x) for x in B_MS],
            "oos_only_runs": [str(x) for x in OOS_MS],
        },
        "thresholds": {
            "selection_sharpe_extra": 0.05,
            "G1_sharpe_extra": 0.10,
            "G3_p": dc.G3_P_THRESHOLD,
        },
    }
    if PLAN_PATH.exists():
        existing = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
        old = existing.get("g3", {}).get("shifts_days")
        if old != shifts:
            raise RuntimeError("existing plan.json shifts differ: STOP")
        if existing.get("g3", {}).get("tree_seeds") != [1]:
            raise RuntimeError("existing plan.json seeds differ: STOP")
        if int(existing.get("lightgbm_n_jobs", N_JOBS)) != N_JOBS:
            raise RuntimeError("existing plan.json n_jobs differs: STOP")
        log("plan loaded (fixed before fits):", PLAN_PATH,
            "shifts_sha256=", hashlib.sha256(
                json.dumps(old).encode()).hexdigest()[:16])
        return existing
    rc.atomic_write_json(PLAN_PATH, plan)
    log("plan saved BEFORE first fit:", PLAN_PATH,
        "shifts_sha256=", hashlib.sha256(
            json.dumps(shifts).encode()).hexdigest()[:16],
        "shift_seed=", dc.SHIFT_SEED, "min_days=", dc.MIN_SHIFT_DAYS,
        "n_shifts=", dc.N_SHIFTS)
    return plan


def load_all_data():
    global _Z, _T, _AV, _A_ORIG, _Y, _BASE_DOM, _FEATURES, _BASE
    z = np.load(RESEARCH / "hourly.npz")
    Q_v3 = pd.read_parquet(RESEARCH / "pred_v3.parquet")
    t = Q_v3.index
    n = len(t)
    assert n == len(z["pc"]) == 61056
    A_orig, Bp, Dm, t_feat, vol, tb, ts = ft.build_features(
        z, RESEARCH / "dom_hourly.parquet", W=1440)
    assert (t_feat == t).all()
    assert A_orig.shape[1] == 88 and Bp.shape[1] == 101 and Dm.shape[1] == 31
    Y = ft.build_targets(z, t, vol, HORIZONS)
    base_dom = pd.concat([Bp, Dm], axis=1)
    _Z, _T, _AV = z, t, pl.vol_scale(z)
    _A_ORIG, _Y = A_orig, Y
    _BASE_DOM = base_dom
    log(f"data loaded: n={n} base_dom={base_dom.shape}")


# ------------------------------------------------------------------ model IO
def _month_present(q, m, expected):
    te = (_T > m) & (_T <= m + pd.offsets.MonthBegin(1))
    if not te.any():
        return True
    for c in expected:
        v = q.loc[te, c].to_numpy(dtype=float)
        if not np.isfinite(v).all():
            return False
    return True


def fit_or_load_run(run_key, X, prefix, month_starts, seeds):
    if N_JOBS > 3:
        raise RuntimeError("LightGBM n_jobs must be <= 3")
    path = PRED_DIR / f"pred_{run_key}.parquet"
    expected = expected_run_columns(prefix, seeds)
    q = None
    if path.exists():
        try:
            qq = pd.read_parquet(path)
            if (len(qq) == len(_T) and qq.index.equals(_T)
                    and all(c in qq.columns for c in expected)):
                q = qq[expected].astype(float)
        except Exception:
            q = None
    if q is None:
        q = pd.DataFrame(np.nan, index=_T, columns=expected, dtype=float)
    missing = [m for m in month_starts
               if not _month_present(q, m, expected)]
    if not missing:
        log(f"run {run_key} completed (cached) -> {path.name}")
        return q
    t0 = time.time()
    M = X.to_numpy()
    M0 = np.nan_to_num(M)
    for h in HORIZONS:
        t1 = time.time()
        yv = _Y[h].to_numpy()
        ok = ft.ok_mask_for(_A_ORIG, _Y[h])
        pr = tr.fit_ridge(M0, yv, _T, ok, alpha=5000.0, purge_hours=73,
                          month_starts=missing)
        pg = tr.fit_gbm(M, yv, _T, ok, purge_hours=73,
                        month_starts=missing, seeds=seeds, n_jobs=N_JOBS)
        for m in missing:
            te = (_T > m) & (_T <= m + pd.offsets.MonthBegin(1))
            q.loc[te, f"{prefix}|{h}|ridge"] = pr[te]
            for s in range(int(seeds)):
                q.loc[te, f"{prefix}|{h}|gbm{s}"] = pg[s][te]
        log(f"  run {run_key} h={h} done in {time.time()-t1:.1f}s "
            f"(months={len(missing)})")
    rc.atomic_write_parquet(q, path)
    el = time.time() - t0
    log(f"run {run_key} completed elapsed={el:.1f}s months={len(missing)} "
        f"-> {path.name}")
    del M, M0
    gc.collect()
    return q


def signal_single_seed(Q, prefix):
    return r7.signal_single_seed(Q, prefix)


def eval_result(Q, prefix, idx, i1, seeds=5):
    sig = (pl.signal_v3(Q, prefix) if int(seeds) == 5
           else signal_single_seed(Q, prefix))
    return pl.evaluate_signal(sig, _Z, _T, idx, i1, window=1080,
                              cost_bps=COST, offset=1, av_full=_AV)


def metric_core(res):
    a, s, d = ev.stats(res["pnl"])
    return {"annual": float(a), "sharpe": float(s), "drawdown": float(d)}


def metric_table(res, years=()):
    out = metric_core(res)
    yr = _T[np.asarray(res["idx"])].year.to_numpy()
    x = res["pnl"]
    out["years"] = {str(int(y)): float(ev.stats(x[yr == y])[0])
                    for y in years if int((yr == y).sum()) > 0}
    out["longest_stagnation_days"] = dc.longest_stagnation_days(x)
    out["trades"] = dc.count_trades(res["position"])
    out["profit_factor"] = dc.profit_factor(x)
    out["n_decisions"] = int(len(res["idx"]))
    return out


# ------------------------------------------------------------- reproduction
def reproduction_stage():
    global _BASE
    Q_v3 = pd.read_parquet(RESEARCH / "pred_v3.parquet")
    idx_full, i1_full = pl.decision_indices(_T, "2024-01-01", "2026-12-15")
    idx_is, i1_is = pl.decision_indices(_T, "2024-01-01", "2025-07-01")
    idx_oos, i1_oos = pl.decision_indices(_T, "2025-07-01", "2026-12-15")
    sigB = pl.signal_v3(Q_v3, "base_dom")
    baseFullRes = pl.evaluate_signal(sigB, _Z, _T, idx_full, i1_full,
                                     window=1080, cost_bps=COST, offset=1,
                                     av_full=_AV)
    baseFullMet = metric_core(baseFullRes)
    diffs = {k: abs(baseFullMet[k] - EXPECTED_B[k])
             for k in ("annual", "sharpe", "drawdown")}
    ok = all(np.isfinite(v) and v <= TOL for v in diffs.values())
    log("v1 frozen reproduction:", json.dumps(baseFullMet),
        "expected", json.dumps(EXPECTED_B), "diffs", json.dumps(diffs),
        "ok", ok)
    if not ok:
        raise RuntimeError("v1 reproduction outside 0.01 tolerance: STOP")

    # Retrained base_dom month 2024-01 must equal pred_v3 columns.
    m_test = pd.Timestamp("2024-01-01")
    te_m = (_T > m_test) & (_T <= m_test + pd.offsets.MonthBegin(1))
    M_bd = _BASE_DOM.to_numpy()
    M_bd0 = np.nan_to_num(M_bd)
    month_diffs = {}
    t0 = time.time()
    for h in HORIZONS:
        yv = _Y[h].to_numpy()
        okh = ft.ok_mask_for(_A_ORIG, _Y[h])
        pr = tr.fit_ridge(M_bd0, yv, _T, okh, alpha=5000.0, purge_hours=73,
                          month_starts=[m_test])
        pg = tr.fit_gbm(M_bd, yv, _T, okh, purge_hours=73,
                        month_starts=[m_test], seeds=5, n_jobs=N_JOBS)
        col_r = f"base_dom|{h}|ridge"
        month_diffs[col_r] = float(np.nanmax(np.abs(
            pr[te_m] - Q_v3.loc[te_m, col_r].to_numpy())))
        for s in range(5):
            col = f"base_dom|{h}|gbm{s}"
            month_diffs[col] = float(np.nanmax(np.abs(
                pg[s][te_m] - Q_v3.loc[te_m, col].to_numpy())))
    el_month = time.time() - t0
    max_month_diff = float(max(month_diffs.values()))
    ok_month = (np.isfinite(max_month_diff) and max_month_diff <= 1e-9
                and all(np.isfinite(v) for v in month_diffs.values()))
    log(f"retrained month base_dom 2024-01 elapsed={el_month:.1f}s "
        f"max_abs_diff={max_month_diff} ok={ok_month}")
    if not ok_month:
        raise RuntimeError("retrained base_dom month mismatch: STOP")
    del M_bd, M_bd0
    gc.collect()
    reproduction = {
        "v1_frozen": {**baseFullMet, "expected": EXPECTED_B,
                      "abs_diff": diffs, "tolerance": TOL,
                      "window": ["2024-01-01", "2026-12-15"],
                      "n_decisions": int(len(idx_full)), "ok": True},
        "one_month_base_dom": {"month": "2024-01",
                               "max_abs_diff": max_month_diff,
                               "tolerance": 1e-9, "per_column": month_diffs,
                               "elapsed_seconds": el_month, "ok": True},
        "ok": True,
    }
    rc.atomic_write_json(REPRO_PATH, reproduction)
    _BASE = {
        "Q_v3": Q_v3, "sigB": sigB,
        "baseFullRes": baseFullRes, "baseFullMet": baseFullMet,
        "idx_full": idx_full, "i1_full": i1_full,
        "idx_is": idx_is, "i1_is": i1_is,
        "idx_oos": idx_oos, "i1_oos": i1_oos,
    }
    return reproduction


# ------------------------------------------------------------------ features
def features_stage():
    global _FEATURES
    proof_path = OUT / "data_proof.json"
    if not proof_path.exists():
        raise RuntimeError("data_proof.json missing: run data_prep prove first")
    data_proof = json.loads(proof_path.read_text(encoding="utf-8"))
    if not data_proof.get("pass"):
        raise RuntimeError("data proof did not pass")
    manifest_path = OUT / "bookdepth_manifest.json"
    manifest = (json.loads(manifest_path.read_text(encoding="utf-8"))
                if manifest_path.exists() else {})
    flow_meta_path = OUT / "derived" / "footprint_5m_net.npz"
    net, flow_meta = dp.load_footprint_5m_net(cache_path=flow_meta_path)
    book = dp.load_bookdepth_arrays()
    log("bookdepth arrays:", json.dumps({
        "days": book["days"], "missing_days": book["missing_days"],
        "raw_rows": book["raw_rows"],
        "duplicates_dropped": book["duplicates_dropped"],
        "flow_finite_bins": flow_meta["finite_bins"],
        "flow_incomplete_bins": flow_meta["incomplete_bins"],
        "manifest_days_ok": manifest.get("days_ok"),
        "manifest_missing404": manifest.get("missing_404"),
        "all_checksum_ok": manifest.get("all_checksum_ok"),
    }))
    t0 = time.time()
    dom_feats = dc.build_domdyn_features(
        _T, book["ts"], book["b1"], book["a1"], net, W=1440, min_periods=1000)
    assert list(dom_feats.columns) == dc.DOM_COLUMNS
    assert dom_feats.shape == (len(_T), 15)
    log(f"DOM-dynamics features built in {time.time()-t0:.1f}s: "
        f"shape={dom_feats.shape} finite={int(np.isfinite(dom_feats.to_numpy()).sum())}")

    # real-data garbage-future causality proof
    cutoff = pd.Timestamp("2025-01-15 12:00")
    k = int(np.flatnonzero(_T == cutoff)[0])
    cut_ms = int(pd.Timestamp(cutoff).value // 1_000_000)
    cut_bin = (k + 1) * dc.BINS_PER_HOUR
    ts2 = book["ts"].copy()
    b1_2 = book["b1"].copy()
    a1_2 = book["a1"].copy()
    future = ts2 >= cut_ms
    b1_2[future] = 1.0e9
    a1_2[future] = 1.0e-6
    net2 = net.copy()
    net2[cut_bin:] = -1.0e9
    t1 = time.time()
    dom2 = dc.build_domdyn_features(
        _T, ts2, b1_2, a1_2, net2, W=1440, min_periods=1000)
    a = dom_feats.iloc[:k + 1].to_numpy(dtype=float)
    b = dom2.iloc[:k + 1].to_numpy(dtype=float)
    nan_mismatch = int(np.sum(np.isnan(a) != np.isnan(b)))
    fin = np.isfinite(a) & np.isfinite(b)
    max_diff = float(np.max(np.abs(a[fin] - b[fin]))) if fin.any() else 0.0
    cause = {
        "cutoff_time": str(cutoff), "cutoff_row": int(k),
        "corrupted": "snapshots ts>=cutoff and flow bins ending after cutoff",
        "rows_compared": int(k + 1),
        "nan_mismatch": nan_mismatch, "max_abs_diff": max_diff,
        "pass": bool(nan_mismatch == 0 and max_diff <= 1e-12),
        "elapsed_seconds": float(time.time() - t1),
    }
    log("causality garbage-future proof:", json.dumps(cause))
    if not cause["pass"]:
        raise RuntimeError("causality proof failed: STOP")

    dom_feats = dom_feats.astype("float32")
    rc.atomic_write_parquet(dom_feats, FEAT_PATH)
    coverage = {c: {
        "finite": int(np.isfinite(dom_feats[c].to_numpy()).sum()),
        "first_finite": str(dom_feats[c].first_valid_index()),
    } for c in dc.DOM_COLUMNS}
    meta = {
        "created_utc": _utc(),
        "shape": list(dom_feats.shape),
        "columns": dc.DOM_COLUMNS,
        "c2_columns": dc.C2_COLUMNS,
        "coverage": coverage,
        "causality": cause,
        "data_proof": {
            "path": str(proof_path),
            "random_pass": data_proof.get("random_pass"),
            "full_pass": data_proof.get("full_rebuild", {}).get("pass"),
            "random_max_abs_diff": data_proof.get("random_max_abs_diff"),
            "full_max_abs_diff": data_proof.get("full_rebuild", {}).get("max_abs_diff"),
        },
        "flow_meta": flow_meta,
        "book_meta": {k2: v for k2, v in book.items()
                      if k2 not in ("ts", "b1", "a1")},
        "manifest_summary": {
            "days_expected": manifest.get("days_expected"),
            "days_ok": manifest.get("days_ok"),
            "missing_404": manifest.get("missing_404"),
            "errors": manifest.get("errors"),
            "all_checksum_ok": manifest.get("all_checksum_ok"),
            "zips_retained": manifest.get("zips_retained"),
        },
    }
    rc.atomic_write_json(FEAT_META, meta)
    _FEATURES = dom_feats
    return dom_feats, meta


# ------------------------------------------------------------- IN SAMPLE
def selection_stage(dom_feats):
    B = _BASE
    base_is_res = eval_result(B["Q_v3"], "base_dom", B["idx_is"], B["i1_is"])
    base_is_met = metric_table(base_is_res, years=(2024, 2025))
    log("IN SAMPLE v1:", json.dumps(base_is_met))

    X1 = pd.concat([_BASE_DOM, dom_feats[dc.DOM_COLUMNS]], axis=1).astype("float32")
    X2 = pd.concat([_BASE_DOM, dom_feats[dc.C2_COLUMNS]], axis=1).astype("float32")
    Q1 = fit_or_load_run("cand_C1", X1, "C1", IS_MS, 5)
    Q2 = fit_or_load_run("cand_C2", X2, "C2", IS_MS, 5)
    res1 = eval_result(Q1, "C1", B["idx_is"], B["i1_is"], seeds=5)
    res2 = eval_result(Q2, "C2", B["idx_is"], B["i1_is"], seeds=5)
    met1 = metric_table(res1, years=(2024, 2025))
    met2 = metric_table(res2, years=(2024, 2025))
    log("IN SAMPLE C1:", json.dumps(met1))
    log("IN SAMPLE C2:", json.dumps(met2))
    sel = dc.select_in_sample(base_is_met, {"C1": met1, "C2": met2})
    payload = {
        "chosen": sel["chosen"],
        "eligible": sel["eligible"],
        "protocol_sha256": EXPECTED_PROTOCOL_HASH,
        "window": ["2024-01-01", "2025-07-01"],
        "base_in_sample": base_is_met,
        "candidates_in_sample": {"C1": met1, "C2": met2},
        "rule": ("eligible iff Sharpe >= base+0.05 and annual >= base; "
                 "choose higher Sharpe (exact tie C1 then C2); none -> "
                 "NO IMPROVEMENT"),
    }
    if SEL_PATH.exists():
        existing = ic.load_selection_checked(SEL_PATH)
        if existing.get("chosen") != sel["chosen"]:
            raise RuntimeError("existing selection chosen differs: STOP")
        if existing.get("protocol_sha256") != EXPECTED_PROTOCOL_HASH:
            raise RuntimeError("existing selection protocol differs: STOP")
        written = existing
        log(f"SELECTION existing kept (not overwritten) chosen={written['chosen']} "
            f"timestamp={written.get('timestamp')} path={SEL_PATH}")
    else:
        written = ic.write_selection(SEL_PATH, payload)
        log(f"SELECTION written BEFORE any OOS number: chosen={written['chosen']} "
            f"eligible={written['eligible']} timestamp={written['timestamp']} "
            f"path={SEL_PATH}")
    return {
        "base_res": base_is_res, "base_met": base_is_met,
        "C1_res": res1, "C1_met": met1, "C2_res": res2, "C2_met": met2,
        "candidates_met": {"C1": met1, "C2": met2},
        "selection_file": {"path": str(SEL_PATH), **written},
        "X1": X1, "X2": X2, "Q1": Q1, "Q2": Q2,
    }


# ------------------------------------------------------------- OUT OF SAMPLE
def _remove_5_annual(res):
    x5 = ev.remove_episodes(res["pnl"], res["position"], n_best=5, n_worst=0)
    a, s, d = ev.stats(x5)
    return {"annual": float(a), "sharpe": float(s), "drawdown": float(d)}


def oos_stage(dom_feats, sel_stage):
    B = _BASE
    # load/verify selection file before any OOS number
    selected = ic.load_selection_checked(SEL_PATH)
    chosen = selected.get("chosen")
    log("OOS stage entered after valid selection file; chosen =", chosen)

    # complete candidate OOS months for BOTH C1/C2 (table is required even if none)
    Q1 = fit_or_load_run("cand_C1", sel_stage["X1"], "C1", B_MS, 5)
    Q2 = fit_or_load_run("cand_C2", sel_stage["X2"], "C2", B_MS, 5)
    base_oos_res = eval_result(B["Q_v3"], "base_dom", B["idx_oos"], B["i1_oos"])
    c1_oos_res = eval_result(Q1, "C1", B["idx_oos"], B["i1_oos"], seeds=5)
    c2_oos_res = eval_result(Q2, "C2", B["idx_oos"], B["i1_oos"], seeds=5)
    base_oos_met = metric_table(base_oos_res, years=(2025, 2026))
    c1_oos_met = metric_table(c1_oos_res, years=(2025, 2026))
    c2_oos_met = metric_table(c2_oos_res, years=(2025, 2026))
    log("OUT OF SAMPLE v1:", json.dumps(base_oos_met))
    log("OUT OF SAMPLE C1:", json.dumps(c1_oos_met))
    log("OUT OF SAMPLE C2:", json.dumps(c2_oos_met))
    oos_table = {"v1": base_oos_met, "C1": c1_oos_met, "C2": c2_oos_met}

    out = {
        "table": oos_table,
        "base_res": base_oos_res, "base_met": base_oos_met,
        "C1_res": c1_oos_res, "C1_met": c1_oos_met,
        "C2_res": c2_oos_res, "C2_met": c2_oos_met,
        "gates": None, "gates_bool": None, "verdict": "NO IMPROVEMENT",
    }
    if chosen is None:
        log("no eligible in-sample candidate: skipping gates and 100 fakes; "
            "verdict NO IMPROVEMENT")
        return out

    cand_res = c1_oos_res if chosen == "C1" else c2_oos_res
    cand_met = c1_oos_met if chosen == "C1" else c2_oos_met
    added_cols = dc.DOM_COLUMNS if chosen == "C1" else dc.C2_COLUMNS
    added_df = dom_feats[added_cols].copy()
    Xcand = sel_stage["X1"] if chosen == "C1" else sel_stage["X2"]

    g1 = dc.gate_g1(cand_met["sharpe"], base_oos_met["sharpe"],
                    cand_met["annual"], base_oos_met["annual"])
    g2 = dc.gate_g2(cand_met["drawdown"], base_oos_met["drawdown"])
    cand5 = _remove_5_annual(cand_res)
    base5 = _remove_5_annual(base_oos_res)
    g4 = dc.gate_g4(cand5["annual"], base5["annual"])

    # G5: added columns 1 h stale (shift forward without wrap), 5 seeds, OOS eval
    delayed = added_df.shift(1)
    Xg5 = pd.concat([_BASE_DOM, delayed], axis=1).astype("float32")
    Qg5 = fit_or_load_run("G5_delay1", Xg5, "G5", OOS_MS, 5)
    g5_res = eval_result(Qg5, "G5", B["idx_oos"], B["i1_oos"], seeds=5)
    g5_met = metric_core(g5_res)
    g5_gain = float(g5_met["sharpe"] - base_oos_met["sharpe"])
    g5_gain_annual = float(g5_met["annual"] - base_oos_met["annual"])
    g5 = dc.gate_g5(g5_met["sharpe"], base_oos_met["sharpe"])
    log(f"G5 delay1h: sharpe={g5_met['sharpe']:.5f} gain={g5_gain:.5f} "
        f"annual_gain={g5_gain_annual:.3f} pass={g5}")

    # G3: one-seed real + 100 circular shifts of added columns together
    Qreal = fit_or_load_run("G3_real", Xcand, "G3real", OOS_MS, 1)
    real_res = eval_result(Qreal, "G3real", B["idx_oos"], B["i1_oos"], seeds=1)
    real_met = metric_core(real_res)
    log(f"G3 real one-seed: sharpe={real_met['sharpe']:.5f} "
        f"annual={real_met['annual']:.3f}")

    store = rc.ShiftStore(SHIFTS_DIR)

    def run_shift_job(index):
        t0 = time.time()
        kdays = int(_PLAN_SHIFTS[index])
        shifted = rc.roll_f2_columns(added_df, kdays)
        Xs = pd.concat([_BASE_DOM, shifted], axis=1).astype("float32")
        pref = f"G3s{index:03d}"
        Qs = fit_or_load_run(f"G3_shift_{index:03d}", Xs, pref, OOS_MS, 1)
        res_s = eval_result(Qs, pref, B["idx_oos"], B["i1_oos"], seeds=1)
        met_s = metric_core(res_s)
        el = time.time() - t0
        return {
            "index": int(index), "shift_days": kdays,
            "shift_rows": int(kdays * 24), "seed": 1,
            "A": {"annual": met_s["annual"], "sharpe": met_s["sharpe"],
                  "drawdown": met_s["drawdown"]},
            "B": {"not_applicable": True},
            "mean_sharpe_gain": float(met_s["sharpe"] - base_oos_met["sharpe"]),
            "elapsed_seconds": float(el),
        }

    def do_shift(index):
        cached, payload = rc.run_with_resume(store, index, run_shift_job)
        _TRACKER.add(index, payload)
        log(f"G3 shift {index:03d} {'cached' if cached else 'completed'} "
            f"days={int(payload['shift_days'])} "
            f"sharpe={float(payload['A']['sharpe']):.5f} "
            f"elapsed={0.0 if cached else float(payload.get('elapsed_seconds', 0.0)):.1f}s")
        return payload

    # one completed shift early for launch verification, then the rest
    do_shift(0)
    for j in range(1, dc.N_SHIFTS):
        do_shift(j)
    if not _TRACKER.complete:
        raise RuntimeError("G3 not all 100 shifts complete")
    fakes = [store.load(j) for j in range(dc.N_SHIFTS)]
    if any(f is None for f in fakes):
        raise RuntimeError("missing G3 shift result file")
    fake_sharpes = [float(f["A"]["sharpe"]) for f in fakes]
    p_g3 = dc.g3_p_value(real_met["sharpe"], fake_sharpes)
    g3 = dc.gate_g3(p_g3)
    dc.log_event_no_early_p(_TRACKER, {"p_value": p_g3})
    log(f"G3 complete after 100 shifts: real_sharpe={real_met['sharpe']:.5f} "
        f"p={p_g3:.5f} threshold={dc.G3_P_THRESHOLD} pass={g3}")

    gates_bool = {"G1": bool(g1), "G2": bool(g2), "G3": bool(g3),
                  "G4": bool(g4), "G5": bool(g5)}
    verdict = dc.verdict_v11(gates_bool, chosen)
    log("gates:", json.dumps(gates_bool), "verdict:", verdict)
    gates_detail = {
        "G1": {
            "description": "OOS Sharpe >= v1+0.10 and annual >= v1",
            "candidate_sharpe": cand_met["sharpe"],
            "base_sharpe": base_oos_met["sharpe"],
            "sharpe_threshold": base_oos_met["sharpe"] + 0.10,
            "candidate_annual": cand_met["annual"],
            "base_annual": base_oos_met["annual"],
            "pass": bool(g1),
        },
        "G2": {
            "description": "OOS max drawdown <= v1",
            "candidate_drawdown": cand_met["drawdown"],
            "base_drawdown": base_oos_met["drawdown"],
            "pass": bool(g2),
        },
        "G3": {
            "description": ("100 circular shifts (>=30 days) of all added "
                           "columns together, one tree seed real/fakes, "
                           "one-sided p of OOS Sharpe <= 0.05"),
            "real_one_seed": real_met,
            "p_one_sided": float(p_g3),
            "n_shifts": dc.N_SHIFTS,
            "seed": dc.SHIFT_SEED,
            "min_days": dc.MIN_SHIFT_DAYS,
            "shifts_days": [int(x) for x in _PLAN_SHIFTS],
            "fakes": [{"index": int(f["index"]),
                       "shift_days": int(f["shift_days"]),
                       "sharpe": float(f["A"]["sharpe"]),
                       "annual": float(f["A"]["annual"]),
                       "drawdown": float(f["A"]["drawdown"])}
                      for f in fakes],
            "threshold": dc.G3_P_THRESHOLD,
            "pass": bool(g3),
        },
        "G4": {
            "description": "OOS annual after removing each series' own 5 best "
                           "episodes: candidate > v1",
            "candidate_after_5": cand5,
            "base_after_5": base5,
            "pass": bool(g4),
        },
        "G5": {
            "description": "added columns 1 h stale: OOS Sharpe gain > 0",
            "delayed_metrics": g5_met,
            "sharpe_gain": g5_gain,
            "annual_gain": g5_gain_annual,
            "base_sharpe": base_oos_met["sharpe"],
            "pass": bool(g5),
        },
    }
    out.update({
        "gates": gates_detail,
        "gates_bool": gates_bool,
        "verdict": verdict,
        "chosen": chosen,
        "added_columns": list(added_cols),
        "G5_res": g5_met,
    })
    return out


# ---------------------------------------------------------------------- main
def main_flow():
    priority_info = set_priority()
    proto = check_protocol()
    OUT.mkdir(parents=True, exist_ok=True)
    PRED_DIR.mkdir(parents=True, exist_ok=True)
    SHIFTS_DIR.mkdir(parents=True, exist_ok=True)
    src_dec = HERE / "DECISIONS.md"
    dst_dec = OUT / "DECISIONS.md"
    if not dst_dec.exists() or src_dec.read_bytes() != dst_dec.read_bytes():
        shutil.copyfile(src_dec, dst_dec)
    log("DECISIONS copied to output:", dst_dec)
    log("artifacts:", json.dumps(artifact_magic()))
    load_all_data()
    plan = build_or_load_plan()
    global _PLAN_SHIFTS
    _PLAN_SHIFTS = list(plan["g3"]["shifts_days"])
    if len(_PLAN_SHIFTS) != dc.N_SHIFTS:
        raise RuntimeError("plan shift count mismatch")

    t_start_all = time.time()
    reproduction = reproduction_stage()
    dom_feats, feat_meta = features_stage()
    sel_stage = selection_stage(dom_feats)
    ic.load_selection_checked(SEL_PATH)
    oos = oos_stage(dom_feats, sel_stage)
    log("selection file verified before/through OOS stage")

    # required in/out table for v1/C1/C2
    in_table = {"v1": sel_stage["base_met"],
                "C1": sel_stage["C1_met"],
                "C2": sel_stage["C2_met"]}
    results = {
        "protocol": {
            "source": str(RESEARCH / "PROTOCOL_V11_DOM_DYNAMICS.md"),
            "reference_copy": str(REF_PROTO),
            "sealed_sha256_file": str(SEALED_SHA),
            **proto,
        },
        "decisions_file": str(HERE / "DECISIONS.md"),
        "decisions_output_copy": str(dst_dec),
        "machine": {"priority": priority_info, **artifact_magic()},
        "plan": {"path": str(PLAN_PATH),
                 "shifts_days": _PLAN_SHIFTS,
                 "shift_seed": dc.SHIFT_SEED,
                 "min_days": dc.MIN_SHIFT_DAYS,
                 "n_shifts": dc.N_SHIFTS,
                 "month_schedules": plan["month_schedules"]},
        "reproduction": reproduction,
        "features": {
            "path": str(FEAT_PATH),
            "meta_path": str(FEAT_META),
            "shape": list(dom_feats.shape),
            "columns": dc.DOM_COLUMNS,
            "c2_columns": dc.C2_COLUMNS,
            "causality": feat_meta["causality"],
            "data_proof": feat_meta["data_proof"],
            "flow_meta": feat_meta["flow_meta"],
            "book_meta": feat_meta["book_meta"],
            "manifest_summary": feat_meta["manifest_summary"],
        },
        "windows": {
            "in_sample": ["2024-01-01", "2025-07-01"],
            "out_of_sample": ["2025-07-01", "2026-12-15"],
            "n_decisions": {
                "full": int(len(_BASE["idx_full"])),
                "in_sample": int(len(_BASE["idx_is"])),
                "out_of_sample": int(len(_BASE["idx_oos"])),
            },
        },
        "table_in_sample": in_table,
        "selection": sel_stage["selection_file"],
        "table_out_of_sample": oos["table"],
        "gates": oos["gates"],
        "gates_bool": oos["gates_bool"],
        "verdict": oos["verdict"],
        "elapsed_seconds": float(time.time() - t_start_all),
    }
    rc.atomic_write_json(RESULTS_PATH, results)
    log("wrote results.json:", RESULTS_PATH,
        "elapsed", round(results["elapsed_seconds"], 1), "s")
    log("VERDICT", results["verdict"])
    return results


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    _LOG_FH = open(LOG_PATH, "a", encoding="utf-8")
    try:
        log("arv V11 DOM-dynamics sealed study; output", OUT)
        res = main_flow()
        final_line(f"DONE elapsed={res['elapsed_seconds']:.1f}s "
                   f"verdict={res['verdict']} results={RESULTS_PATH}")
        if _LOG_FH is not None:
            _LOG_FH.close()
            _LOG_FH = None
    except Exception as exc:  # noqa: BLE001
        log("ERROR:", repr(exc))
        log(traceback.format_exc())
        final_line(f"FAILED {type(exc).__name__}: {exc}")
        if _LOG_FH is not None:
            _LOG_FH.close()
            _LOG_FH = None
        sys.exit(1)
