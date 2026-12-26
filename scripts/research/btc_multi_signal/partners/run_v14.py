"""V14 sealed study runner: partner strategies for btc_multi_signal.

Order enforced in code:
  1. protocol sha256 / byte-identical copy check, BELOW_NORMAL priority verified,
     DECISIONS copy, plan (fixed seeds/shifts) saved BEFORE first fit;
  2. reproduction of the three frozen windows + one retrained month (tol 0.02);
  3. features and causality proofs for every partner;
  4. Step 1: six partners alone on 2021-2023 and 2018-2019, eligibility;
  5. atomic timestamped selection.json (written BEFORE any 2024-2026 number);
  6. Step 2 (only via run_after_selection): partner 2024-2026 table, portfolio vs
     v1, gates G1-G7 (G5 2,000 shifts, p only after all complete), descriptives;
  7. results / tables / DONE.

Reuses unmodified scripts/research/btc_multi_signal/{stress,improve,response,
unseen,final}.  LightGBM n_jobs=4, one fit at a time; Ridge fits in a child
process with timeout/retry; all outputs resumable and atomic.
"""

from __future__ import annotations

import ctypes
import gc
import hashlib
import json
import os
import pickle
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
PARTNERS = HERE
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
for _p in ("stress", "drought", "improve", "response", "unseen", "final",
           "management"):
    _q = str(HERE.parent / _p)
    if _q not in sys.path:
        sys.path.insert(0, _q)

import partners_core as pc  # noqa: E402
import evaluate as ev  # noqa: E402
import pipeline as pl  # noqa: E402
import features as ft  # noqa: E402
import train as trmod  # noqa: E402
import improve_core as ic  # noqa: E402
import unseen_core as uc  # noqa: E402
import final_core as fc  # noqa: E402
import mgmt_core as mc  # noqa: E402

RESEARCH = Path("D:/RTB-Flow/results/multi_signal")
DATA_DIR = Path("D:/RTB-Flow/results/research_data/btcusdt")
V7 = RESEARCH / "improve" / "v7"
V9 = RESEARCH / "unseen" / "v9"
OUT = RESEARCH / "partners" / "v14"
PRED_DIR = OUT / "pred"
CACHE_DIR = PRED_DIR / "cache"
FAKE_DIR = OUT / "fakes"
LOG_PATH = OUT / "run.log"
PLAN_PATH = OUT / "plan.json"
REPRO_PATH = OUT / "reproduction.json"
PROOF_PATH = OUT / "data_proofs.json"
CAUSAL_MODELS_PATH = OUT / "causality_models.json"
STEP1_PATH = OUT / "step1.json"
SELECTION_PATH = OUT / "selection.json"
STEP2_PATH = OUT / "step2.json"
DESCRIPTIVE_PATH = OUT / "descriptive.json"
RESULTS_PATH = OUT / "results.json"
TABLES_PATH = OUT / "tables.md"
DECISIONS_SRC = HERE / "DECISIONS.md"
REF_PROTO = HERE.parent / "reference" / "PROTOCOL_V14_PARTNERS.md"
SRC_PROTO = RESEARCH / "PROTOCOL_V14_PARTNERS.md"
SEALED_SHA = RESEARCH / "PROTOCOL_V14_PARTNERS.sha256"
EXPECTED_HASH = "20a25a3760f2b95fe181200bf54a35c02e399578d8a9e1747120845fe602dc23"
DOM_PATH = RESEARCH / "dom_hourly.parquet"
RIDGE_WORKER = HERE / "ridge_worker.py"
STRESS_DIR = HERE.parent / "stress"

COST = pc.COST_BPS
N_JOBS = 4
SEEDS = 5
LOG_FH = None
MEM = {}


# --------------------------------------------------------------------- logging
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


def clean(obj):
    if isinstance(obj, dict):
        return {str(k): clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    if isinstance(obj, (np.bool_, bool)):
        return bool(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        v = float(obj)
        return v if np.isfinite(v) else None
    if isinstance(obj, (pd.Timestamp,)):
        return str(obj)
    if isinstance(obj, pd.DatetimeIndex):
        return [str(x) for x in obj]
    if isinstance(obj, np.ndarray):
        return clean(obj.tolist())
    return obj


def atomic_write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp",
                               dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(clean(obj), fh, indent=2, allow_nan=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def atomic_write_parquet(df, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        df.to_parquet(tmp)
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def atomic_write_npz(path, **arrays):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as fh:
            np.savez(fh, **arrays)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def load_json_complete(path, required=()):
    path = Path(path)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    for k in required:
        if k not in payload:
            return None
    return payload


# --------------------------------------------------------------------- setup
def set_low_priority():
    info = {"platform": sys.platform, "api": "none", "set": False,
            "class_hex": None, "below_normal_verified": False}
    if sys.platform == "win32":
        try:
            from ctypes import wintypes
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            k32.SetPriorityClass.restype = wintypes.BOOL
            k32.GetPriorityClass.argtypes = [wintypes.HANDLE]
            k32.GetPriorityClass.restype = wintypes.DWORD
            proc = k32.GetCurrentProcess()
            info["set"] = bool(k32.SetPriorityClass(proc, 0x00004000))
            cls = int(k32.GetPriorityClass(proc))
            info["api"] = "windows"
            info["class_hex"] = hex(cls)
            info["below_normal_verified"] = bool(cls == 0x00004000)
        except Exception as exc:  # pragma: no cover
            info["error"] = str(exc)
    return info


def check_protocol_and_write_decisions():
    OUT.mkdir(parents=True, exist_ok=True)
    PRED_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    FAKE_DIR.mkdir(parents=True, exist_ok=True)
    lines = SEALED_SHA.read_text(encoding="utf-8").splitlines()
    sealed_hash = lines[1].split()[0].strip()
    src_hash = hashlib.sha256(SRC_PROTO.read_bytes()).hexdigest()
    copy_identical = False
    if REF_PROTO.exists():
        copy_identical = (REF_PROTO.read_bytes() == SRC_PROTO.read_bytes())
    ok = bool(src_hash == sealed_hash == EXPECTED_HASH and copy_identical)
    log(f"protocol sha256 {src_hash}; sealed {sealed_hash}; "
        f"expected {EXPECTED_HASH}; copy_identical={copy_identical}; match={ok}")
    if not ok:
        raise RuntimeError("protocol hash/copy check failed: STOP")
    if DECISIONS_SRC.exists():
        atomic_bytes = DECISIONS_SRC.read_bytes()
        tmp = OUT / f".DECISIONS.md.{os.getpid()}.tmp"
        tmp.write_bytes(atomic_bytes)
        os.replace(tmp, OUT / "DECISIONS.md")
    return {"protocol_sha256": src_hash, "copy_identical": bool(copy_identical),
            "match": ok, "sealed_first_line": lines[0].strip()}


def load_plan():
    cached = load_json_complete(PLAN_PATH, ("protocol_sha256", "g5_shifts",
                                            "g5_seed"))
    if (cached is not None and cached.get("protocol_sha256") == EXPECTED_HASH
            and len(cached.get("g5_shifts", [])) == pc.G5_DRAWS):
        log("plan loaded", PLAN_PATH)
        return cached
    start = pd.Timestamp(pc.WINDOW_2024[0])
    stop = pd.Timestamp(pc.WINDOW_2024[1])
    n_days = int((stop - start).days)
    rng = np.random.default_rng(pc.G5_SEED)
    shifts = rng.integers(pc.G5_MIN_SHIFT_DAYS,
                          n_days - pc.G5_MIN_SHIFT_DAYS + 1,
                          size=pc.G5_DRAWS).astype(int)
    plan = {
        "protocol_sha256": EXPECTED_HASH,
        "generated_utc": utc(),
        "g5_seed": pc.G5_SEED,
        "g5_draws": pc.G5_DRAWS,
        "g5_min_shift_days": pc.G5_MIN_SHIFT_DAYS,
        "g5_n_days": n_days,
        "g5_shift_min": int(shifts.min()),
        "g5_shift_max": int(shifts.max()),
        "g5_shifts": shifts.tolist(),
        "cost_bps": COST,
        "p1_lookbacks": list(pc.LOOKBACKS),
        "p2_horizons": list(pc.P2_HORIZONS),
        "p2_purge": pc.P2_PURGE,
        "p5_horizon": pc.P5_HORIZON,
        "p5_purge": pc.P5_PURGE,
        "percentile_window_hours": pc.PERCENTILE_WINDOW_HOURS,
        "forced_exit_hours": pc.FORCED_EXIT_HOURS,
        "p3": {"window_hours": pc.P3_WINDOW_HOURS,
               "threshold": pc.P3_THRESHOLD, "hold_hours": pc.P3_HOLD_HOURS},
        "p4_hours": list(pc.P4_HOURS),
        "p6": {"size": pc.P6_SIZE, "entry_bps": pc.P6_ENTRY_BPS,
               "exit_bps": pc.P6_EXIT_BPS},
        "scale": {"window_days": pc.SCALE_WINDOW_DAYS,
                  "ratio": pc.SCALE_RATIO, "cap": pc.SCALE_CAP},
        "windows": {"2018": list(pc.WINDOW_2018),
                    "2021": list(pc.WINDOW_2021),
                    "2024": list(pc.WINDOW_2024)},
        "seeds": "ridge alpha=5000; lgbm random_state 1..5; n_jobs=4",
    }
    atomic_write_json(PLAN_PATH, plan)
    log("plan saved BEFORE first fit", PLAN_PATH,
        "shifts_hash=", hashlib.sha256(
            json.dumps(plan["g5_shifts"]).encode()).hexdigest()[:16])
    return plan


# ---------------------------------------------------------------- data loading
def load_npz(path):
    f = np.load(path)
    return {k: f[k] for k in f.files}


def load_data():
    t0 = time.time()
    z_p = load_npz(RESEARCH / "hourly.npz")
    z_s = load_npz(V9 / "hourly_spot.npz")
    Qa = pd.read_parquet(RESEARCH / "pred_real.parquet")
    Qv3 = pd.read_parquet(RESEARCH / "pred_v3.parquet")
    Qs = pd.read_parquet(V9 / "pred" / "pred_back_base.parquet")
    t_p = Qv3.index
    t_s = Qs.index
    assert len(t_p) == len(z_p["pc"]) == len(Qa)
    assert len(t_s) == len(z_s["pc"])
    assert (Qa.index == t_p).all()
    assert t_p[0] == pd.Timestamp("2020-01-01 01:00")
    assert t_s[0] == pd.Timestamp("2017-08-17 01:00")
    MEM.update(dict(z_p=z_p, z_s=z_s, Qa=Qa, Qv3=Qv3, Qs=Qs,
                    t_p=t_p, t_s=t_s, n_p=len(t_p), n_s=len(t_s),
                    idx_h_B=None))
    # spot 1h closes aligned to perp decision timestamps t_p (same timestamp)
    spot = pd.read_parquet(DATA_DIR / "spot_klines_1h.parquet")
    spot_aligned = ic.align_klines_to_decision(t_p, spot)
    assert len(spot_aligned) == len(t_p)
    sc = spot_aligned["close"].astype(float)
    missing = np.flatnonzero(~np.isfinite(sc.to_numpy(dtype=float)))
    MEM["spot_missing_hours"] = {
        "count": int(len(missing)),
        "years": pd.Series(t_p[missing]).dt.year.value_counts().to_dict()
        if len(missing) else {},
        "last": str(t_p[missing[-1]]) if len(missing) else None,
    }
    sc = sc.ffill()
    assert np.isfinite(sc.to_numpy(dtype=float)).all()
    MEM["spot_close_p"] = sc.to_numpy(dtype=float)
    log("spot 1h missing hours (forward-filled, past-only):",
        MEM["spot_missing_hours"])
    MEM["funding"] = json.loads(
        (DATA_DIR / "funding_rates_2020_2026.json").read_text(encoding="utf-8"))
    log(f"data loaded: perp n={len(t_p)} spot n={len(t_s)} "
        f"t_p {t_p[0]}..{t_p[-1]} spot_1h aligned "
        f"in {time.time() - t0:.1f}s")


# ------------------------------------------------------------------- features
def build_or_load_features():
    feat_p = OUT / "features_perp.npz"
    if feat_p.exists():
        try:
            with np.load(feat_p, allow_pickle=False) as fh:
                vol_p = np.array(fh["vol_p"], copy=True)
                vol_s = np.array(fh["vol_s"], copy=True) if "vol_s" in fh.files else None
            A = pd.read_parquet(OUT / "features_A.parquet")
            Bp = pd.read_parquet(OUT / "features_Bp.parquet")
            Dm = pd.read_parquet(OUT / "features_Dm.parquet")
            Az = pd.read_parquet(OUT / "features_Az.parquet")
            if (len(A) == MEM["n_p"] and len(Az) == MEM["n_s"]
                    and A.shape[1] == 88 and Bp.shape[1] == 101
                    and Dm.shape[1] == 31 and len(vol_p) == MEM["n_p"]):
                if vol_s is not None:
                    MEM["vol_s"] = vol_s
                MEM.update(dict(A=A, Bp=Bp, Dm=Dm, Az=Az, vol_p=vol_p,
                                X101=Bp, X132=pd.concat([Bp, Dm], axis=1)))
                log("features loaded from cache",
                    f"A={A.shape} Bp={Bp.shape} Dm={Dm.shape} Az={Az.shape}")
                return
        except Exception as exc:
            log("feature cache invalid, rebuilding:", exc)
    t0 = time.time()
    A, Bp, Dm, t_feat, vol_p, tb, ts = ft.build_features(
        MEM["z_p"], DOM_PATH, W=1440)
    assert (t_feat == MEM["t_p"]).all()
    assert A.shape[1] == 88 and Bp.shape[1] == 101 and Dm.shape[1] == 31
    z_s = MEM["z_s"]
    Az = uc.build_flow_features(MEM["t_s"], z_s["pc"], z_s["hi"], z_s["lo"],
                                z_s["T"], z_s["ext"], z_s["lev"], z_s["wk"])
    assert set(Az.columns) == set(A.columns), "spot flow column set mismatch"
    Az = Az[list(A.columns)]
    vol_s = (pd.Series(np.log(np.asarray(z_s["pc"], dtype=float)))
             .diff().rolling(720, min_periods=600).std().to_numpy(dtype=float))
    atomic_write_parquet(A, OUT / "features_A.parquet")
    atomic_write_parquet(Bp, OUT / "features_Bp.parquet")
    atomic_write_parquet(Dm, OUT / "features_Dm.parquet")
    atomic_write_parquet(Az, OUT / "features_Az.parquet")
    atomic_write_npz(feat_p, vol_p=vol_p, vol_s=vol_s)
    MEM.update(dict(A=A, Bp=Bp, Dm=Dm, Az=Az, vol_p=vol_p, vol_s=vol_s,
                    X101=Bp, X132=pd.concat([Bp, Dm], axis=1)))
    log(f"features built in {time.time() - t0:.1f}s: "
        f"A={A.shape} Bp={Bp.shape} Dm={Dm.shape} Az={Az.shape}")


# ------------------------------------------------------------ ridge/gbm fitting
def ridge_worker_call(mode, payload, timeout=300, retries=12):
    with tempfile.TemporaryDirectory(prefix="v14ridge_") as td:
        td = Path(td)
        inp = td / "in.npz"
        outp = td / "out.npz"
        np.savez(inp, mode=mode, **payload)
        last_err = None
        for attempt in range(1, int(retries) + 1):
            t0 = time.time()
            if outp.exists():
                outp.unlink()
            try:
                res = subprocess.run(
                    [sys.executable, "-X", "utf8", "-B", str(RIDGE_WORKER),
                     str(inp), str(outp), str(STRESS_DIR)],
                    timeout=timeout, stdin=subprocess.DEVNULL,
                    capture_output=True, text=True)
            except subprocess.TimeoutExpired:
                last_err = "timeout"
                log(f"  ridge attempt {attempt} TIMEOUT (livelock); retrying")
                continue
            if res.returncode == 0 and outp.exists():
                with np.load(outp, allow_pickle=False) as z:
                    arr = np.array(z["r"], copy=True)
                log(f"  ridge ok attempt {attempt} in {time.time() - t0:.1f}s")
                return arr
            last_err = (res.stderr or res.stdout or "")[-400:]
            log(f"  ridge attempt {attempt} failed rc={res.returncode}: "
                f"{last_err}")
        raise RuntimeError(f"ridge retries exhausted ({mode}): {last_err}")


def _cache_matches(path, fingerprint, n):
    path = Path(path)
    if not path.exists():
        return None
    try:
        with np.load(path, allow_pickle=False) as z:
            fp = str(z["fingerprint"])
            if fp != fingerprint:
                return None
            ridge = np.array(z["ridge"], copy=True)
            gbms = [np.array(z[f"g{s}"], copy=True) for s in range(SEEDS)]
        if len(ridge) != n or any(len(g) != n for g in gbms):
            return None
        return ridge, gbms
    except Exception:
        return None


def fit_or_load_target_walk(name, h, X_df, y_series, ok, t, months, purge):
    fingerprint = (f"walk|{name}|h{h}|shape{X_df.shape}|purge{purge}|"
                   f"months{len(months)}|first{months[0]}|last{months[-1]}|"
                   f"alpha5000|seeds{SEEDS}")
    cache = CACHE_DIR / f"{name}__h{h}.npz"
    hit = _cache_matches(cache, fingerprint, len(t))
    if hit is not None:
        log(f"  {name} h={h} cached")
        return hit
    t0 = time.time()
    M = X_df.to_numpy()
    M0 = np.nan_to_num(M)
    yv = y_series.to_numpy(dtype=float)
    ok_arr = np.asarray(ok, dtype=bool)
    t_ns = pd.DatetimeIndex(t).as_unit("ns").asi8.astype(np.int64)
    m_ns = pd.DatetimeIndex(months).as_unit("ns").asi8.astype(np.int64)
    ridge = ridge_worker_call("walk", {
        "M0": M0, "y": yv, "t_ns": t_ns, "ok": ok_arr.astype(np.uint8),
        "months_ns": m_ns, "purge": int(purge), "alpha": 5000.0})
    gbms = trmod.fit_gbm(M, yv, t, ok_arr, purge_hours=int(purge),
                         month_starts=months, seeds=SEEDS, n_jobs=N_JOBS)
    arrays = dict(fingerprint=np.array(fingerprint), ridge=ridge)
    for s in range(SEEDS):
        arrays[f"g{s}"] = gbms[s]
    atomic_write_npz(cache, **arrays)
    log(f"  {name} h={h} ridge+{SEEDS}gbm in {time.time() - t0:.1f}s")
    return ridge, gbms


def fit_or_load_target_once(name, h, X_train_df, y_train, train_mask,
                            X_pred_df):
    tr = np.asarray(train_mask, dtype=bool)
    fingerprint = (f"once|{name}|h{h}|xtr{X_train_df.shape}|nprev"
                   f"{int(tr.sum())}|xpred{X_pred_df.shape}|alpha5000|"
                   f"seeds{SEEDS}")
    cache = CACHE_DIR / f"{name}__h{h}.npz"
    hit = _cache_matches(cache, fingerprint, len(X_pred_df))
    if hit is not None:
        log(f"  {name} h={h} cached (once)")
        return hit
    t0 = time.time()
    Xtr = X_train_df.to_numpy()
    M_train = Xtr[tr]
    M0_train = np.nan_to_num(M_train)
    yv = y_train.to_numpy(dtype=float)[tr]
    P0 = np.nan_to_num(X_pred_df.to_numpy())
    ridge = ridge_worker_call("once", {
        "M0_train": M0_train, "y_train": yv, "P0": P0, "alpha": 5000.0})
    import lightgbm as lgb
    params = dict(trmod.FROZEN_GBM)
    params["n_jobs"] = N_JOBS
    Xpred = X_pred_df.to_numpy()
    gbms = []
    for sd in range(SEEDS):
        model = lgb.LGBMRegressor(random_state=sd + 1, **params)
        model.fit(M_train, yv)
        gbms.append(model.predict(Xpred))
    arrays = dict(fingerprint=np.array(fingerprint), ridge=ridge)
    for s in range(SEEDS):
        arrays[f"g{s}"] = gbms[s]
    atomic_write_npz(cache, **arrays)
    log(f"  {name} h={h} once ridge+{SEEDS}gbm in {time.time() - t0:.1f}s")
    return ridge, gbms


def build_pred_frame(name, horizons, t_index, loader):
    cols = {}
    for h in horizons:
        ridge, gbms = loader(name, h)
        cols[f"ridge_{h}"] = ridge
        for s in range(SEEDS):
            cols[f"gbm{s}_{h}"] = gbms[s]
    return pd.DataFrame(cols, index=t_index)


def months_for_window(start, stop):
    return pd.date_range(pd.Timestamp(start), pd.Timestamp(stop),
                         freq="MS")


# ------------------------------------------------------------------ evaluation
def eval_v1(kind):
    if kind == "A":
        Q, z, t = MEM["Qa"], MEM["z_p"], MEM["t_p"]
        sig = pl.signal_real(Q, "all")
        start, stop = pc.WINDOW_2021
    elif kind == "S":
        Q, z, t = MEM["Qs"], MEM["z_s"], MEM["t_s"]
        sig = pl.signal_v3(Q, "back_base")
        start, stop = pc.WINDOW_2018
    elif kind == "B":
        Q, z, t = MEM["Qv3"], MEM["z_p"], MEM["t_p"]
        sig = pl.signal_v3(Q, "base_dom")
        start, stop = pc.WINDOW_2024
    else:
        raise ValueError(kind)
    idx, i1 = pl.decision_indices(t, start, stop)
    res = pl.evaluate_signal(sig, z, t, idx, i1, window=1080,
                             cost_bps=COST, offset=1)
    t_dec = t[res["idx"]]
    met = pc.metrics_on_grid(res["pnl"], t_dec, pc.AN_4H)
    met.update(pc.trade_metrics(res["position"], res["R"], res["fu"],
                                t_dec, cost_bps=COST))
    out = dict(res=res, t_dec=t_dec, metrics=met,
               daily=pc.daily_sums(res["pnl"], t_dec),
               window=(start, stop), kind=kind)
    return out


def daily_bars(z, t):
    t = pd.DatetimeIndex(t)
    mid = np.flatnonzero(t.hour.to_numpy() == 0)
    return mid, t[mid], np.asarray(z["pc"], dtype=float)[mid]


def p1_full(z, t):
    mid, t_mid, close = daily_bars(z, t)
    w = pc.p1_weights(close, lookbacks=pc.LOOKBACKS,
                      vol_window=pc.DAILY_VOL_WINDOW,
                      target_vol=pc.DAILY_TARGET_VOL,
                      threshold=pc.REBAL_THRESHOLD)
    return dict(mid=mid, t_mid=t_mid, close=close, weights=w)


def p1_window(z, t, start, stop, p1full):
    didx, nx, R, fu = pc.daily_grid_periods(z, t, start, stop)
    mid = p1full["mid"]
    j = np.searchsorted(mid, didx)
    if not np.array_equal(mid[j], didx):
        raise RuntimeError("daily decision mapping mismatch")
    w = p1full["weights"][j]
    x = ev.pnl_series(w, R, fu, cost_bps=COST)
    t_dec = pd.DatetimeIndex(t)[didx]
    met = pc.metrics_on_grid(x, t_dec, pc.AN_DAILY)
    met.update(pc.trade_metrics(w, R, fu, t_dec, cost_bps=COST))
    return dict(didx=didx, w=w, R=R, fu=fu, x=x, t_dec=t_dec,
                metrics=met, daily=pc.daily_sums(x, t_dec))


def p3_window(z, t, start, stop):
    idx, nx, R, fu = pc.hourly_grid_periods(z, t, start, stop)
    pos = pc.p3_position(z["pc"], idx)
    x = ev.pnl_series(pos, R, fu, cost_bps=COST)
    t_dec = pd.DatetimeIndex(t)[idx]
    met = pc.metrics_on_grid(x, t_dec, pc.AN_HOURLY)
    met.update(pc.trade_metrics(pos, R, fu, t_dec, cost_bps=COST))
    return dict(idx=idx, pos=pos, R=R, fu=fu, x=x, t_dec=t_dec,
                metrics=met, daily=pc.daily_sums(x, t_dec))


def p4_window(z, t, start, stop):
    idx, nx, R, fu = pc.hourly_grid_periods(z, t, start, stop)
    pos = pc.p4_position(pd.DatetimeIndex(t)[idx])
    x = ev.pnl_series(pos, R, fu, cost_bps=COST)
    t_dec = pd.DatetimeIndex(t)[idx]
    met = pc.metrics_on_grid(x, t_dec, pc.AN_HOURLY)
    met.update(pc.trade_metrics(pos, R, fu, t_dec, cost_bps=COST))
    return dict(idx=idx, pos=pos, R=R, fu=fu, x=x, t_dec=t_dec,
                metrics=met, daily=pc.daily_sums(x, t_dec))


def get_sideways(z, tag):
    key = f"sideways_{tag}"
    if key not in MEM:
        MEM[key] = pc.sideways_flag(z["pc"])
    return MEM[key]


def get_av(z, tag):
    key = f"av_{tag}"
    if key not in MEM:
        MEM[key] = pc.hourly_vol_scale(z["pc"])
    return MEM[key]


def get_percentile(signal, key):
    pkey = f"pct_{key}"
    if pkey not in MEM:
        MEM[pkey] = pc.percentile_hourly(np.asarray(signal, dtype=float))
    return MEM[pkey]


def p2_p5_window(z, t, start, stop, pred_df, horizons, key,
                 allowed_flag=None):
    idx, nx, R, fu = pc.hourly_grid_periods(z, t, start, stop)
    sig = pc.combine_hourly_predictions(pred_df, horizons, n_seeds=SEEDS)
    arr = sig.to_numpy(dtype=float)
    if key not in MEM.get("signals", {}):
        MEM.setdefault("signals", {})[key] = arr
    pct_full = get_percentile(arr, key)
    av_full = get_av(z, "spot" if t is MEM["t_s"] else "perp")
    allow = None
    if allowed_flag is not None:
        allow = allowed_flag[idx]
    pos = pc.hourly_twelve_rule_position(
        pct_full[idx], av_full[idx], forced_exit_hours=pc.FORCED_EXIT_HOURS,
        allowed_mask=allow)
    x = ev.pnl_series(pos, R, fu, cost_bps=COST)
    t_dec = pd.DatetimeIndex(t)[idx]
    met = pc.metrics_on_grid(x, t_dec, pc.AN_HOURLY)
    met.update(pc.trade_metrics(pos, R, fu, t_dec, cost_bps=COST))
    return dict(idx=idx, pos=pos, R=R, fu=fu, x=x, t_dec=t_dec,
                metrics=met, daily=pc.daily_sums(x, t_dec),
                signal=arr, pct=pct_full)


def p6_window(z, t, start, stop, spot_close, yearly=False):
    idx, nx, R, fu = pc.hourly_grid_periods(z, t, start, stop)
    unit = pc.p6_hourly_unit(spot_close, z["pc"], idx, nx, fu)
    x = pc.p6_net_from_unit(unit)
    t_dec = pd.DatetimeIndex(t)[idx]
    met = pc.metrics_on_grid(x, t_dec, pc.AN_HOURLY)
    met.update({"trades": 1, "win_rate": None, "profit_factor": None})
    out = dict(idx=idx, x=x, unit=unit, t_dec=t_dec, metrics=met,
               daily=pc.daily_sums(x, t_dec))
    if yearly:
        yrs = t_dec.year.to_numpy()
        out["year_annual"] = {
            int(y): float(pc.metrics_on_grid(x[yrs == y], t_dec[yrs == y],
                                             pc.AN_HOURLY)["annual"])
            for y in sorted(set(yrs.tolist()))}
    return out


# --------------------------------------------------------- causality proofs
def _perturb_z(z, cut_row, cut_day, np_days=None):
    z2 = {k: np.array(v, copy=True) for k, v in z.items()}
    z2["pc"][cut_row:] *= 1.37
    z2["o5"][cut_row:] *= 1.21
    z2["hi"][cut_row:] *= 1.41
    z2["lo"][cut_row:] *= 0.83
    z2["T"][cut_row:] *= 1.53
    z2["ext"][cut_row:] *= 1.47
    z2["F"][cut_row:] = z2["F"][cut_row:] + 10.0
    z2["M"][cut_row:] *= 1.31
    z2["lev"][cut_day:] *= 1.19
    z2["wk"][cut_day:] *= 1.17
    return z2


def _nan_equal(a, b):
    return bool(np.array_equal(np.isnan(a), np.isnan(b)))


def _max_abs_before(a, b, rows):
    av = a[:rows].to_numpy(dtype=float) if isinstance(a, pd.DataFrame) \
        else np.asarray(a, dtype=float)[:rows]
    bv = b[:rows].to_numpy(dtype=float) if isinstance(b, pd.DataFrame) \
        else np.asarray(b, dtype=float)[:rows]
    if not _nan_equal(av, bv):
        return None
    m = ~np.isnan(av)
    if not m.any():
        return 0.0
    return float(np.max(np.abs(av[m] - bv[m])))


def causality_stage():
    cached = load_json_complete(PROOF_PATH, ("protocol_sha256", "ok",
                                             "complete", "partners"))
    if (cached is not None and cached.get("protocol_sha256") == EXPECTED_HASH
            and cached.get("ok") is True):
        log("data proofs cached", PROOF_PATH)
        return cached
    t0 = time.time()
    z_p, z_s = MEM["z_p"], MEM["z_s"]
    t_p, t_s = MEM["t_p"], MEM["t_s"]
    # cutoffs
    cut_perp = pd.Timestamp("2024-06-01 00:00")
    cut_spot = pd.Timestamp("2019-03-01 00:00")
    cut_2021 = pd.Timestamp("2022-07-01 00:00")
    row_cut_p = int(np.argmax(t_p >= cut_perp))
    row_cut_s = int(np.argmax(t_s >= cut_spot))
    row_cut_2021 = int(np.argmax(t_p >= cut_2021))
    z_p2 = _perturb_z(z_p, row_cut_p, row_cut_p // 24)
    z_s2 = _perturb_z(z_s, row_cut_s, row_cut_s // 24)
    z_p21 = _perturb_z(z_p, row_cut_2021, row_cut_2021 // 24)
    p1_res = {}

    # ---- features causality (perp 132/101/88 and spot 88) + P5 flag
    A2, Bp2, Dm2, _, _, _, _ = ft.build_features(
        z_p2, DOM_PATH, W=1440)
    Az2 = uc.build_flow_features(t_s, z_s2["pc"], z_s2["hi"], z_s2["lo"],
                                 z_s2["T"], z_s2["ext"], z_s2["lev"],
                                 z_s2["wk"])[list(MEM["A"].columns)]
    feat_checks = {}
    for nm, a, b in (("A", MEM["A"], A2), ("Bp", MEM["Bp"], Bp2),
                     ("Dm", MEM["Dm"], Dm2)):
        md = _max_abs_before(a, b, row_cut_p)
        feat_checks[f"perp_{nm}"] = {
            "max_abs_diff": md, "nan_match": md is not None,
            "equal": md == 0.0,
            "changed_after": not np.array_equal(
                np.nan_to_num(a.iloc[row_cut_p:].to_numpy(dtype=float)),
                np.nan_to_num(b.iloc[row_cut_p:].to_numpy(dtype=float)))}
    md_s = _max_abs_before(MEM["Az"], Az2, row_cut_s)
    feat_checks["spot_A"] = {"max_abs_diff": md_s,
                             "nan_match": md_s is not None,
                             "equal": md_s == 0.0,
                             "changed_after": not np.array_equal(
                                 np.nan_to_num(MEM["Az"].iloc[row_cut_s:]
                                               .to_numpy(dtype=float)),
                                 np.nan_to_num(Az2.iloc[row_cut_s:]
                                               .to_numpy(dtype=float)))}
    log("causality features:", {k: (v["max_abs_diff"], v["equal"])
                                for k, v in feat_checks.items()})
    # P5 sideways flag before cutoff
    sw1 = get_sideways(z_p, "perp")
    sw2 = pc.sideways_flag(z_p2["pc"])
    sw_s1 = get_sideways(z_s, "spot")
    sw_s2 = pc.sideways_flag(z_s2["pc"])
    sw21 = pc.sideways_flag(z_p21["pc"])
    flag_checks = {
        "perp": bool(np.array_equal(sw1[:row_cut_p], sw2[:row_cut_p])
                     and np.array_equal(sw1[:row_cut_2021],
                                        sw21[:row_cut_2021])),
        "spot": bool(np.array_equal(sw_s1[:row_cut_s], sw_s2[:row_cut_s])),
    }
    log("causality sideways flags:", flag_checks)

    # ---- P2 / P5 model training-mask causality + small refit invariance
    month_test = pd.Timestamp("2024-01-01")
    te_rows = (MEM["t_p"] > month_test) & (
        MEM["t_p"] <= month_test + pd.offsets.MonthBegin(1))
    model_checks = {}
    X132 = MEM["X132"]
    for h, purge in ((pc.P2_HORIZONS[0], pc.P2_PURGE),
                     (pc.P5_HORIZON, pc.P5_PURGE)):
        y1 = ft.build_targets(z_p, t_p, MEM["vol_p"], (h,))[h]
        y2 = ft.build_targets(z_p2, t_p, MEM["vol_p"], (h,))[h]
        ok1 = ft.ok_mask_for(MEM["A"], y1)
        ok2 = ft.ok_mask_for(A2, y2)
        tr = pc.training_mask(ok1, t_p, month_test, purge)
        tr2 = pc.training_mask(ok2, t_p, month_test, purge)
        max_tr_t = t_p[tr].max()
        ytr_eq = _nan_equal(y1.to_numpy()[tr], y2.to_numpy()[tr]) and bool(
            np.array_equal(np.nan_to_num(y1.to_numpy()[tr]),
                           np.nan_to_num(y2.to_numpy()[tr])))
        # refit ridge + one gbm seed on unchanged training rows for month 2024-01
        M1 = X132.to_numpy()
        M1_2 = pd.concat([Bp2, Dm2], axis=1).to_numpy()
        yv1 = y1.to_numpy(dtype=float)
        yv2 = y2.to_numpy(dtype=float)
        t_ns = pd.DatetimeIndex(t_p).as_unit("ns").asi8.astype(np.int64)
        m_ns = pd.DatetimeIndex([month_test]).as_unit("ns").asi8.astype(
            np.int64)
        r1 = ridge_worker_call("walk", {
            "M0": np.nan_to_num(M1), "y": yv1, "t_ns": t_ns,
            "ok": ok1.astype(np.uint8), "months_ns": m_ns,
            "purge": int(purge), "alpha": 5000.0})
        r2 = ridge_worker_call("walk", {
            "M0": np.nan_to_num(M1_2), "y": yv2, "t_ns": t_ns,
            "ok": ok2.astype(np.uint8), "months_ns": m_ns,
            "purge": int(purge), "alpha": 5000.0})
        rd = float(np.nanmax(np.abs(r1[te_rows] - r2[te_rows])))
        import lightgbm as lgb
        params = dict(trmod.FROZEN_GBM)
        params["n_jobs"] = N_JOBS
        g1 = lgb.LGBMRegressor(random_state=1, **params).fit(
            M1[tr], yv1[tr]).predict(M1[te_rows])
        g2 = lgb.LGBMRegressor(random_state=1, **params).fit(
            M1_2[tr2], yv2[tr2]).predict(M1_2[te_rows])
        gd = float(np.nanmax(np.abs(g1 - g2)))
        model_checks[f"P2_P5_h{h}"] = {
            "test_month": "2024-01",
            "max_training_timestamp": str(max_tr_t),
            "cutoff": str(cut_perp),
            "training_before_cutoff": bool(max_tr_t < cut_perp),
            "training_mask_equal": bool(np.array_equal(tr, tr2)),
            "train_targets_equal": ytr_eq,
            "ridge_max_abs_diff": rd,
            "gbm_seed1_max_abs_diff": gd,
            "equal": bool(max_tr_t < cut_perp and np.array_equal(tr, tr2)
                          and ytr_eq and rd <= 1e-9 and gd <= 1e-9)}
    log("causality model refit:", {k: (v["equal"], v["ridge_max_abs_diff"],
                                       v["gbm_seed1_max_abs_diff"])
                                   for k, v in model_checks.items()})

    # ---- partner direct causality on real data
    partners_proof = {}
    # P1: perp (2022-07 cutoff) and spot (2019-03 cutoff)
    p1p = p1_full(z_p, t_p)
    p1p2 = p1_full(z_p21, t_p)
    m_before_21 = p1p["t_mid"] < cut_2021
    p1_perp_ok = bool(np.array_equal(p1p["weights"][m_before_21],
                                     p1p2["weights"][m_before_21]))
    p1s = p1_full(z_s, t_s)
    p1s2 = p1_full(z_s2, t_s)
    m_before_s = p1s["t_mid"] < cut_spot
    p1_spot_ok = bool(np.array_equal(p1s["weights"][m_before_s],
                                     p1s2["weights"][m_before_s]))
    partners_proof["P1"] = {"perp_equal_before_cutoff": p1_perp_ok,
                            "spot_equal_before_cutoff": p1_spot_ok,
                            "ok": bool(p1_perp_ok and p1_spot_ok)}
    MEM["p1_perp"] = p1p
    MEM["p1_spot"] = p1s
    # P3
    idx21, _, _, _ = pc.hourly_grid_periods(z_p, t_p, *pc.WINDOW_2021)
    pos3_a = pc.p3_position(z_p["pc"], idx21)
    pos3_b = pc.p3_position(z_p21["pc"], idx21)
    before21 = t_p[idx21] < cut_2021
    idx_s, _, _, _ = pc.hourly_grid_periods(z_s, t_s, *pc.WINDOW_2018)
    pos3s_a = pc.p3_position(z_s["pc"], idx_s)
    pos3s_b = pc.p3_position(z_s2["pc"], idx_s)
    before_s = t_s[idx_s] < cut_spot
    p3_ok = bool(np.array_equal(pos3_a[before21], pos3_b[before21])
                 and np.array_equal(pos3s_a[before_s], pos3s_b[before_s]))
    partners_proof["P3"] = {"perp_equal_before_cutoff": bool(
        np.array_equal(pos3_a[before21], pos3_b[before21])),
        "spot_equal_before_cutoff": bool(
            np.array_equal(pos3s_a[before_s], pos3s_b[before_s])),
        "ok": p3_ok}
    # P4 (time only)
    p4_a = pc.p4_position(t_p[idx21])
    p4_b = pc.p4_position(t_p[idx21])
    partners_proof["P4"] = {"depends_only_on_time": True,
                            "equal_before_cutoff": bool(
                                np.array_equal(p4_a[before21], p4_b[before21])),
                            "ok": True}
    # P5 flag
    partners_proof["P5"] = {"perp_flag_equal_before_cutoff": bool(
        np.array_equal(sw1[:row_cut_p], sw2[:row_cut_p])),
        "spot_flag_equal_before_cutoff": bool(
            np.array_equal(sw_s1[:row_cut_s], sw_s2[:row_cut_s])),
        "ok": bool(flag_checks["perp"] and flag_checks["spot"])}
    # P6: spot/perp closes + funding before cutoff (2022-07 on perp hourly grid)
    spot_cut = MEM["spot_close_p"].copy()
    spot_cut2 = spot_cut.copy()
    spot_cut2[row_cut_2021:] *= 1.29
    idx_p6, nx_p6, _, fu_p6 = pc.hourly_grid_periods(z_p, t_p,
                                                     *pc.WINDOW_2021)
    u1 = pc.p6_hourly_unit(spot_cut, z_p["pc"], idx_p6, nx_p6, fu_p6)
    u2 = pc.p6_hourly_unit(spot_cut2, z_p21["pc"], idx_p6, nx_p6, fu_p6)
    ok_rows = t_p[nx_p6] < cut_2021
    p6_ok = bool(np.array_equal(u1[ok_rows], u2[ok_rows]))
    partners_proof["P6"] = {"equal_before_cutoff": p6_ok, "ok": p6_ok}

    # P2/P5 feature + training proof (real score pipeline is proven in step 1
    # once actual predictions exist)
    partners_proof["P2"] = {"features_equal_before_cutoff": bool(
        feat_checks["perp_Bp"]["equal"] and feat_checks["perp_Dm"]["equal"]),
        "model_training_equal": bool(model_checks["P2_P5_h1"]["equal"]),
        "ok": bool(feat_checks["perp_Bp"]["equal"]
                   and feat_checks["perp_Dm"]["equal"]
                   and model_checks["P2_P5_h1"]["equal"])}
    partners_proof["P5"] = dict(partners_proof["P5"], model_training_equal=bool(
        model_checks[f"P2_P5_h{pc.P5_HORIZON}"]["equal"]))
    partners_proof["P5"]["ok"] = bool(
        partners_proof["P5"]["perp_flag_equal_before_cutoff"]
        and partners_proof["P5"]["spot_flag_equal_before_cutoff"]
        and partners_proof["P5"]["model_training_equal"])
    ok_all = bool(all(v["ok"] for v in partners_proof.values())
                  and all(v["equal"] for v in feat_checks.values())
                  and all(model_checks[k]["equal"] for k in model_checks))
    out = {
        "protocol_sha256": EXPECTED_HASH,
        "generated_utc": utc(),
        "cutoffs": {"perp": str(cut_perp), "spot": str(cut_spot),
                    "perp_2021": str(cut_2021)},
        "features": feat_checks,
        "model_training": model_checks,
        "sideways_flags": flag_checks,
        "partners": partners_proof,
        "note": ("P2/P5 real prediction score->position garbage-future check "
                 "runs in step 1 before any return metric and is saved to "
                 "causality_models.json"),
        "ok": ok_all,
        "complete": True,
        "elapsed_seconds": time.time() - t0,
    }
    atomic_write_json(PROOF_PATH, out)
    if not ok_all:
        raise RuntimeError("causality proofs failed: STOP")
    log("causality stage ok=", ok_all, f"elapsed={time.time() - t0:.1f}s")
    return out


def verify_score_pipeline_causality(checks):
    """P2/P5 real score->position garbage-future check (before returns)."""
    out = {}
    for name, c in checks.items():
        sig = np.asarray(c["signal"], dtype=float)
        idx = np.asarray(c["idx"], dtype=np.int64)
        cut = pd.Timestamp(c["cutoff"])
        t = c["t"]
        cut_row = int(np.argmax(t >= cut))
        sig2 = sig.copy()
        sig2[cut_row:] = np.where(np.isfinite(sig2[cut_row:]),
                                  -2.5 * sig2[cut_row:] + 3.0, 1.0)
        pct1 = c["pct"]
        pct2 = pc.percentile_hourly(sig2)
        av = c["av"]
        allow = c["allow"]
        pos1 = pc.hourly_twelve_rule_position(
            pct1[idx], av[idx], forced_exit_hours=pc.FORCED_EXIT_HOURS,
            allowed_mask=None if allow is None else allow[idx])
        pos2 = pc.hourly_twelve_rule_position(
            pct2[idx], av[idx], forced_exit_hours=pc.FORCED_EXIT_HOURS,
            allowed_mask=None if allow is None else allow[idx])
        before = t[idx] < cut
        ok = bool(np.array_equal(pos1[before], pos2[before])
                  and np.array_equal(pct1[:cut_row], pct2[:cut_row],
                                     equal_nan=True))
        out[name] = {"cutoff": str(cut), "n_before": int(before.sum()),
                     "positions_equal_before": bool(
                         np.array_equal(pos1[before], pos2[before])),
                     "percentile_equal_before": bool(
                         np.array_equal(pct1[:cut_row], pct2[:cut_row],
                                        equal_nan=True)),
                     "ok": ok}
    return out


# ----------------------------------------------------------------- reproduction
def reproduction_stage():
    cached = load_json_complete(REPRO_PATH, ("protocol_sha256", "ok",
                                             "complete", "A_2021_23",
                                             "S_2018_19", "v1_2024_26",
                                             "one_month_base_dom"))
    if (cached is not None and cached.get("protocol_sha256") == EXPECTED_HASH
            and cached.get("ok") is True):
        log("reproduction cached ok", REPRO_PATH)
        MEM["v1_A"] = eval_v1("A")
        MEM["v1_S"] = eval_v1("S")
        MEM["v1_B"] = eval_v1("B")
        return cached
    t0 = time.time()
    rep = {}
    v1_A = eval_v1("A")
    v1_S = eval_v1("S")
    v1_B = eval_v1("B")
    MEM["v1_A"], MEM["v1_S"], MEM["v1_B"] = v1_A, v1_S, v1_B
    for nm, obj, exp in (
        ("A_2021_23", v1_A, pc.EXPECTED_2021),
        ("S_2018_19", v1_S, pc.EXPECTED_2018),
        ("v1_2024_26", v1_B, pc.EXPECTED_2024),
    ):
        m = obj["metrics"]
        pc.check_reproduction(m, exp, tol=0.02,
                              expected_trades=exp["trades"])
        rep[nm] = {"observed": m, "expected": exp, "tolerance": 0.02,
                   "window": list(obj["window"]), "ok": True}
        log(f"reproduction {nm}:", {k: round(m[k], 6) for k in
                                    ("annual", "sharpe", "drawdown",
                                     "stagnation_days", "trades")})
    # one retrained month base_dom 2024-01 == pred_v3
    build_or_load_features()
    X132 = MEM["X132"]
    M = X132.to_numpy()
    M0 = np.nan_to_num(M)
    Y3 = ft.build_targets(MEM["z_p"], MEM["t_p"], MEM["vol_p"], (8, 24, 72))
    m_test = pd.Timestamp("2024-01-01")
    te_m = ((MEM["t_p"] > m_test)
            & (MEM["t_p"] <= m_test + pd.offsets.MonthBegin(1)))
    diffs = {}
    t_ns = pd.DatetimeIndex(MEM["t_p"]).as_unit("ns").asi8.astype(np.int64)
    m_ns = pd.DatetimeIndex([m_test]).as_unit("ns").asi8.astype(np.int64)
    for h in (8, 24, 72):
        y = Y3[h]
        yv = y.to_numpy(dtype=float)
        ok = ft.ok_mask_for(MEM["A"], y)
        pr = ridge_worker_call("walk", {
            "M0": M0, "y": yv, "t_ns": t_ns, "ok": ok.astype(np.uint8),
            "months_ns": m_ns, "purge": 73, "alpha": 5000.0})
        pg = trmod.fit_gbm(M, yv, MEM["t_p"], ok, purge_hours=73,
                           month_starts=[m_test], seeds=SEEDS, n_jobs=N_JOBS)
        diffs[f"base_dom|{h}|ridge"] = float(np.nanmax(np.abs(
            pr[te_m] - MEM["Qv3"].loc[te_m, f"base_dom|{h}|ridge"]
            .to_numpy())))
        for s in range(SEEDS):
            col = f"base_dom|{h}|gbm{s}"
            diffs[col] = float(np.nanmax(np.abs(
                pg[s][te_m] - MEM["Qv3"].loc[te_m, col].to_numpy())))
        log(f"  retrained month 2024-01 h={h} done")
    max_diff = max(diffs.values())
    ok_month = bool(np.isfinite(max_diff) and max_diff <= 1e-9
                    and all(np.isfinite(v) for v in diffs.values()))
    rep["one_month_base_dom"] = {
        "month": "2024-01", "max_abs_diff": float(max_diff),
        "tolerance": 1e-9, "per_column": diffs, "ok": ok_month}
    log("reproduction retrained month max_abs_diff=", max_diff,
        "ok=", ok_month)
    out = {"protocol_sha256": EXPECTED_HASH, "generated_utc": utc(),
           **rep, "ok": bool(ok_month), "complete": True,
           "elapsed_seconds": time.time() - t0}
    atomic_write_json(REPRO_PATH, out)
    if not out["ok"]:
        raise RuntimeError("reproduction failed: STOP")
    return out


# --------------------------------------------------------------------- Step 1
def _metrics_record(obj, corr=None, extra=None):
    rec = dict(obj["metrics"])
    rec["correlation_v1"] = None if corr is None else float(corr)
    if extra:
        rec.update(extra)
    return rec


def _align_daily(x, t_dec, target_dates):
    d, s = pc.daily_sums(x, t_dec)
    if len(d) == len(target_dates) and np.array_equal(d, target_dates):
        return s
    common, ia, ib = np.intersect1d(d, target_dates, return_indices=True)
    if len(common) != len(target_dates):
        raise RuntimeError(f"daily date mismatch: {len(common)} vs "
                           f"{len(target_dates)}")
    out = np.full(len(target_dates), np.nan, dtype=float)
    out[ib] = s[ia]
    return out


def step1_stage():
    # Recomputed from cached predictions on every launch so in-memory partner
    # objects/daily series needed by Step 2 descriptives are always populated.
    t0 = time.time()
    z_p, z_s, t_p, t_s = MEM["z_p"], MEM["z_s"], MEM["t_p"], MEM["t_s"]
    X101, X132 = MEM["X101"], MEM["X132"]
    Az, A = MEM["Az"], MEM["A"]
    v1_A, v1_S = MEM["v1_A"], MEM["v1_S"]
    dates_A = v1_A["daily"][0]
    dates_S = v1_S["daily"][0]
    c21, c18 = pc.WINDOW_2021, pc.WINDOW_2018
    partners = {}
    daily_store = {"2021": {}, "2018": {}}
    pos_store = {"2021": {}, "2018": {}}
    # ---------- predictions needed by Step 1 (before any return number)
    # P2/P5 2021-2023 walk-forward on 101 columns (no DOM)
    months21 = months_for_window(c21[0], c21[1])
    y_p2_21 = ft.build_targets(z_p, t_p, MEM["vol_p"], pc.P2_HORIZONS)
    ok_p2_21 = {h: ft.ok_mask_for(A, y_p2_21[h]) for h in pc.P2_HORIZONS}
    log("Step 1: P2 2021-2023 fits (101 cols, months 2021-01..2023-12)")
    QP2_21 = build_pred_frame("P2_2021", pc.P2_HORIZONS, t_p,
                              lambda nm, h: fit_or_load_target_walk(
                                  nm, h, X101, y_p2_21[h], ok_p2_21[h],
                                  t_p, months21, pc.P2_PURGE))
    y_p5_21 = ft.build_targets(z_p, t_p, MEM["vol_p"], (pc.P5_HORIZON,))[
        pc.P5_HORIZON]
    ok_p5_21 = ft.ok_mask_for(A, y_p5_21) & get_sideways(z_p, "perp")
    log("Step 1: P5 2021-2023 fits (101 cols, sideways rows, h=8)")
    QP5_21 = build_pred_frame("P5_2021", (pc.P5_HORIZON,), t_p,
                              lambda nm, h: fit_or_load_target_walk(
                                  nm, h, X101, y_p5_21, ok_p5_21, t_p,
                                  months21, pc.P5_PURGE))
    # P2/P5 2018-2019 backcast: train once on perpetual 2020-2023 (88 flow)
    tr_cut = pd.Timestamp("2024-01-01 00:00")
    y_bc = ft.build_targets(z_p, t_p, MEM["vol_p"],
                            tuple(pc.P2_HORIZONS) + (pc.P5_HORIZON,))
    tr_parity = (np.arange(len(t_p)) % 2 == 0)
    ok_bc = {h: ft.ok_mask_for(A, y_bc[h])
             & (t_p <= tr_cut - pd.Timedelta(hours=(
                 pc.P2_PURGE if h != pc.P5_HORIZON else pc.P5_PURGE)))
             & tr_parity
             for h in y_bc}
    ok_bc[pc.P5_HORIZON] = ok_bc[pc.P5_HORIZON] & get_sideways(z_p, "perp")
    log("Step 1: P2 2018-19 backcast fits (once on 2020-2023, 88 flow)")
    QP2_S = build_pred_frame("P2_2018_spot", pc.P2_HORIZONS, t_s,
                             lambda nm, h: fit_or_load_target_once(
                                 nm, h, A, y_bc[h], ok_bc[h], Az))
    log("Step 1: P5 2018-19 backcast fits (once on 2020-2023 sideways, h=8)")
    QP5_S = build_pred_frame("P5_2018_spot", (pc.P5_HORIZON,), t_s,
                             lambda nm, h: fit_or_load_target_once(
                                 nm, h, A, y_bc[h], ok_bc[h], Az))
    # ---------- real prediction score-pipeline garbage-future check
    sig_P2_21 = pc.combine_hourly_predictions(QP2_21, pc.P2_HORIZONS,
                                              n_seeds=SEEDS)
    sig_P5_21 = pc.combine_hourly_predictions(QP5_21, (pc.P5_HORIZON,),
                                              n_seeds=SEEDS)
    sig_P2_S = pc.combine_hourly_predictions(QP2_S, pc.P2_HORIZONS,
                                             n_seeds=SEEDS)
    sig_P5_S = pc.combine_hourly_predictions(QP5_S, (pc.P5_HORIZON,),
                                             n_seeds=SEEDS)
    # cache signals before return evals
    idx21_h, _, _, _ = pc.hourly_grid_periods(z_p, t_p, *c21)
    idxS_h, _, _, _ = pc.hourly_grid_periods(z_s, t_s, *c18)
    model_caus = verify_score_pipeline_causality({
        "P2_2021_23": {
            "signal": sig_P2_21.to_numpy(dtype=float), "idx": idx21_h,
            "pct": get_percentile(sig_P2_21.to_numpy(dtype=float), "P2_2021"),
            "t": t_p, "cutoff": "2022-07-01", "av": get_av(z_p, "perp"),
            "allow": None},
        "P5_2021_23": {
            "signal": sig_P5_21.to_numpy(dtype=float), "idx": idx21_h,
            "pct": get_percentile(sig_P5_21.to_numpy(dtype=float), "P5_2021"),
            "t": t_p, "cutoff": "2022-07-01", "av": get_av(z_p, "perp"),
            "allow": get_sideways(z_p, "perp")},
        "P2_2018_19": {
            "signal": sig_P2_S.to_numpy(dtype=float), "idx": idxS_h,
            "pct": get_percentile(sig_P2_S.to_numpy(dtype=float), "P2_S"),
            "t": t_s, "cutoff": "2019-03-01",
            "av": get_av(z_s, "spot"), "allow": None},
        "P5_2018_19": {
            "signal": sig_P5_S.to_numpy(dtype=float), "idx": idxS_h,
            "pct": get_percentile(sig_P5_S.to_numpy(dtype=float), "P5_S"),
            "t": t_s, "cutoff": "2019-03-01",
            "av": get_av(z_s, "spot"), "allow": get_sideways(z_s, "spot")},
    })
    model_caus_ok = all(v["ok"] for v in model_caus.values())
    log("causality score pipeline:", {k: v["ok"]
                                      for k, v in model_caus.items()})
    atomic_write_json(CAUSAL_MODELS_PATH, {
        "protocol_sha256": EXPECTED_HASH, "generated_utc": utc(),
        "checks": model_caus, "ok": model_caus_ok, "complete": True})
    if not model_caus_ok:
        raise RuntimeError("P2/P5 score pipeline causality failed: STOP")

    # ---------- partner evaluations (returns)
    # P1
    p1p, p1s = p1_full(z_p, t_p), p1_full(z_s, t_s)
    MEM["p1_perp"], MEM["p1_spot"] = p1p, p1s
    P1 = {"2021": p1_window(z_p, t_p, *c21, p1p),
          "2018": p1_window(z_s, t_s, *c18, p1s)}
    # P3
    P3 = {"2021": p3_window(z_p, t_p, *c21),
          "2018": p3_window(z_s, t_s, *c18)}
    # P4
    P4 = {"2021": p4_window(z_p, t_p, *c21),
          "2018": p4_window(z_s, t_s, *c18)}
    # P2
    P2 = {"2021": p2_p5_window(z_p, t_p, *c21, QP2_21, pc.P2_HORIZONS,
                               "P2_2021"),
          "2018": p2_p5_window(z_s, t_s, *c18, QP2_S, pc.P2_HORIZONS,
                               "P2_S")}
    # P5
    P5 = {"2021": p2_p5_window(z_p, t_p, *c21, QP5_21, (pc.P5_HORIZON,),
                               "P5_2021", allowed_flag=get_sideways(
                                   z_p, "perp")),
          "2018": p2_p5_window(z_s, t_s, *c18, QP5_S, (pc.P5_HORIZON,),
                               "P5_S", allowed_flag=get_sideways(
                                   z_s, "spot"))}
    # P6 (no 2018-19 data)
    P6 = {"2021": p6_window(z_p, t_p, *c21, MEM["spot_close_p"],
                            yearly=True)}
    all_p = {"P1": P1, "P2": P2, "P3": P3, "P4": P4, "P5": P5, "P6": P6}
    corr_map = {}
    for name, d in all_p.items():
        corr21 = pc.daily_correlation(d["2021"]["x"], d["2021"]["t_dec"],
                                      v1_A["res"]["pnl"], v1_A["t_dec"])
        corr18 = None
        if "2018" in d:
            corr18 = pc.daily_correlation(d["2018"]["x"],
                                          d["2018"]["t_dec"],
                                          v1_S["res"]["pnl"], v1_S["t_dec"])
        corr_map[name] = {"2021": corr21, "2018": corr18}
    eligible = {}
    for name in ("P1", "P2", "P3", "P4", "P5"):
        m21 = all_p[name]["2021"]["metrics"]
        m18 = all_p[name]["2018"]["metrics"]
        corr21 = corr_map[name]["2021"]
        el = pc.directional_eligible(m21["sharpe"], m18["annual"], corr21)
        eligible[name] = bool(el)
        partners[name] = {
            "2021-2023": _metrics_record(all_p[name]["2021"], corr21),
            "2018-2019": _metrics_record(all_p[name]["2018"],
                                         corr_map[name]["2018"]),
            "correlation_v1_2021_2023": corr21,
            "eligibility": {
                "sharpe_2021_2023_ge_0.5": bool(
                    np.isfinite(m21["sharpe"]) and m21["sharpe"] >= 0.5),
                "return_2018_2019_ge_0": bool(
                    np.isfinite(m18["annual"]) and m18["annual"] >= 0.0),
                "corr_2021_2023_le_0.3": bool(
                    corr21 is not None and np.isfinite(corr21)
                    and corr21 <= 0.3),
                "eligible": bool(el)},
        }
    yrs = all_p["P6"]["2021"]["year_annual"]
    p6_el = pc.p6_eligible(yrs)
    eligible["P6"] = bool(p6_el)
    partners["P6"] = {
        "2021-2023": _metrics_record(all_p["P6"]["2021"],
                                     corr_map["P6"]["2021"],
                                     {"year_annual": yrs}),
        "2018-2019": None,
        "correlation_v1_2021_2023": corr_map["P6"]["2021"],
        "eligibility": {"positive_each_year_2021_2023": bool(p6_el),
                        "year_annual": yrs, "eligible": bool(p6_el)},
    }
    # daily stores for Step 2 / descriptives
    for name in ("P1", "P2", "P3", "P4", "P5", "P6"):
        for per, key in (("2021", "2021"), ("2018", "2018")):
            if per in all_p[name]:
                obj = all_p[name][per]
                daily_store[key][name] = _align_daily(
                    obj["x"], obj["t_dec"],
                    dates_A if key == "2021" else dates_S)
                if "pos" in obj:
                    pos_store[key][name] = obj["pos"]
    MEM["step1_objs"] = all_p
    MEM["daily_store"] = daily_store
    MEM["pos_store"] = pos_store
    MEM["v1_daily_dates"] = {"2021": dates_A, "2018": dates_S}
    out = {
        "protocol_sha256": EXPECTED_HASH,
        "generated_utc": utc(),
        "windows": {"2021-2023": list(c21), "2018-2019": list(c18)},
        "v1": {"2021-2023": _metrics_record(v1_A),
               "2018-2019": _metrics_record(v1_S)},
        "partners": partners,
        "eligible": eligible,
        "directional_eligible": [k for k in ("P1", "P2", "P3", "P4", "P5")
                                 if eligible.get(k)],
        "p6_eligible": bool(eligible.get("P6")),
        "model_causality_ok": model_caus_ok,
        "complete": True,
        "elapsed_seconds": time.time() - t0,
    }
    MEM["step1"] = out
    atomic_write_json(STEP1_PATH, out)
    log("Step 1 done:", {"eligible": eligible}, f"elapsed={time.time() - t0:.1f}s")
    return out


# --------------------------------------------------------------------- Step 2
def build_portfolio_window(start, stop, z, t, v1_obj,
                           partner_hourly_positions, partner_daily_native,
                           p6_unit_builder, dirs, p6_on):
    """Apply the fixed portfolio rule on one window (actual Step 2 or descriptive)."""
    H_idx, nx_h, R_h, fu_h = pc.hourly_grid_periods(z, t, start, stop)
    V_idx = np.asarray(v1_obj["res"]["idx"], dtype=np.int64)
    q4 = np.asarray(v1_obj["res"]["position"], dtype=float)
    if len(H_idx) != 4 * len(V_idx):
        raise RuntimeError("hourly/4h window length mismatch")
    if not np.array_equal(H_idx[::4], V_idx) or not np.all(np.diff(H_idx) == 1):
        raise RuntimeError("hourly/4h grid alignment mismatch")
    u_v1_h = np.repeat(q4, 4)
    dates_v1, sums_v1 = pc.daily_sums(v1_obj["res"]["pnl"], v1_obj["t_dec"])
    n_days = len(dates_v1)
    if len(H_idx) != 24 * n_days:
        raise RuntimeError("window days mismatch")
    v_list = []
    scales = {}
    for name in dirs:
        u_p = np.asarray(partner_hourly_positions[name], dtype=float)
        if len(u_p) != len(H_idx):
            raise RuntimeError(f"{name} hourly position length mismatch")
        p_daily = _align_daily(partner_daily_native[name][0],
                               partner_daily_native[name][1], dates_v1)
        sc = pc.trailing_vol_scale(sums_v1, p_daily,
                                   window=pc.SCALE_WINDOW_DAYS,
                                   min_days=pc.SCALE_WINDOW_DAYS,
                                   ratio=pc.SCALE_RATIO, cap=pc.SCALE_CAP)
        scales[name] = sc
        v_list.append(np.repeat(sc, 24) * u_p)
    p6_unit_h = None
    if p6_on and p6_unit_builder is not None:
        p6_unit_h = p6_unit_builder(H_idx, nx_h, fu_h)
    res = pc.assemble_portfolio(
        v1_obj["res"]["pnl"], u_v1_h, v_list, R_h, fu_h,
        p6_unit_h=p6_unit_h, p6_eligible=bool(p6_on and p6_unit_h is not None),
        cost_bps=COST, p6_cost_mult=1.0, shift_hours=0)
    return {"res": res, "H_idx": H_idx, "nx_h": nx_h, "R_h": R_h,
            "fu_h": fu_h, "V_idx": V_idx, "u_v1_h": u_v1_h,
            "v_list": v_list, "scales": scales, "p6_unit_h": p6_unit_h,
            "dates_v1": dates_v1, "daily_v1": sums_v1, "dirs": list(dirs),
            "p6_on": bool(p6_on and p6_unit_h is not None)}


def step2_stage(payload):
    t0 = time.time()
    z_p, z_s, t_p, t_s = MEM["z_p"], MEM["z_s"], MEM["t_p"], MEM["t_s"]
    X132 = MEM["X132"]
    v1_B = MEM["v1_B"]
    c24 = pc.WINDOW_2024
    dirs = list(payload.get("directional", []))
    p6_on = bool(payload.get("p6", False))
    any_eligible = bool(dirs or p6_on)
    # ---------- partner 2024-2026 table (descriptive) + predictions for fit
    months24 = months_for_window(c24[0], c24[1])
    y_p2_24 = ft.build_targets(z_p, t_p, MEM["vol_p"], pc.P2_HORIZONS)
    ok_p2_24 = {h: ft.ok_mask_for(MEM["A"], y_p2_24[h])
                for h in pc.P2_HORIZONS}
    log("Step 2: P2 2024-2026 fits (132 cols, months 2024-01..2026-12)")
    QP2_24 = build_pred_frame("P2_2024", pc.P2_HORIZONS, t_p,
                              lambda nm, h: fit_or_load_target_walk(
                                  nm, h, X132, y_p2_24[h], ok_p2_24[h],
                                  t_p, months24, pc.P2_PURGE))
    y_p5_24 = ft.build_targets(z_p, t_p, MEM["vol_p"], (pc.P5_HORIZON,))[
        pc.P5_HORIZON]
    ok_p5_24 = ft.ok_mask_for(MEM["A"], y_p5_24) & get_sideways(z_p, "perp")
    log("Step 2: P5 2024-2026 fits (132 cols, sideways rows, h=8)")
    QP5_24 = build_pred_frame("P5_2024", (pc.P5_HORIZON,), t_p,
                              lambda nm, h: fit_or_load_target_walk(
                                  nm, h, X132, y_p5_24, ok_p5_24, t_p,
                                  months24, pc.P5_PURGE))
    # evaluate all six partners alone on 2024-2026
    p1p, p1s = MEM["p1_perp"], MEM["p1_spot"]
    P1_24 = p1_window(z_p, t_p, *c24, p1p)
    P3_24 = p3_window(z_p, t_p, *c24)
    P4_24 = p4_window(z_p, t_p, *c24)
    P2_24 = p2_p5_window(z_p, t_p, *c24, QP2_24, pc.P2_HORIZONS, "P2_2024")
    P5_24 = p2_p5_window(z_p, t_p, *c24, QP5_24, (pc.P5_HORIZON,),
                         "P5_2024", allowed_flag=get_sideways(z_p, "perp"))
    P6_24 = p6_window(z_p, t_p, *c24, MEM["spot_close_p"], yearly=True)
    objs24 = {"P1": P1_24, "P2": P2_24, "P3": P3_24, "P4": P4_24,
              "P5": P5_24, "P6": P6_24}
    dates_B = pc.daily_sums(v1_B["res"]["pnl"], v1_B["t_dec"])[0]
    partners24 = {}
    for name, obj in objs24.items():
        corr = pc.daily_correlation(obj["x"], obj["t_dec"],
                                    v1_B["res"]["pnl"], v1_B["t_dec"])
        rec = _metrics_record(obj, corr)
        if name == "P6":
            rec["year_annual"] = obj["year_annual"]
        partners24[name] = rec
    # ---------- portfolio on 2024-2026
    port = None
    gates = None
    gate_details = None
    fakes_summary = None
    verdict = "NO PARTNER FOUND"
    if any_eligible:
        H_idx, nx_h, R_h, fu_h = pc.hourly_grid_periods(z_p, t_p, *c24)
        partner_pos_h = {}
        if "P1" in dirs:
            didx_w, _ = pc.day_indices(t_p, *c24)
            mid = p1p["mid"]
            j = np.searchsorted(mid, didx_w)
            w_daily = p1p["weights"][j]
            partner_pos_h["P1"] = np.repeat(w_daily, 24)
        if "P2" in dirs:
            partner_pos_h["P2"] = P2_24["pos"]
        if "P3" in dirs:
            partner_pos_h["P3"] = P3_24["pos"]
        if "P4" in dirs:
            partner_pos_h["P4"] = P4_24["pos"]
        if "P5" in dirs:
            partner_pos_h["P5"] = P5_24["pos"]
        daily_native = {}
        for name in dirs:
            if name == "P1":
                daily_native[name] = (P1_24["x"], P1_24["t_dec"])
            else:
                daily_native[name] = (objs24[name]["x"],
                                      objs24[name]["t_dec"])
        spot = MEM["spot_close_p"]

        def p6_unit_builder(H_idx_, nx_, fu_):
            return pc.p6_hourly_unit(spot, z_p["pc"], H_idx_, nx_, fu_)

        port = build_portfolio_window(
            c24[0], c24[1], z_p, t_p, v1_B, partner_pos_h, daily_native,
            p6_unit_builder if p6_on else None, dirs, p6_on)
        port_pnl = port["res"]["pnl4"]
        t_V = v1_B["t_dec"]
        port_met = pc.metrics_on_grid(port_pnl, t_V, pc.AN_4H)
        port_met["correlation_v1"] = pc.daily_correlation(
            port_pnl, t_V, v1_B["res"]["pnl"], v1_B["t_dec"])
        v1_met = v1_B["metrics"]
        # gates
        g1 = pc.gate_g1(port_met["annual"], v1_met["annual"])
        g2 = pc.gate_g2(port_met["sharpe"], v1_met["sharpe"])
        g3 = pc.gate_g3(port_met["stagnation_days"],
                        v1_met["stagnation_days"])
        g4 = pc.gate_g4(port_met["drawdown"], v1_met["drawdown"])
        # halves G6
        h1 = (t_V >= pd.Timestamp("2024-01-01")) & (
            t_V < pd.Timestamp("2025-07-01"))
        h2 = (t_V >= pd.Timestamp("2025-07-01")) & (
            t_V < pd.Timestamp("2026-12-15"))
        sh_p_h1 = pc.metrics_on_grid(port_pnl[h1], t_V[h1],
                                     pc.AN_4H)["sharpe"]
        sh_v_h1 = pc.metrics_on_grid(v1_B["res"]["pnl"][h1], t_V[h1],
                                     pc.AN_4H)["sharpe"]
        sh_p_h2 = pc.metrics_on_grid(port_pnl[h2], t_V[h2],
                                     pc.AN_4H)["sharpe"]
        sh_v_h2 = pc.metrics_on_grid(v1_B["res"]["pnl"][h2], t_V[h2],
                                     pc.AN_4H)["sharpe"]
        g6 = pc.gate_g6(sh_p_h1, sh_v_h1, sh_p_h2, sh_v_h2)
        # G7 double cost on partner trades (v1 costs unchanged)
        res_double = pc.assemble_portfolio(
            v1_B["res"]["pnl"], port["u_v1_h"], port["v_list"],
            port["R_h"], port["fu_h"], p6_unit_h=port["p6_unit_h"],
            p6_eligible=port["p6_on"], cost_bps=2.0 * COST, p6_cost_mult=2.0,
            shift_hours=0)
        sh_double = pc.metrics_on_grid(res_double["pnl4"], t_V,
                                       pc.AN_4H)["sharpe"]
        g7 = pc.gate_g7(sh_double, v1_met["sharpe"])
        # G5
        p6_years_24_26 = P6_24["year_annual"]
        if dirs:
            plan = MEM["plan"]
            shifts = plan["g5_shifts"]
            fake_sharpes = []
            for j, k in enumerate(shifts):
                fp = FAKE_DIR / f"fake_{j:03d}.json"
                done = load_json_complete(fp, ("j", "k_days", "sharpe",
                                               "complete", "timestamp"))
                ok_done = False
                if done is not None and done.get("complete") is True:
                    try:
                        ok_done = (int(done["j"]) == j
                                   and int(done["k_days"]) == int(k)
                                   and np.isfinite(float(done["sharpe"])))
                    except Exception:
                        ok_done = False
                if ok_done:
                    fake_sharpes.append(float(done["sharpe"]))
                    continue
                r_fake = pc.assemble_portfolio(
                    v1_B["res"]["pnl"], port["u_v1_h"], port["v_list"],
                    port["R_h"], port["fu_h"], p6_unit_h=port["p6_unit_h"],
                    p6_eligible=port["p6_on"], cost_bps=COST,
                    p6_cost_mult=1.0, shift_hours=24 * int(k))
                sh = pc.metrics_on_grid(r_fake["pnl4"], t_V,
                                        pc.AN_4H)["sharpe"]
                uc.assert_no_early_p_value(j + 1, pc.G5_DRAWS,
                                           {"j": j, "sharpe": sh})
                payload_fake = {"j": j, "k_days": int(k), "sharpe": float(sh),
                                "complete": True, "timestamp": utc()}
                atomic_write_json(fp, payload_fake)
                fake_sharpes.append(float(sh))
                if (j + 1) % 100 == 0 or j == 0:
                    log(f"  G5 fake {j + 1}/{pc.G5_DRAWS} k={int(k)} "
                        f"sharpe={sh:.4f}")
            if len(fake_sharpes) != pc.G5_DRAWS:
                raise RuntimeError("G5 fakes incomplete: STOP")
            pv = uc.p_value_complete(port_met["sharpe"],
                                     np.asarray(fake_sharpes, dtype=float),
                                     pc.G5_DRAWS)
            g5 = pc.gate_g5_p(pv)
            fakes_summary = {
                "n": pc.G5_DRAWS, "seed": pc.G5_SEED,
                "min_shift_days": pc.G5_MIN_SHIFT_DAYS,
                "n_days": plan["g5_n_days"],
                "observed_sharpe": float(port_met["sharpe"]),
                "p_value": float(pv),
                "count_ge": int(np.sum(np.asarray(fake_sharpes)
                                       >= port_met["sharpe"])),
                "null_mean": float(np.mean(fake_sharpes)),
                "null_std": float(np.std(fake_sharpes)),
                "null_min": float(np.min(fake_sharpes)),
                "null_max": float(np.max(fake_sharpes)),
                "pass": bool(g5),
            }
            log(f"G5 complete: p={pv:.5f} pass={g5} "
                f"obs_sharpe={port_met['sharpe']:.4f} "
                f"null_mean={fakes_summary['null_mean']:.4f}")
        else:
            # P6 only
            if not p6_on:
                raise RuntimeError("G5 has no directional partners and no P6")
            g5 = pc.gate_g5_p6(p6_years_24_26)
            fakes_summary = {"mode": "p6_only_positive_each_year",
                             "year_annual_2024_2026": p6_years_24_26,
                             "pass": bool(g5)}
            log(f"G5 (P6 only): years={p6_years_24_26} pass={g5}")
        gates = {"G1": bool(g1), "G2": bool(g2), "G3": bool(g3),
                 "G4": bool(g4), "G5": bool(g5), "G6": bool(g6),
                 "G7": bool(g7)}
        verdict = pc.verdict(True, gates)
        gate_details = {
            "G1": {"port_annual": port_met["annual"],
                   "v1_annual": v1_met["annual"], "pass": bool(g1)},
            "G2": {"port_sharpe": port_met["sharpe"],
                   "v1_sharpe": v1_met["sharpe"],
                   "diff": port_met["sharpe"] - v1_met["sharpe"],
                   "pass": bool(g2)},
            "G3": {"port_stagnation_days": port_met["stagnation_days"],
                   "v1_stagnation_days": v1_met["stagnation_days"],
                   "limit_0.75_v1": 0.75 * v1_met["stagnation_days"],
                   "pass": bool(g3)},
            "G4": {"port_drawdown": port_met["drawdown"],
                   "v1_drawdown": v1_met["drawdown"], "pass": bool(g4)},
            "G5": fakes_summary,
            "G6": {"H1": [pd.Timestamp("2024-01-01"),
                          pd.Timestamp("2025-07-01")],
                   "H2": [pd.Timestamp("2025-07-01"),
                          pd.Timestamp("2026-12-15")],
                   "port_h1": sh_p_h1, "v1_h1": sh_v_h1,
                   "port_h2": sh_p_h2, "v1_h2": sh_v_h2,
                   "pass": bool(g6)},
            "G7": {"port_sharpe_double_cost": sh_double,
                   "v1_sharpe": v1_met["sharpe"], "pass": bool(g7)},
        }
    else:
        port_met = None
    out = {
        "protocol_sha256": EXPECTED_HASH,
        "generated_utc": utc(),
        "selection": payload,
        "v1_2024_2026": v1_B["metrics"],
        "partners_2024_2026": partners24,
        "portfolio": None if port is None else {
            "metrics": port_met,
            "dirs": dirs, "p6_on": p6_on,
            "scales_summary": {
                k: {"min": float(np.min(v)), "max": float(np.max(v)),
                    "mean": float(np.mean(v))}
                for k, v in (port["scales"].items() if port else [])},
            "mean_net_exposure": float(np.mean(
                port["u_v1_h"] + (
                    sum(port["res"]["final_partner_positions"])
                    if port["res"]["final_partner_positions"] else 0.0)))
            if port is not None else None,
            "mean_abs_partner_exposure": {
                name: float(np.mean(np.abs(f)))
                for name, f in zip(
                    port["dirs"],
                    port["res"]["final_partner_positions"])} if port else {},
            "p6_mean_size": float(np.mean(port["res"]["p6_size"]))
            if (port is not None and port["p6_on"]) else None,
        },
        "gates": gates,
        "gate_details": gate_details,
        "fakes_summary": fakes_summary,
        "verdict": verdict,
        "complete": True,
        "elapsed_seconds": time.time() - t0,
    }
    MEM["step2"] = out
    MEM["objs24"] = objs24
    MEM["partners24"] = partners24
    MEM["dates_B"] = dates_B
    MEM["port_2024"] = port
    atomic_write_json(STEP2_PATH, out)
    log("Step 2 done: verdict=", verdict,
        f"elapsed={time.time() - t0:.1f}s")
    return out


# ---------------------------------------------------------------- descriptive
def descriptive_stage():
    t0 = time.time()
    t_p, t_s = MEM["t_p"], MEM["t_s"]
    z_p, z_s = MEM["z_p"], MEM["z_s"]
    step1 = MEM["step1"]
    step2 = MEM["step2"]
    payload = step2["selection"]
    dirs = list(payload.get("directional", []))
    p6_on = bool(payload.get("p6", False))
    v1_A, v1_S, v1_B = MEM["v1_A"], MEM["v1_S"], MEM["v1_B"]
    objs24 = MEM["objs24"]
    daily_store = MEM["daily_store"]
    s1objs = MEM["step1_objs"]
    dates_A = MEM["v1_daily_dates"]["2021"]
    dates_S = MEM["v1_daily_dates"]["2018"]
    dates_B = MEM["dates_B"]
    # daily series per partner per period (aligned to v1 dates)
    daily = {
        "2021": {"v1": pc.daily_sums(v1_A["res"]["pnl"], v1_A["t_dec"])[1]},
        "2018": {"v1": pc.daily_sums(v1_S["res"]["pnl"], v1_S["t_dec"])[1]},
        "2024": {"v1": pc.daily_sums(v1_B["res"]["pnl"], v1_B["t_dec"])[1]},
    }
    for name in ("P1", "P2", "P3", "P4", "P5"):
        daily["2021"][name] = daily_store["2021"][name]
        daily["2018"][name] = daily_store["2018"][name]
        obj = objs24[name]
        daily["2024"][name] = _align_daily(obj["x"], obj["t_dec"], dates_B)
    daily["2021"]["P6"] = daily_store["2021"]["P6"]
    daily["2024"]["P6"] = _align_daily(objs24["P6"]["x"],
                                       objs24["P6"]["t_dec"], dates_B)
    # pairs every period
    names_all = ("P1", "P2", "P3", "P4", "P5", "P6")
    pairs = {}
    for per, dates in (("2021", dates_A), ("2018", dates_S),
                       ("2024", dates_B)):
        pairs[per] = {}
        present = [n for n in names_all if n in daily[per]]
        for i in range(len(present)):
            for j in range(i + 1, len(present)):
                a, b = present[i], present[j]
                blend = 0.5 * daily[per][a] + 0.5 * daily[per][b]
                m = pc.metrics_on_grid(blend, pd.DatetimeIndex(dates),
                                       pc.AN_DAILY)
                pairs[per][f"{a}+{b}"] = {
                    "annual": m["annual"], "sharpe": m["sharpe"],
                    "drawdown": m["drawdown"],
                    "stagnation_days": m["stagnation_days"]}
    # average time under water
    uw = {}
    for per, dates in (("2021", dates_A), ("2018", dates_S),
                       ("2024", dates_B)):
        uw[per] = {}
        for n, s in daily[per].items():
            uw[per][n] = pc.underwater_stats(s, pd.DatetimeIndex(dates))
    # portfolio vs v1 on every period: 2024 actual; earlier descriptive
    port_vs_v1 = {"2024": {
        "v1": v1_B["metrics"],
        "portfolio": (None if MEM.get("port_2024") is None
                      else step2["portfolio"]["metrics"]),
        "role": "step 2 (gates)"}}
    if MEM.get("port_2024") is not None:
        port_vs_v1["2024"]["portfolio_stagnation_at_v1_vol"] = (
            pc.drift_vol_match_stagnation(
                MEM["port_2024"]["res"]["pnl4"], v1_B["t_dec"],
                v1_B["res"]["pnl"], v1_B["t_dec"]))
        uw["2024"]["portfolio"] = pc.underwater_stats(
            MEM["port_2024"]["res"]["pnl4"], v1_B["t_dec"])
    # descriptive portfolio on 2021-2023 and 2018-2019 with same fixed rule
    # (never used to choose; 2018-19 has no P6 data)
    def desc_portfolio(per, dates, z, t, v1_obj, objects, allow_p6):
        try:
            win = pc.WINDOW_2021 if per == "2021" else pc.WINDOW_2018
            objs_per = {n: objects[n][per] for n in objects
                        if per in objects[n]}
            pos_h = {}
            p1full = MEM["p1_perp"] if per == "2021" else MEM["p1_spot"]
            if "P1" in dirs:
                didx_w, _ = pc.day_indices(t, *win)
                j = np.searchsorted(p1full["mid"], didx_w)
                pos_h["P1"] = np.repeat(p1full["weights"][j], 24)
            for name in dirs:
                if name in ("P2", "P3", "P4", "P5"):
                    pos_h[name] = objs_per[name]["pos"]
            daily_native = {name: (objs_per[name]["x"],
                                   objs_per[name]["t_dec"]) for name in dirs}
            use_p6 = bool(allow_p6 and p6_on and per == "2021")
            spot = MEM["spot_close_p"]

            def p6_builder(H, nx, fu):
                return pc.p6_hourly_unit(spot, z_p["pc"], H, nx, fu)

            pr = build_portfolio_window(
                win[0], win[1], z, t, v1_obj, pos_h, daily_native,
                p6_builder if use_p6 else None, dirs, use_p6)
            t_V = v1_obj["t_dec"]
            met = pc.metrics_on_grid(pr["res"]["pnl4"], t_V, pc.AN_4H)
            met["stagnation_at_v1_vol"] = pc.drift_vol_match_stagnation(
                pr["res"]["pnl4"], t_V, v1_obj["res"]["pnl"], t_V)
            return {"metrics": met,
                    "role": "descriptive only (same fixed rule, in-sample; "
                            "never used to choose or gate)"}
        except Exception as exc:
            return {"error": str(exc),
                    "role": "descriptive only"}

    if MEM.get("port_2024") is not None:
        port_vs_v1["2021"] = {
            "v1": v1_A["metrics"],
            "portfolio": desc_portfolio("2021", dates_A, z_p, t_p, v1_A,
                                        s1objs, True)}
        port_vs_v1["2018"] = {
            "v1": v1_S["metrics"],
            "portfolio": desc_portfolio("2018", dates_S, z_s, t_s, v1_S,
                                        s1objs, False)}
    out = {
        "protocol_sha256": EXPECTED_HASH,
        "generated_utc": utc(),
        "pairs": pairs,
        "underwater": uw,
        "portfolio_vs_v1_every_period": port_vs_v1,
        "note": ("pairs are 50/50 blends of daily net PnL series; underwater "
                 "is mean spell length of UTC days below running peak and "
                 "fraction of days below peak; earlier-period portfolio is "
                 "descriptive only and never used to choose/gate"),
        "elapsed_seconds": time.time() - t0,
    }
    atomic_write_json(DESCRIPTIVE_PATH, out)
    log("descriptive done", f"elapsed={time.time() - t0:.1f}s")
    return out


# ---------------------------------------------------------------------- output
def write_tables(rep, proofs, step1, step2, desc, sel_info):
    L = []
    L.append("## V14 reproduction (tolerance 0.02; stagnation 564 exact)")
    for k in ("A_2021_23", "S_2018_19", "v1_2024_26"):
        r = rep[k]
        m = r["observed"]
        L.append(f"- {k}: annual {m['annual']:.4f} | Sharpe {m['sharpe']:.4f} | "
                 f"dd {m['drawdown']:.4f} | stagn {m['stagnation_days']} | "
                 f"trades {m['trades']}")
    L.append(f"- retrained month 2024-01 max_abs_diff "
             f"{rep['one_month_base_dom']['max_abs_diff']:.3e}")
    L.append("\n## Step 1 — six partners alone")
    L.append("| Partner | 2021-23 ann% | Sharpe | DD% | stag | trades | PF | "
             "corr v1 | 2018-19 ann% | Sharpe | DD% | stag | trades | PF | "
             "eligible |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
             "---:|---:|---|")
    def fmt(v, nd=4):
        if v is None:
            return "n/a"
        try:
            fv = float(v)
        except Exception:
            return "n/a"
        if not np.isfinite(fv):
            return "n/a"
        return f"{fv:.{nd}f}"

    for name in ("P1", "P2", "P3", "P4", "P5", "P6"):
        p = step1["partners"][name]
        a = p["2021-2023"]
        b = p.get("2018-2019") or {}
        L.append(
            f"| {name} | {fmt(a['annual'])} | {fmt(a['sharpe'])} | "
            f"{fmt(a['drawdown'])} | {a['stagnation_days']} | "
            f"{a['trades']} | {fmt(a['profit_factor'], 3)} | "
            f"{fmt(a.get('correlation_v1'), 3)} | "
            + (f"{fmt(b['annual'])} | {fmt(b['sharpe'])} | "
               f"{fmt(b['drawdown'])} | {b['stagnation_days']} | "
               f"{b['trades']} | {fmt(b['profit_factor'], 3)} | "
               if b else "n/a | n/a | n/a | n/a | n/a | n/a | ")
            + f"{'YES' if p['eligibility']['eligible'] else 'no'} |")
    L.append("\n## Step 2 — partners alone 2024-2026 (descriptive)")
    L.append("| Partner | ann% | Sharpe | DD% | stag | trades | PF | corr v1 |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    for name in ("P1", "P2", "P3", "P4", "P5", "P6"):
        m = step2["partners_2024_2026"][name]
        pf = "n/a" if m["profit_factor"] is None else f"{m['profit_factor']:.3f}"
        L.append(f"| {name} | {fmt(m['annual'])} | {fmt(m['sharpe'])} | "
                 f"{fmt(m['drawdown'])} | {m['stagnation_days']} | "
                 f"{m['trades']} | {pf} | "
                 f"{fmt(m['correlation_v1'], 3)} |")
    L.append("\n## Step 2 — v1 vs portfolio (2024-01-01..2026-12-15)")
    v = step2["v1_2024_2026"]
    L.append(f"- v1: annual {v['annual']:.4f}% | Sharpe {v['sharpe']:.4f} | "
             f"dd {v['drawdown']:.4f}% | stagn {v['stagnation_days']} | "
             f"trades {v['trades']}")
    if step2.get("portfolio") is not None:
        pm = step2["portfolio"]["metrics"]
        L.append(f"- portfolio ({step2['portfolio']['dirs']}, P6="
                 f"{step2['portfolio']['p6_on']}): annual {pm['annual']:.4f}% "
                 f"| Sharpe {pm['sharpe']:.4f} | dd {pm['drawdown']:.4f}% | "
                 f"stagn {pm['stagnation_days']} | corr v1 "
                 f"{pm['correlation_v1']:.3f}")
        L.append("### Gates")
        for k in ("G1", "G2", "G3", "G4", "G5", "G6", "G7"):
            g = step2["gate_details"][k]
            L.append(f"- {k}: {json.dumps(clean(g))}")
    L.append(f"- **Verdict: {step2['verdict']}**")
    L.append("\n## Selection")
    L.append(f"- {json.dumps(clean(sel_info))}")
    L.append("\n## Descriptive")
    L.append("- pairs/underwater/earlier-period portfolio in descriptive.json")
    P = TABLES_PATH
    fd, tmp = tempfile.mkstemp(prefix=".tables.", suffix=".tmp",
                               dir=str(P.parent))
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
        fh.flush()
    os.replace(tmp, P)
    return "\n".join(L)


# ------------------------------------------------------------------------ main
def main():
    global LOG_FH
    OUT.mkdir(parents=True, exist_ok=True)
    LOG_FH = open(LOG_PATH, "a", encoding="utf-8")
    log("=== V14 run start ===")
    t_start = time.time()
    try:
        proto = check_protocol_and_write_decisions()
        prio = set_low_priority()
        log("priority:", json.dumps(prio))
        if not prio.get("below_normal_verified", False):
            log("WARNING: below-normal priority not verified")
        load_data()
        plan = load_plan()
        MEM["plan"] = plan
        # reproduction first (base metrics before features/returns)
        rep = reproduction_stage()
        # features (load cache / build) then causality
        build_or_load_features()
        proofs = causality_stage()
        # step 1
        step1 = step1_stage()
        # selection (timestamped, before step 2)
        dirs = list(step1["directional_eligible"])
        p6_el = bool(step1["p6_eligible"])
        payload = {
            "eligible": step1["eligible"],
            "directional": dirs,
            "p6": p6_el,
            "chosen": (sorted(dirs + (["P6"] if p6_el else []))
                       or None),
            "rule": "protocol V14 eligibility; all eligible included",
        }
        written = pc.write_selection(SELECTION_PATH, payload)
        log("selection written:", json.dumps(clean(written)))
        loaded = pc.load_selection_checked(SELECTION_PATH)
        # step 2 only after valid timestamped selection
        step2 = pc.run_after_selection(SELECTION_PATH, step2_stage, loaded)
        # descriptives
        desc = descriptive_stage()
        tables = write_tables(rep, proofs, step1, step2, desc, loaded)
        results = {
            "protocol_sha256": EXPECTED_HASH,
            "generated_utc": utc(),
            "priority": prio,
            "reproduction": rep,
            "causality_ok": proofs.get("ok"),
            "causality_models_ok": step1.get("model_causality_ok"),
            "selection": loaded,
            "eligible": step1["eligible"],
            "verdict": step2["verdict"],
            "step2_portfolio": (None if step2.get("portfolio") is None
                                else step2["portfolio"]["metrics"]),
            "gates": step2.get("gates"),
            "gate_details": step2.get("gate_details"),
            "v1_2024_2026": step2["v1_2024_2026"],
            "partners_2024_2026": step2["partners_2024_2026"],
            "total_seconds": time.time() - t_start,
        }
        atomic_write_json(RESULTS_PATH, results)
        log("outputs written to", OUT,
            f"total={time.time() - t_start:.1f}s")
        final_line(f"DONE verdict={step2['verdict']} "
                   f"seconds={time.time() - t_start:.1f}")
    except Exception as exc:
        log("ERROR:", repr(exc))
        log(traceback.format_exc())
        final_line(f"FAILED {type(exc).__name__}: {exc}")
        raise


if __name__ == "__main__":
    main()
