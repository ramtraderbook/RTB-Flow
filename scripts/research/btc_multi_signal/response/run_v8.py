"""V8 flow-response post-hoc study runner.

Order:
  1. hash check, priority check, copy DECISIONS, save fixed plan (shift list and
     seeds) BEFORE any fit;
  2. reproduce the four saved-prediction references and one retrained B F2 month;
  3. real R1 one-seed -> shift 0 -> variant 0 -> shifts 1..99 -> variants 1..7 ->
     R4 delays -> R1 p-value (only after all 100 shifts) -> R3/R5/R2/R4 gates,
     verdict, descriptives, results.json, final DONE/FAILED log line.

Resumable per run: prediction parquets and one JSON result file per shift are
written atomically and reused only if complete and valid. LightGBM n_jobs=4,
one fit at a time, process priority BELOW_NORMAL verified in-process.
"""

from __future__ import annotations

import ctypes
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
           str(HERE.parent / "stress"), str(HERE.parent / "drought")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import response_core as rc  # noqa: E402
import improve_core as ic  # noqa: E402
import run_v7 as r7  # noqa: E402
import evaluate as ev  # noqa: E402
import features as ft  # noqa: E402
import pipeline as pl  # noqa: E402
import train as tr  # noqa: E402

RESEARCH = Path("D:/RTB-Flow/results/multi_signal")
V7 = RESEARCH / "improve" / "v7"
OUT = RESEARCH / "response" / "v8"
PRED_DIR = OUT / "pred"
SHIFTS_DIR = OUT / "shifts"
LOG_PATH = OUT / "run.log"
PLAN_PATH = OUT / "plan.json"
REPRO_PATH = OUT / "reproduction.json"
RESULTS_PATH = OUT / "results.json"
REF_PROTO = HERE.parent / "reference" / "PROTOCOL_V8_RESPONSE.md"
SEALED_SHA = RESEARCH / "PROTOCOL_V8_RESPONSE.sha256"
EXPECTED_PROTOCOL_HASH = (
    "0a3d273bda55c65b8fec475dd01bf547026cf27f5a417fefa031e6be26646398"
)

EXPECTED_REPRO_SHARPE = {
    "A_base": 1.515775,
    "A_F2": 1.5665,
    "B_base": 1.316346,
    "B_F2": 1.7114,
}
REPRO_TOL = 1e-3
MONTH_TOL = 1e-9
COST = 6.5
HORIZONS = (8, 24, 72)
N_JOBS = 4
A_MS = r7.A_MS
B_MS = r7.B_MS

_LOG_FH = None
_TRACKER = rc.ShiftTracker(expected=rc.R1_N_SHIFTS)


def _utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(*a):
    line = f"{_utc()} " + " ".join(str(x) for x in a)
    print(line, flush=True)
    if _LOG_FH is not None:
        _LOG_FH.write(line + "\n")
        _LOG_FH.flush()


def final_line(text):
    """Write the final line without a timestamp prefix (DONE/FAILED)."""
    print(text, flush=True)
    if _LOG_FH is not None:
        _LOG_FH.write(text + "\n")
        _LOG_FH.flush()


def safe_log_event(payload, tracker=None):
    trk = tracker if tracker is not None else _TRACKER
    rc.assert_no_early_p_value(trk, payload)
    log(json.dumps(payload, default=float))


def set_priority():
    info = r7.set_low_priority()
    log("priority verified:", json.dumps(info, default=float))
    if not info.get("below_normal_verified"):
        raise RuntimeError(f"below-normal priority not verified: {info}")
    return info


def check_protocol():
    h = hashlib.sha256(REF_PROTO.read_bytes()).hexdigest()
    sealed_text = SEALED_SHA.read_text(encoding="utf-8")
    lines = [ln.strip() for ln in sealed_text.splitlines() if ln.strip()]
    sealed = ""
    m = re.search(r"\b[0-9a-fA-F]{64}\b", sealed_text)
    if m:
        sealed = m.group(0).lower()
    src = RESEARCH / "PROTOCOL_V8_RESPONSE.md"
    identical = src.exists() and REF_PROTO.read_bytes() == src.read_bytes()
    ok = (h == sealed and h == EXPECTED_PROTOCOL_HASH and identical)
    log(f"protocol sha256 {h}; sealed {sealed}; copy_identical={identical}; "
        f"timestamp_line={lines[0] if lines else ''}; match={ok}")
    if not ok:
        raise RuntimeError("protocol hash/copy mismatch: STOP")
    return h


def artifact_magic():
    return {
        "python": sys.version.split()[0],
        "numpy": np.__version__,
        "pandas": pd.__version__,
        "lightgbm_n_jobs": N_JOBS,
        "blas_env": "venv default (reference-matching); BLAS env not overridden",
        "omp_threads": os.environ.get("OMP_NUM_THREADS"),
        "one_fit_at_a_time": True,
    }


def expected_run_columns(prefix, seeds):
    cols = []
    for h in HORIZONS:
        cols.append(f"{prefix}|{h}|ridge")
        for s in range(int(seeds)):
            cols.append(f"{prefix}|{h}|gbm{s}")
    return cols


# ------------------------------------------------------------------- state
_Z = None
_T = None
_AV = None
_A_ORIG = None
_Y = None
_FEATURES = None
_BASE_COLS = None
_DOM_COLS = None
_F2_SAVED = None
_IDX_A = _I1_A = _IDX_B = _I1_B = None
_BASE = {}


def load_all_data():
    global _Z, _T, _AV, _A_ORIG, _Y, _FEATURES, _BASE_COLS, _DOM_COLS
    global _F2_SAVED, _IDX_A, _I1_A, _IDX_B, _I1_B
    z = np.load(RESEARCH / "hourly.npz")
    Q_v3 = pd.read_parquet(RESEARCH / "pred_v3.parquet")
    t = Q_v3.index
    n = len(t)
    assert n == len(z["pc"]) == 61056
    A_orig, Bp, Dm, t_feat, vol, _tb, _ts = ft.build_features(
        z, r7.DOM_PATH, W=1440)
    assert (t_feat == t).all()
    features = pd.read_parquet(V7 / "features.parquet")
    expected_cols = (list(Bp.columns) + list(Dm.columns)
                     + list(ic.F1_COLUMNS) + list(ic.F2_COLUMNS)
                     + list(ic.F3_COLUMNS))
    assert list(features.columns) == expected_cols, "feature columns mismatch"
    assert (features.index == t).all(), "feature index mismatch"
    features = features.astype("float32")
    Y = ft.build_targets(z, t, vol, HORIZONS)
    idxA, i1A = pl.decision_indices(t, "2021-01-01", "2024-01-01")
    idxB, i1B = pl.decision_indices(t, "2024-01-01", "2026-12-15")
    _Z, _T, _AV = z, t, pl.vol_scale(z)
    _A_ORIG, _Y = A_orig, Y
    _FEATURES = features
    _BASE_COLS = list(Bp.columns)
    _DOM_COLS = list(Dm.columns)
    _F2_SAVED = features[list(ic.F2_COLUMNS)].copy()
    _IDX_A, _I1_A, _IDX_B, _I1_B = idxA, i1A, idxB, i1B
    log(f"data loaded: n={n} A_decisions={len(idxA)} B_decisions={len(idxB)} "
        f"features={features.shape}")


def build_or_load_plan():
    n_days = len(_T) // 24
    shifts = rc.sample_shifts(n_days, n_draws=rc.R1_N_SHIFTS,
                              min_days=rc.R1_MIN_DAYS, seed=rc.R1_SEED)
    plan = {
        "protocol_sha256": EXPECTED_PROTOCOL_HASH,
        "created_utc": _utc(),
        "r1": {
            "n_shifts": rc.R1_N_SHIFTS,
            "min_days": rc.R1_MIN_DAYS,
            "n_days": int(n_days),
            "shift_seed": rc.R1_SEED,
            "shifts_days": shifts,
            "tree_seed": 1,
            "tree_seeds": [1],
            "statistic": ("mean over A and B of one-seed Sharpe gain over "
                          "the frozen 5-seed base"),
        },
        "r2_variants": rc.r2_variants(),
        "r4_delays_hours": [1, 24],
        "gbm_seeds_5": [1, 2, 3, 4, 5],
        "lightgbm_n_jobs": N_JOBS,
        "thresholds": {
            "R1_p": rc.R1_P_THRESHOLD,
            "R2_min_count": rc.R2_MIN_COUNT,
        },
    }
    if PLAN_PATH.exists():
        existing = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
        old = existing.get("r1", {}).get("shifts_days")
        if old != shifts:
            raise RuntimeError("existing plan.json shifts differ: STOP")
        if existing.get("r1", {}).get("tree_seeds") != [1]:
            raise RuntimeError("existing plan.json seeds differ: STOP")
        log("plan loaded (fixed before fits):", PLAN_PATH,
            "shifts_sha256=", hashlib.sha256(
                json.dumps(old).encode()).hexdigest()[:16])
        return existing
    rc.atomic_write_json(PLAN_PATH, plan)
    log("plan saved BEFORE first fit:", PLAN_PATH,
        "shifts_sha256=", hashlib.sha256(
            json.dumps(shifts).encode()).hexdigest()[:16],
        "shift_seed=", rc.R1_SEED, "min_days=", rc.R1_MIN_DAYS,
        "n_shifts=", rc.R1_N_SHIFTS)
    return plan


# ------------------------------------------------------------------ model IO
def load_or_fit_run(run_key, X, prefix, month_starts, seeds, Y):
    if N_JOBS > 4:
        raise RuntimeError("LightGBM n_jobs must be <= 4")
    path = PRED_DIR / f"pred_{run_key}.parquet"
    expected = expected_run_columns(prefix, seeds)
    cached = rc.load_valid_predictions(path, len(X), expected)
    if cached is not None and cached.index.equals(X.index):
        log(f"run {run_key} completed (cached) elapsed=0.0s -> {path.name}")
        return cached
    t0 = time.time()
    M = X.to_numpy()
    M0 = np.nan_to_num(M)
    ridge, gbm = {}, {}
    for h in HORIZONS:
        yv = Y[h].to_numpy()
        ok = ft.ok_mask_for(_A_ORIG, Y[h])
        ridge[h] = tr.fit_ridge(M0, yv, X.index, ok, alpha=5000.0,
                                purge_hours=73, month_starts=month_starts)
        gbm[h] = tr.fit_gbm(M, yv, X.index, ok, purge_hours=73,
                            month_starts=month_starts, seeds=seeds,
                            n_jobs=N_JOBS)
    Qd = {}
    for h in HORIZONS:
        Qd[f"{prefix}|{h}|ridge"] = ridge[h]
        for s in range(int(seeds)):
            Qd[f"{prefix}|{h}|gbm{s}"] = gbm[h][s]
    Q = pd.DataFrame(Qd, index=X.index)
    rc.atomic_write_parquet(Q, path)
    el = time.time() - t0
    log(f"run {run_key} completed elapsed={el:.1f}s -> {path.name}")
    del M, M0, ridge, gbm
    gc.collect()
    return Q


def feature_frame_A(f2):
    return pd.concat([_FEATURES[_BASE_COLS], f2], axis=1)


def feature_frame_B(f2):
    return pd.concat([_FEATURES[_BASE_COLS + _DOM_COLS], f2], axis=1)


# --------------------------------------------------------------- reproduction
def reproduction_stage():
    global _BASE
    pred_Abase = pd.read_parquet(V7 / "pred_A_base.parquet")
    pred_AF2 = pd.read_parquet(V7 / "pred_A_F2.parquet")
    pred_BF2 = pd.read_parquet(V7 / "pred_B_F2.parquet")
    Q_v3 = pd.read_parquet(RESEARCH / "pred_v3.parquet")

    baseA_res, baseA_met = r7.eval_run(
        pred_Abase, "base", _Z, _T, _IDX_A, _I1_A, _AV, seeds=5,
        years=(2021, 2022, 2023))
    F2A_res, F2A_met = r7.eval_run(
        pred_AF2, "F2", _Z, _T, _IDX_A, _I1_A, _AV, seeds=5,
        years=(2021, 2022, 2023))
    baseB_res, baseB_met = r7.eval_run(
        Q_v3, "base_dom", _Z, _T, _IDX_B, _I1_B, _AV, seeds=5,
        years=(2024, 2025, 2026))
    F2B_res, F2B_met = r7.eval_run(
        pred_BF2, "B_F2", _Z, _T, _IDX_B, _I1_B, _AV, seeds=5,
        years=(2024, 2025, 2026))

    obs = {
        "A_base": baseA_met["sharpe"],
        "A_F2": F2A_met["sharpe"],
        "B_base": baseB_met["sharpe"],
        "B_F2": F2B_met["sharpe"],
    }
    diffs = {k: abs(float(obs[k]) - EXPECTED_REPRO_SHARPE[k]) for k in obs}
    ok_saved = all(np.isfinite(v) and v <= REPRO_TOL for v in diffs.values())
    log("reproduction saved predictions:", json.dumps(obs),
        "expected:", json.dumps(EXPECTED_REPRO_SHARPE),
        "diffs:", json.dumps(diffs), "ok:", ok_saved)
    if not ok_saved:
        raise RuntimeError("saved-prediction reproduction outside tolerance")

    # Retrained 2024-01 month of B F2 must equal pred_B_F2.
    m_test = pd.Timestamp("2024-01-01")
    te_m = (_T > m_test) & (_T <= m_test + pd.offsets.MonthBegin(1))
    X_bf2 = pd.concat(
        [_FEATURES[_BASE_COLS], _FEATURES[_DOM_COLS], _F2_SAVED], axis=1)
    M = X_bf2.to_numpy()
    M0 = np.nan_to_num(M)
    t_f0 = time.time()
    month_diffs = {}
    for h in HORIZONS:
        yv = _Y[h].to_numpy()
        ok = ft.ok_mask_for(_A_ORIG, _Y[h])
        pr = tr.fit_ridge(M0, yv, _T, ok, alpha=5000.0, purge_hours=73,
                          month_starts=[m_test])
        pg = tr.fit_gbm(M, yv, _T, ok, purge_hours=73,
                        month_starts=[m_test], seeds=5, n_jobs=N_JOBS)
        col_r = f"B_F2|{h}|ridge"
        month_diffs[col_r] = float(np.nanmax(np.abs(
            pr[te_m] - pred_BF2.loc[te_m, col_r].to_numpy())))
        for s in range(5):
            col = f"B_F2|{h}|gbm{s}"
            month_diffs[col] = float(np.nanmax(np.abs(
                pg[s][te_m] - pred_BF2.loc[te_m, col].to_numpy())))
    el_month = time.time() - t_f0
    max_month_diff = max(month_diffs.values())
    ok_month = (np.isfinite(max_month_diff)
                and max_month_diff <= MONTH_TOL
                and all(np.isfinite(v) for v in month_diffs.values()))
    log(f"reproduction month B_F2 2024-01 completed elapsed={el_month:.1f}s "
        f"max_abs_diff={max_month_diff} ok={ok_month}")
    if not ok_month:
        raise RuntimeError("retrained B F2 month mismatch: STOP")
    del M, M0
    gc.collect()

    reproduction = {
        "saved_predictions": {
            "A_base": {"metrics": baseA_met,
                       "expected_sharpe": EXPECTED_REPRO_SHARPE["A_base"],
                       "abs_diff_sharpe": diffs["A_base"]},
            "A_F2": {"metrics": F2A_met,
                     "expected_sharpe": EXPECTED_REPRO_SHARPE["A_F2"],
                     "abs_diff_sharpe": diffs["A_F2"]},
            "B_base": {"metrics": baseB_met,
                       "expected_sharpe": EXPECTED_REPRO_SHARPE["B_base"],
                       "abs_diff_sharpe": diffs["B_base"]},
            "B_F2": {"metrics": F2B_met,
                     "expected_sharpe": EXPECTED_REPRO_SHARPE["B_F2"],
                     "abs_diff_sharpe": diffs["B_F2"]},
            "sharpe_tolerance": REPRO_TOL,
            "ok": True,
        },
        "one_month_B_F2": {
            "month": "2024-01", "max_abs_diff": max_month_diff,
            "tolerance": MONTH_TOL, "per_column": month_diffs,
            "elapsed_seconds": el_month, "ok": True,
        },
        "ok": True,
    }
    rc.atomic_write_json(REPRO_PATH, reproduction)
    _BASE = {
        "A_base_res": baseA_res, "A_base_met": baseA_met,
        "A_F2_res": F2A_res, "A_F2_met": F2A_met,
        "B_base_res": baseB_res, "B_base_met": baseB_met,
        "B_F2_res": F2B_res, "B_F2_met": F2B_met,
    }
    return reproduction


# ------------------------------------------------------------- variant builders
def build_variant_f2(spec):
    vid = spec["id"]
    kw = spec["kwargs"]
    if vid == "agree_only":
        return _F2_SAVED[rc.AGREE_COLUMNS].copy()
    if vid == "slopes_only":
        return _F2_SAVED[rc.DEFAULT_SLOPE_COLUMNS].copy()
    base_for_f2 = _FEATURES[list(rc.AGREE_BASE_COLS)]
    computed = rc.build_f2_variant(
        _T, _Z["pc"], _Z["T"], base_for_f2, **kw).astype("float32")
    if "agree_window" in kw or "agree_horizon" in kw:
        out = computed[list(ic.F2_COLUMNS)].copy()
        for c in rc.DEFAULT_SLOPE_COLUMNS:
            out[c] = _F2_SAVED[c].to_numpy()
        return out
    if "slope_windows" in kw:
        sw = tuple(kw["slope_windows"])
        cols = rc.f2_variant_columns(slope_windows=sw)
        out = pd.DataFrame(index=_T)
        for c in cols:
            if c in rc.AGREE_COLUMNS:
                out[c] = _F2_SAVED[c].to_numpy()
            else:
                out[c] = computed[c].to_numpy()
        return out
    raise ValueError(f"unknown variant: {vid}")


# ----------------------------------------------------------------- R1 jobs
def run_shift_job(index):
    t0 = time.time()
    k = int(_TRACKER_PLAN_SHIFTS[index])
    shifted = rc.roll_f2_columns(_F2_SAVED, k)
    prefA = f"R1s{index:03d}A"
    prefB = f"R1s{index:03d}B"
    QA = load_or_fit_run(f"R1_shift_{index:03d}_A", feature_frame_A(shifted),
                         prefA, A_MS, 1, _Y)
    _, metA = r7.eval_run(QA, prefA, _Z, _T, _IDX_A, _I1_A, _AV,
                          seeds=1, years=(2021, 2022, 2023))
    QB = load_or_fit_run(f"R1_shift_{index:03d}_B", feature_frame_B(shifted),
                         prefB, B_MS, 1, _Y)
    _, metB = r7.eval_run(QB, prefB, _Z, _T, _IDX_B, _I1_B, _AV,
                          seeds=1, years=(2024, 2025, 2026))
    gainA = float(metA["sharpe"] - _BASE["A_base_met"]["sharpe"])
    gainB = float(metB["sharpe"] - _BASE["B_base_met"]["sharpe"])
    mean_gain = 0.5 * (gainA + gainB)
    el = time.time() - t0
    return {
        "index": int(index), "shift_days": k, "shift_rows": k * 24,
        "seed": 1,
        "A": {"annual": float(metA["annual"]),
              "sharpe": float(metA["sharpe"]),
              "drawdown": float(metA["drawdown"]), "gain": gainA},
        "B": {"annual": float(metB["annual"]),
              "sharpe": float(metB["sharpe"]),
              "drawdown": float(metB["drawdown"]), "gain": gainB},
        "mean_sharpe_gain": float(mean_gain),
        "elapsed_seconds": float(el),
    }


_TRACKER_PLAN_SHIFTS = []


def run_variant_job(idx, spec):
    t0 = time.time()
    vid = spec["id"]
    f2 = build_variant_f2(spec)
    prefA = f"R2v{idx:02d}A"
    prefB = f"R2v{idx:02d}B"
    QA = load_or_fit_run(f"R2_{vid}_A", feature_frame_A(f2), prefA,
                         A_MS, 5, _Y)
    resA, metA = r7.eval_run(QA, prefA, _Z, _T, _IDX_A, _I1_A, _AV,
                             seeds=5, years=(2021, 2022, 2023))
    QB = load_or_fit_run(f"R2_{vid}_B", feature_frame_B(f2), prefB,
                         B_MS, 5, _Y)
    resB, metB = r7.eval_run(QB, prefB, _Z, _T, _IDX_B, _I1_B, _AV,
                             seeds=5, years=(2024, 2025, 2026))
    sub = r7.subwindow_stats(resB, _T, _IDX_B, "2025-04-01", "2026-08-01")
    base_sub_annual = r7.subwindow_stats(
        _BASE["B_base_res"], _T, _IDX_B, "2025-04-01", "2026-08-01")["annual"]
    gainA = float(metA["sharpe"] - _BASE["A_base_met"]["sharpe"])
    gainB = float(metB["sharpe"] - _BASE["B_base_met"]["sharpe"])
    mean_gain = 0.5 * (gainA + gainB)
    el = time.time() - t0
    out = {
        "id": vid, "description": spec["description"],
        "kwargs": {k: (list(v) if isinstance(v, tuple) else v)
                   for k, v in spec["kwargs"].items()},
        "A": {**metA, "gain_sharpe": gainA},
        "B": {**metB, "gain_sharpe": gainB},
        "subwindow_2025_04_2026_07": sub,
        "base_subwindow_annual": float(base_sub_annual),
        "mean_sharpe_gain": float(mean_gain),
        "positive_mean_sharpe_gain": rc.positive_mean_sharpe_gain(mean_gain),
        "loses_less_than_base": rc.loses_less_than_base(
            sub["annual"], base_sub_annual),
        "elapsed_seconds": float(el),
    }
    log(f"variant {vid} completed A_sharpe={metA['sharpe']:.4f} "
        f"B_sharpe={metB['sharpe']:.4f} mean_gain={mean_gain:.4f} "
        f"sub_annual={sub['annual']:.4f} elapsed={el:.1f}s")
    return out


def run_delay_job(hours):
    t0 = time.time()
    delayed = rc.delay_features(_F2_SAVED, int(hours))
    prefA = f"R4d{int(hours)}A"
    prefB = f"R4d{int(hours)}B"
    QA = load_or_fit_run(f"R4_delay{int(hours)}_A",
                         feature_frame_A(delayed), prefA, A_MS, 5, _Y)
    _, metA = r7.eval_run(QA, prefA, _Z, _T, _IDX_A, _I1_A, _AV,
                          seeds=5, years=(2021, 2022, 2023))
    QB = load_or_fit_run(f"R4_delay{int(hours)}_B",
                         feature_frame_B(delayed), prefB, B_MS, 5, _Y)
    resB, metB = r7.eval_run(QB, prefB, _Z, _T, _IDX_B, _I1_B, _AV,
                             seeds=5, years=(2024, 2025, 2026))
    gainA = float(metA["sharpe"] - _BASE["A_base_met"]["sharpe"])
    gainB = float(metB["sharpe"] - _BASE["B_base_met"]["sharpe"])
    mean_gain = 0.5 * (gainA + gainB)
    sub = r7.subwindow_stats(resB, _T, _IDX_B, "2025-04-01", "2026-08-01")
    el = time.time() - t0
    out = {
        "delay_hours": int(hours),
        "A": {**metA, "gain_sharpe": gainA},
        "B": {**metB, "gain_sharpe": gainB},
        "subwindow_2025_04_2026_07": sub,
        "mean_sharpe_gain": float(mean_gain),
        "elapsed_seconds": float(el),
    }
    log(f"delay {int(hours)}h completed A_sharpe={metA['sharpe']:.4f} "
        f"B_sharpe={metB['sharpe']:.4f} mean_gain={mean_gain:.4f} "
        f"elapsed={el:.1f}s")
    return out


# -------------------------------------------------------------- descriptives
def double_cost_metrics(Q, prefix, idx, i1, seeds=5):
    sig = (pl.signal_v3(Q, prefix) if int(seeds) == 5
           else r7.signal_single_seed(Q, prefix))
    res = pl.evaluate_signal(sig, _Z, _T, idx, i1, window=1080,
                             cost_bps=2.0 * COST, offset=1, av_full=_AV)
    a, s, d = ev.stats(res["pnl"])
    return {"annual": float(a), "sharpe": float(s), "drawdown": float(d)}


def p_lower_is_better(observed, fakes):
    obs = float(observed)
    arr = np.asarray(fakes, dtype=float)
    if arr.size == 0 or not np.isfinite(obs) or not np.all(np.isfinite(arr)):
        raise ValueError("drawdown p inputs must be finite")
    return float((1.0 + float(np.sum(arr <= obs))) / (arr.size + 1.0))


def p_corr(x, y):
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    pear = float(np.corrcoef(x, y)[0, 1])
    spear = float(pd.Series(x).corr(pd.Series(y), method="spearman"))
    return {"pearson": pear, "spearman": spear}


def descriptives_stage(pred_Abase, pred_AF2, pred_BF2, Q_v3):
    # Double cost (13 bps) with same frozen signal/position pipeline.
    dc_obj = {
        "cost_bps": 2.0 * COST,
        "A": {
            "base": double_cost_metrics(pred_Abase, "base", _IDX_A, _I1_A, 5),
            "F2": double_cost_metrics(pred_AF2, "F2", _IDX_A, _I1_A, 5),
        },
        "B": {
            "base": double_cost_metrics(Q_v3, "base_dom", _IDX_B, _I1_B, 5),
            "F2": double_cost_metrics(pred_BF2, "B_F2", _IDX_B, _I1_B, 5),
        },
    }
    # Year table (annual returns already in metrics years dicts).
    year_table = {
        "A": {
            "base": {str(k): float(v) for k, v in
                     _BASE["A_base_met"]["years"].items()},
            "F2": {str(k): float(v) for k, v in
                   _BASE["A_F2_met"]["years"].items()},
        },
        "B": {
            "base": {str(k): float(v) for k, v in
                     _BASE["B_base_met"]["years"].items()},
            "F2": {str(k): float(v) for k, v in
                   _BASE["B_F2_met"]["years"].items()},
        },
    }
    # Group contributions per period (V7 attr.py style, F2 own group).
    y72 = _Y[72]
    dom_cols = list(_DOM_COLS)
    attr_base = r7.attr_group_contributions(
        _FEATURES[_BASE_COLS + _DOM_COLS], _T, y72, _A_ORIG, dom_cols)
    attr_cand = r7.attr_group_contributions(
        _FEATURES[_BASE_COLS + _DOM_COLS + list(ic.F2_COLUMNS)],
        _T, y72, _A_ORIG, dom_cols)
    corr = {
        "B": p_corr(_BASE["B_F2_res"]["pnl"], _BASE["B_base_res"]["pnl"]),
        "A": p_corr(_BASE["A_F2_res"]["pnl"], _BASE["A_base_res"]["pnl"]),
    }
    return {
        "double_cost": dc_obj,
        "year_table_annual_pct": year_table,
        "group_contributions": {
            "base_dom": attr_base,
            "base_dom_F2": attr_cand,
            "F2_group_name": "F2 flujo",
        },
        "profit_correlation_with_v1": corr,
    }


# ---------------------------------------------------------------------- main
def main_flow():
    global _TRACKER_PLAN_SHIFTS
    priority_info = set_priority()
    proto_hash = check_protocol()
    shutil.copyfile(HERE / "DECISIONS.md", OUT / "DECISIONS.md")
    log("DECISIONS copied to output:", OUT / "DECISIONS.md")
    log("artifacts:", json.dumps(artifact_magic()))
    load_all_data()
    plan = build_or_load_plan()
    _TRACKER_PLAN_SHIFTS = list(plan["r1"]["shifts_days"])
    if len(_TRACKER_PLAN_SHIFTS) != rc.R1_N_SHIFTS:
        raise RuntimeError("plan shift count mismatch")

    t_start_all = time.time()
    reproduction = reproduction_stage()

    # ---- R1 real one-seed model (unshifted frozen F2) ----
    t0 = time.time()
    QA_real = load_or_fit_run("R1_real_A", feature_frame_A(_F2_SAVED),
                              "R1realA", A_MS, 1, _Y)
    _, realA = r7.eval_run(QA_real, "R1realA", _Z, _T, _IDX_A, _I1_A,
                           _AV, seeds=1, years=(2021, 2022, 2023))
    QB_real = load_or_fit_run("R1_real_B", feature_frame_B(_F2_SAVED),
                              "R1realB", B_MS, 1, _Y)
    _, realB = r7.eval_run(QB_real, "R1realB", _Z, _T, _IDX_B, _I1_B,
                           _AV, seeds=1, years=(2024, 2025, 2026))
    real_gainA = float(realA["sharpe"] - _BASE["A_base_met"]["sharpe"])
    real_gainB = float(realB["sharpe"] - _BASE["B_base_met"]["sharpe"])
    real_stat = 0.5 * (real_gainA + real_gainB)
    log(f"R1 real one-seed completed elapsed={time.time()-t0:.1f}s "
        f"A_sharpe={realA['sharpe']:.4f} B_sharpe={realB['sharpe']:.4f} "
        f"mean_gain={real_stat:.4f}")

    store = rc.ShiftStore(SHIFTS_DIR)
    log(f"shift schedule: 100 paired shifts, seed={rc.R1_SEED}, "
        f"min_days={rc.R1_MIN_DAYS}")

    def do_shift(index):
        cached, payload = rc.run_with_resume(store, index, run_shift_job)
        _TRACKER.add(index, payload)
        el = float(payload.get("elapsed_seconds", 0.0))
        log(f"shift {index:03d} {'cached' if cached else 'completed'} "
            f"days={int(payload['shift_days'])} "
            f"A_sharpe={float(payload['A']['sharpe']):.5f} "
            f"B_sharpe={float(payload['B']['sharpe']):.5f} "
            f"mean_gain={float(payload['mean_sharpe_gain']):.5f} "
            f"elapsed={el if not cached else 0.0:.1f}s")
        return payload

    # ---- schedule: shift 0, variant 0, then remaining shifts/variants ----
    do_shift(0)
    variants_specs = rc.r2_variants()
    if len(variants_specs) != rc.R2_N_VARIANTS:
        raise RuntimeError("expected 8 R2 variants")
    variant_results = []
    variant_results.append(run_variant_job(0, variants_specs[0]))
    for j in range(1, rc.R1_N_SHIFTS):
        do_shift(j)
    for i in range(1, len(variants_specs)):
        variant_results.append(run_variant_job(i, variants_specs[i]))
    delay_results = {}
    for h in (1, 24):
        delay_results[h] = run_delay_job(h)

    # ---- R1 p-value only after all 100 shifts complete ----
    if not _TRACKER.complete:
        raise rc.IncompleteShiftsError("not all 100 shift results complete")
    p_r1 = _TRACKER.r1_p_value(real_stat)
    fakes = [store.load(j) for j in range(rc.R1_N_SHIFTS)]
    if any(f is None for f in fakes):
        raise RuntimeError("missing shift result file")
    fake_gainA = [float(f["A"]["gain"]) for f in fakes]
    fake_gainB = [float(f["B"]["gain"]) for f in fakes]
    fake_ddA = [float(f["A"]["drawdown"]) for f in fakes]
    fake_ddB = [float(f["B"]["drawdown"]) for f in fakes]
    p_A = rc.empirical_p(real_gainA, fake_gainA)
    p_B = rc.empirical_p(real_gainB, fake_gainB)
    p_dd_A = p_lower_is_better(realA["drawdown"], fake_ddA)
    p_dd_B = p_lower_is_better(realB["drawdown"], fake_ddB)
    gate_r1 = rc.gate_r1(p_r1)
    safe_log_event({
        "event": "R1_complete_after_100_shifts",
        "n_shifts": rc.R1_N_SHIFTS,
        "real_stat": real_stat,
        "p_value": p_r1,
        "threshold": rc.R1_P_THRESHOLD,
        "pass": bool(gate_r1),
        "descriptive": {"p_A": p_A, "p_B": p_B,
                        "p_dd_A": p_dd_A, "p_dd_B": p_dd_B},
    })

    # ---- gates R2..R5 ----
    n_pos = sum(1 for v in variant_results if v["positive_mean_sharpe_gain"])
    n_ll = sum(1 for v in variant_results if v["loses_less_than_base"])
    gate_r2 = rc.gate_r2_counts(n_pos, n_ll)

    candA_after = rc.annual_after_best_episodes(
        _BASE["A_F2_res"]["pnl"], _BASE["A_F2_res"]["position"], 5)
    baseA_after = rc.annual_after_best_episodes(
        _BASE["A_base_res"]["pnl"], _BASE["A_base_res"]["position"], 5)
    candB_after = rc.annual_after_best_episodes(
        _BASE["B_F2_res"]["pnl"], _BASE["B_F2_res"]["position"], 5)
    baseB_after = rc.annual_after_best_episodes(
        _BASE["B_base_res"]["pnl"], _BASE["B_base_res"]["position"], 5)
    gate_r3 = rc.gate_r3(candA_after, baseA_after,
                         candB_after, baseB_after)

    delay1_mean = delay_results[1]["mean_sharpe_gain"]
    gate_r4 = rc.gate_r4(delay1_mean)

    dd_A_c = float(_BASE["A_F2_met"]["drawdown"])
    dd_A_b = float(_BASE["A_base_met"]["drawdown"])
    dd_B_c = float(_BASE["B_F2_met"]["drawdown"])
    dd_B_b = float(_BASE["B_base_met"]["drawdown"])
    eq_A_c, eq_A_b = rc.equal_vol_drawdowns(
        _BASE["A_F2_res"]["pnl"], _BASE["A_base_res"]["pnl"])
    eq_B_c, eq_B_b = rc.equal_vol_drawdowns(
        _BASE["B_F2_res"]["pnl"], _BASE["B_base_res"]["pnl"])
    gate_r5 = rc.gate_r5(dd_A_c, dd_A_b, dd_B_c, dd_B_b,
                         eq_A_c, eq_A_b, eq_B_c, eq_B_b)

    gates = {
        "R1": bool(gate_r1), "R2": bool(gate_r2), "R3": bool(gate_r3),
        "R4": bool(gate_r4), "R5": bool(gate_r5),
    }
    verdict = rc.verdict_v8(gates)
    log("gates:", json.dumps(gates), "verdict:", verdict)

    pred_Abase = pd.read_parquet(V7 / "pred_A_base.parquet")
    pred_AF2 = pd.read_parquet(V7 / "pred_A_F2.parquet")
    pred_BF2 = pd.read_parquet(V7 / "pred_B_F2.parquet")
    Q_v3 = pd.read_parquet(RESEARCH / "pred_v3.parquet")
    desc = descriptives_stage(pred_Abase, pred_AF2, pred_BF2, Q_v3)

    results = {
        "protocol": {
            "source": str(REF_PROTO),
            "sha256": proto_hash,
            "sealed_sha256_file": str(SEALED_SHA),
            "copy_identical_to_research_protocol": True,
        },
        "decisions_file": str(HERE / "DECISIONS.md"),
        "decisions_output_copy": str(OUT / "DECISIONS.md"),
        "machine": {"priority": priority_info, **artifact_magic()},
        "plan": {"path": str(PLAN_PATH), "shifts_days": _TRACKER_PLAN_SHIFTS,
                 "shift_seed": rc.R1_SEED, "min_days": rc.R1_MIN_DAYS,
                 "n_shifts": rc.R1_N_SHIFTS, "tree_seed": 1},
        "reproduction": reproduction,
        "base_metrics": {
            "A_base": _BASE["A_base_met"], "A_F2": _BASE["A_F2_met"],
            "B_base": _BASE["B_base_met"], "B_F2": _BASE["B_F2_met"],
        },
        "R1": {
            "definition": ("100 paired circular shifts (>=30 days either way) "
                           "of all 12 F2 columns together, same shift on A and "
                           "B, one tree seed; statistic = mean of Sharpe gain "
                           "over frozen 5-seed base on A and B; one-sided "
                           "p <= 0.033"),
            "real_one_seed": {
                "A": realA, "B": realB,
                "gain_A": real_gainA, "gain_B": real_gainB,
                "statistic": real_stat,
            },
            "fakes": fakes,
            "p_value": float(p_r1),
            "threshold": rc.R1_P_THRESHOLD,
            "pass": bool(gate_r1),
            "descriptive": {
                "p_A": float(p_A), "p_B": float(p_B),
                "p_dd_A": float(p_dd_A), "p_dd_B": float(p_dd_B),
                "p_dd_definition": ("one-sided drawdown improvement p = "
                                    "(1 + #{fake_dd <= real_dd}) / 101"),
            },
        },
        "R2": {
            "variants": variant_results,
            "n_positive_mean_sharpe_gain": int(n_pos),
            "n_loses_less_than_base": int(n_ll),
            "threshold_each": rc.R2_MIN_COUNT,
            "pass": bool(gate_r2),
        },
        "R3": {
            "A": {"candidate_annual_after_5_best": candA_after,
                  "base_annual_after_5_best": baseA_after},
            "B": {"candidate_annual_after_5_best": candB_after,
                  "base_annual_after_5_best": baseB_after},
            "pass": bool(gate_r3),
        },
        "R4": {
            "delay_1h": {**delay_results[1], "pass": bool(gate_r4)},
            "delay_24h": {**delay_results[24], "descriptive_only": True},
            "pass": bool(gate_r4),
        },
        "R5": {
            "A": {"candidate_drawdown": dd_A_c, "base_drawdown": dd_A_b,
                  "candidate_drawdown_at_base_vol": float(eq_A_c),
                  "base_drawdown_at_base_vol": float(eq_A_b)},
            "B": {"candidate_drawdown": dd_B_c, "base_drawdown": dd_B_b,
                  "candidate_drawdown_at_base_vol": float(eq_B_c),
                  "base_drawdown_at_base_vol": float(eq_B_b)},
            "pass": bool(gate_r5),
        },
        "gates": gates,
        "verdict": verdict,
        "descriptives": desc,
        "elapsed_seconds": float(time.time() - t_start_all),
    }
    rc.atomic_write_json(RESULTS_PATH, results)
    log("wrote results.json:", RESULTS_PATH,
        "elapsed", round(results["elapsed_seconds"], 1), "s")
    log("VERDICT", verdict)
    return results


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    PRED_DIR.mkdir(parents=True, exist_ok=True)
    SHIFTS_DIR.mkdir(parents=True, exist_ok=True)
    _LOG_FH = open(LOG_PATH, "a", encoding="utf-8")
    try:
        log("arv V8 flow-response post-hoc study; output", OUT)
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
