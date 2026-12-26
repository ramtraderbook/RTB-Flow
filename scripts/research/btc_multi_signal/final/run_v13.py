"""V13 final sweep study runner (sealed protocol PROTOCOL_V13_FINAL.md).

Order enforced in code:
  1. protocol sha256 + byte-identical copy check, BELOW_NORMAL priority verified,
     fixed plan saved BEFORE first fit, DECISIONS copied to output;
  2. read-only data load, footprint hourly bucket cache, derived features cache;
  3. causality proof (garbage future, every family A-F/H, both series) and
     brute-force random-row checks on both series;
  4. reproduction (A base, S base, v1 2024-26 incl. stagnation 564, retrained
     base_dom month equal to pred_v3) - any failure stops;
  5. Step 1: nine candidates on windows A and S, eligibility, atomic timestamped
     selection.json (written BEFORE any Step 2 / 2024-2026 number);
  6. Step 2 (only after valid selection): chosen candidate on 2024-2026 with
     G1-G6 (100 circular-shift fakes for G4, one seed, p only after all 100
     complete), or descriptive 2024-2026 table only when nothing is eligible;
  7. descriptive 2024-2026 table (v1 + nine candidates), results, tables, DONE.

Resumable: prediction parquets, fake JSONs, feature caches and stage JSONs are
atomic and reused only when valid. LightGBM n_jobs=4, one fit at a time.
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
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
for _p in (str(HERE), str(HERE.parent / "stress"), str(HERE.parent / "drought"),
           str(HERE.parent / "improve"), str(HERE.parent / "response"),
           str(HERE.parent / "unseen"), str(HERE.parent / "management")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import final_core as fc  # noqa: E402
import evaluate as ev  # noqa: E402
import pipeline as pl  # noqa: E402
import features as ft  # noqa: E402
import train as trmod  # noqa: E402
import improve_core as ic  # noqa: E402
import unseen_core as uc  # noqa: E402

RESEARCH = Path("D:/RTB-Flow/results/multi_signal")
DATA_DIR = Path("D:/RTB-Flow/results/research_data/btcusdt")
V7 = RESEARCH / "improve" / "v7"
V9 = RESEARCH / "unseen" / "v9"
OUT = RESEARCH / "final" / "v13"
PRED_DIR = OUT / "pred"
FAKE_DIR = OUT / "fakes"
LOG_PATH = OUT / "run.log"
PLAN_PATH = OUT / "plan.json"
FEAT_PERP = OUT / "features_perp.parquet"
FEAT_SPOT = OUT / "features_spot.parquet"
FP_PERP = OUT / "fp_hourly_perp.npz"
FP_SPOT = OUT / "fp_hourly_spot.npz"
PROOF_PATH = OUT / "data_proofs.json"
REPRO_PATH = OUT / "reproduction.json"
STEP1_PATH = OUT / "step1.json"
SELECTION_PATH = OUT / "selection.json"
FAKE_STEP2_PATH = OUT / "fakes_summary.json"
STEP2_PATH = OUT / "step2.json"
RESULTS_PATH = OUT / "results.json"
TABLES_PATH = OUT / "tables.md"
DECISIONS_SRC = HERE / "DECISIONS.md"
REF_PROTO = HERE.parent / "reference" / "PROTOCOL_V13_FINAL.md"
SRC_PROTO = RESEARCH / "PROTOCOL_V13_FINAL.md"
SEALED_SHA = RESEARCH / "PROTOCOL_V13_FINAL.sha256"
EXPECTED_HASH = "f0860295253b2da2bc39659be365449953d6c0c2e622ebc462b7b707020e60e6"
DOM_PATH = RESEARCH / "dom_hourly.parquet"

COST = 6.5
N_JOBS = 4
SEEDS5 = 5
A_MS = pd.date_range("2021-01-01", "2023-12-01", freq="MS")
B_MS = trmod.MONTH_STARTS
BACK_END = pd.Timestamp("2024-01-01 00:00")
PURGE3 = {h: fc.target_purge(h) for h in fc.HORIZONS}
PURGE5 = {h: fc.target_purge(h) for h in fc.HORIZONS_G}
FAMILY_ADDED = {k: list(v) for k, v in fc.FAMILY_COLUMNS.items()}
LOG_FH = None
MEM = {}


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


def load_json_complete(path, required=()):
    path = Path(path)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict) or payload.get("complete") is not True:
        return None
    for k in required:
        if k not in payload:
            return None
    return payload


# ------------------------------------------------------------------ safety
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
    m = re.search(r"\b[0-9a-fA-F]{64}\b", sealed_text)
    sealed = m.group(0).lower() if m else ""
    identical = SRC_PROTO.exists() and (
        REF_PROTO.read_bytes() == SRC_PROTO.read_bytes())
    ok = (h == sealed and h == EXPECTED_HASH and identical)
    log(f"protocol sha256 {h}; sealed {sealed}; copy_identical={identical}; "
        f"match={ok}")
    if not ok:
        raise RuntimeError("protocol hash/copy mismatch: STOP")
    return h


# ------------------------------------------------------------ base data load
def load_base_data():
    if "loaded" in MEM:
        return
    z = np.load(RESEARCH / "hourly.npz")
    MEM["z"] = {k: z[k] for k in z.files}
    qv3 = pd.read_parquet(RESEARCH / "pred_v3.parquet")
    MEM["qv3"] = qv3
    T = qv3.index
    MEM["T"] = T
    zs = np.load(V9 / "hourly_spot.npz")
    MEM["zs"] = {k: zs[k] for k in zs.files}
    n_s = len(MEM["zs"]["pc"])
    MEM["TS"] = pd.date_range("2017-08-17 01:00", periods=n_s, freq="h")
    A_orig, Bp, Dm, t_feat, vol, tb, ts = ft.build_features(
        MEM["z"], DOM_PATH, W=1440)
    assert (t_feat == T).all()
    assert A_orig.shape[1] == 88 and Bp.shape[1] == 101 and Dm.shape[1] == 31
    MEM["A_orig"] = A_orig
    MEM["Bp"] = Bp
    MEM["Dm"] = Dm
    MEM["base_dom"] = pd.concat([Bp, Dm], axis=1).astype("float32")
    MEM["vol"] = vol
    MEM["A_PERP"] = uc.build_flow_features(
        T, MEM["z"]["pc"], MEM["z"]["hi"], MEM["z"]["lo"],
        MEM["z"]["T"], MEM["z"]["ext"], MEM["z"]["lev"], MEM["z"]["wk"])
    MEM["A_SPOT"] = uc.build_flow_features(
        MEM["TS"], MEM["zs"]["pc"], MEM["zs"]["hi"], MEM["zs"]["lo"],
        MEM["zs"]["T"], MEM["zs"]["ext"], MEM["zs"]["lev"], MEM["zs"]["wk"])
    assert MEM["A_SPOT"].shape[1] == 88
    vol_s = pd.Series(np.log(MEM["zs"]["pc"]), index=MEM["TS"]).diff().rolling(
        720, min_periods=600).std()
    o5 = pd.Series(MEM["z"]["o5"], index=T)
    vol_p = pd.Series(vol, index=T)
    MEM["o5_p"] = o5
    MEM["vol_p"] = vol_p
    MEM["vol_s_series"] = vol_s
    MEM["Y3"] = {h: ft.build_targets(MEM["z"], T, vol, fc.HORIZONS)[h]
                 for h in fc.HORIZONS}
    MEM["Y5"] = fc.build_targets_ext(o5, vol_p, fc.HORIZONS_G)
    MEM["ok3"] = {h: ft.ok_mask_for(A_orig, MEM["Y3"][h])
                  for h in fc.HORIZONS}
    MEM["ok5"] = {h: ft.ok_mask_for(A_orig, MEM["Y5"][h])
                  for h in fc.HORIZONS_G}
    MEM["av_p"] = pl.vol_scale(MEM["z"])
    MEM["av_s"] = pl.vol_scale(MEM["zs"])
    MEM["IDX_A"], MEM["I1_A"] = pl.decision_indices(T, "2021-01-01",
                                                    "2024-01-01")
    MEM["IDX_B"], MEM["I1_B"] = pl.decision_indices(T, "2024-01-01",
                                                    "2026-12-15")
    MEM["IDX_S"], MEM["I1_S"] = pl.decision_indices(MEM["TS"], "2018-02-01",
                                                    "2019-12-29")
    MEM["loaded"] = True
    log(f"base data loaded: perp n={len(T)} spot n={len(MEM['TS'])} "
        f"A_dec={len(MEM['IDX_A'])} B_dec={len(MEM['IDX_B'])} "
        f"S_dec={len(MEM['IDX_S'])}")


def build_or_load_plan():
    shifts = fc.shifts_100()
    plan = {
        "protocol_sha256": EXPECTED_HASH,
        "created_utc": utc(),
        "seed_shifts": 20261225,
        "shifts_100_days": [int(x) for x in shifts],
        "shift_n_days": 2544,
        "shift_min_days": 30,
        "gbm_seeds_5": 5,
        "gbm_one_seed": 1,
        "lightgbm_n_jobs": N_JOBS,
        "cost_bps": COST,
        "purge": {"base": 73, "long_168_336": 337},
        "windows": {
            "A": ["2021-01-01", "2024-01-01"],
            "S": ["2018-02-01", "2019-12-29"],
            "B": ["2024-01-01", "2026-12-15"],
        },
        "schedule_months": {"A": [str(x.date()) for x in A_MS],
                            "B": [str(x.date()) for x in B_MS]},
        "eligibility": {"A_sharpe_gain_ge": 0.05, "S_sharpe_gain_ge": 0.0,
                        "combined_stagnation": "not longer"},
        "gates": {"G1_sharpe_add": 0.10, "G3_ratio": 0.90,
                  "G4_fakes": 100, "G4_p_le": 0.05},
        "families": {k: list(v) for k, v in fc.FAMILY_COLUMNS.items()},
    }
    if PLAN_PATH.exists():
        old = json.loads(PLAN_PATH.read_text(encoding="utf-8"))
        if (old.get("protocol_sha256") != EXPECTED_HASH
                or old.get("shifts_100_days") != plan["shifts_100_days"]):
            raise RuntimeError("existing plan differs: STOP")
        log("plan loaded", PLAN_PATH)
        return old
    atomic_write_json(PLAN_PATH, plan)
    log("plan saved BEFORE first fit", PLAN_PATH,
        "shifts_hash=", hashlib.sha256(
            json.dumps(plan["shifts_100_days"]).encode()).hexdigest()[:16])
    return plan


# ---------------------------------------------------------- footprint cache
def _day_ms(d):
    return int(pd.Timestamp(d).value // 1_000_000)


def build_or_load_fp(kind):
    n_hours = 61056 if kind == "perp" else 20808
    n_days = 2544 if kind == "perp" else 867
    first_day = pd.Timestamp("2020-01-01") if kind == "perp" else \
        pd.Timestamp("2017-08-17")
    path = FP_PERP if kind == "perp" else FP_SPOT
    if path.exists():
        try:
            f = np.load(path)
            h = f["h"].astype(np.int64)
            b = f["bucket"].astype(np.int64)
            bu = f["buy"].astype(np.float64)
            se = f["sell"].astype(np.float64)
            if (len(h) == len(b) == len(bu) == len(se)
                    and int(f["n_hours"]) == n_hours
                    and int(f["n_days"]) == n_days
                    and (len(h) == 0 or (h.min() >= 0 and h.max() < n_hours))):
                log(f"fp cache loaded: {kind} rows={len(h)} "
                    f"bytes={path.stat().st_size}")
                return {"h": h, "bucket": b, "buy": bu, "sell": se}
        except Exception as exc:
            log(f"fp cache invalid ({kind}): {exc!r}; rebuilding")
    fp_dir = (DATA_DIR / "footprint_1m" if kind == "perp"
              else DATA_DIR / "spot_footprint_1m")
    t0 = time.time()
    hs, bs, bus, ses = [], [], [], []
    day0_ms = _day_ms(first_day)
    for i in range(n_days):
        day = first_day + pd.Timedelta(days=i)
        p = fp_dir / f"{day.strftime('%Y-%m-%d')}.fp.parquet"
        if not p.exists():
            raise RuntimeError(f"footprint day missing: {p}")
        df = pd.read_parquet(p, columns=["minute_ms", "bucket", "buy", "sell"])
        if len(df) == 0:
            continue
        hh = i * 24 + ((df["minute_ms"].to_numpy(dtype=np.int64)
                        - _day_ms(day)) // 3600000)
        df = df.assign(h=hh)
        df = df[(df.h >= 0) & (df.h < n_hours)]
        g = df.groupby(["h", "bucket"], sort=True)[["buy", "sell"]].sum()
        hs.append(g.index.get_level_values(0).to_numpy(dtype=np.int64))
        bs.append(g.index.get_level_values(1).to_numpy(dtype=np.int64))
        bus.append(g["buy"].to_numpy(dtype=np.float64))
        ses.append(g["sell"].to_numpy(dtype=np.float64))
        if (i + 1) % 250 == 0:
            log(f"  fp {kind} day {i+1}/{n_days} elapsed={time.time()-t0:.1f}s")
    h = np.concatenate(hs) if hs else np.zeros(0, dtype=np.int64)
    b = np.concatenate(bs) if bs else np.zeros(0, dtype=np.int64)
    bu = np.concatenate(bus) if bus else np.zeros(0, dtype=np.float64)
    se = np.concatenate(ses) if ses else np.zeros(0, dtype=np.float64)
    order = np.lexsort((b, h))
    h, b, bu, se = h[order], b[order], bu[order], se[order]
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp.npz")
    np.savez_compressed(tmp, h=h.astype(np.int32), bucket=b.astype(np.int32),
                        buy=bu, sell=se, n_hours=np.int64(n_hours),
                        n_days=np.int64(n_days))
    os.replace(tmp, path)
    log(f"fp cache built: {kind} rows={len(h)} elapsed={time.time()-t0:.1f}s")
    return {"h": h, "bucket": b, "buy": bu, "sell": se}


# ------------------------------------------------------- families per series
def day_dates_for(kind):
    if kind == "perp":
        return pd.date_range("2020-01-01", periods=2544, freq="D")
    return pd.date_range("2017-08-17", periods=867, freq="D")


def build_families(t, z, fp, day_dates):
    pc = np.asarray(z["pc"], dtype=float)
    hi = np.asarray(z["hi"], dtype=float)
    lo = np.asarray(z["lo"], dtype=float)
    d = fc.daily_range_vol(pc)
    stats = fc.hourly_footprint_stats(
        t, fp["h"], fp["bucket"], fp["buy"], fp["sell"], hi, lo)
    monthly = fc.monthly_value_areas(day_dates, fp["h"], fp["bucket"],
                                     fp["buy"], fp["sell"])
    T = np.asarray(z["T"], dtype=float)
    delta = T[:, :4].sum(axis=1) - T[:, 4:].sum(axis=1)
    lev = np.asarray(z["lev"], dtype=float)
    fams = {
        "A": fc.build_family_a(t, pc, d, stats["volume"].to_numpy(),
                               stats["price_volume"].to_numpy()),
        "B": fc.build_family_b(t, pc, hi, lo, d, lev, monthly),
        "C": fc.build_family_c(t, pc, hi, lo),
        "D": fc.build_family_d(t, pc, delta),
        "E": fc.build_family_e(t, stats),
        "F": fc.build_family_f(t, pc, hi, lo, lev),
    }
    fams["H"] = pd.concat([fams[k] for k in "ABCDEF"], axis=1)[
        list(fc.H_COLUMNS)]
    return fams, {"stats": stats, "monthly": monthly, "d": d, "delta": delta}


def load_or_build_feature_cache(kind, t, z, fp):
    path = FEAT_PERP if kind == "perp" else FEAT_SPOT
    if path.exists():
        try:
            df = pd.read_parquet(path)
            if (len(df) == len(t) and list(df.columns) == fc.H_COLUMNS
                    and df.index.equals(pd.DatetimeIndex(t))):
                log(f"features cache loaded: {kind} shape={df.shape}")
                out = {}
                for fam in "ABCDEF":
                    cols = FAMILY_ADDED[fam]
                    out[fam] = df[cols].copy()
                out["H"] = df[list(fc.H_COLUMNS)].copy()
                return out
        except Exception as exc:
            log(f"features cache invalid ({kind}): {exc!r}; rebuilding")
    t0 = time.time()
    fams, derived = build_families(t, z, fp, day_dates_for(kind))
    full = pd.concat([fams[k] for k in "ABCDEF"], axis=1)[
        list(fc.H_COLUMNS)].astype("float32")
    if kind == "perp":
        MEM["derived_p"] = derived
    else:
        MEM["derived_s"] = derived
    # cache the float32 matrix used by the models (proof stage runs separately)
    out = {}
    for fam in "ABCDEF":
        out[fam] = fams[fam]
    out["H"] = fams["H"]
    log(f"families built: {kind} shape={full.shape} "
        f"elapsed={time.time()-t0:.1f}s")
    return out, full


def save_feature_cache(full, path):
    atomic_write_parquet(full.astype("float32"), path)


def log_event(payload, completed=None, expected=None):
    if completed is not None and expected is not None:
        uc.assert_no_early_p_value(completed, expected, payload)
    log(json.dumps(clean(payload)))


# --------------------------------------------------------------- proofs
def _perturb(z, fp, cut, cut_day):
    z2 = {k: np.array(v, copy=True) for k, v in z.items()}
    z2["pc"][cut:] = z2["pc"][cut:] * 1.37
    z2["hi"][cut:] = z2["hi"][cut:] * 1.9 + 7.0
    z2["lo"][cut:] = z2["lo"][cut:] * 0.3
    z2["T"][cut:] = z2["T"][cut:] * -3.0 + 5.0
    z2["ext"][cut:] = z2["ext"][cut:] * 2.0 + 1.0
    z2["o5"][cut:] = z2["o5"][cut:] * 0.5
    nd = len(z2["lev"])
    z2["lev"][cut_day:] = 777.0
    z2["lev"][cut_day:, 2] = 100.0 + np.arange(nd - cut_day) * 3.0
    z2["wk"][cut_day:] = 555.0
    fp2 = {"h": fp["h"].copy(), "bucket": fp["bucket"].copy(),
           "buy": fp["buy"].copy(), "sell": fp["sell"].copy()}
    mask = fp2["h"] >= cut
    fp2["bucket"][mask] += 20
    fp2["buy"][mask] = fp2["buy"][mask] * 7.0 + 3.0
    fp2["sell"][mask] = fp2["sell"][mask] * 0.2 + 11.0
    return z2, fp2


def _naive_monthly(fp, day_dates, n_days):
    acc = {}
    h = fp["h"]
    day = h // 24
    yrs = day_dates.year.to_numpy()
    mos = day_dates.month.to_numpy()
    b = fp["bucket"]
    v = fp["buy"] + fp["sell"]
    valid = (day >= 0) & (day < n_days)
    key = yrs[np.minimum(day, n_days - 1)] * 100 + mos[
        np.minimum(day, n_days - 1)]
    for i in np.flatnonzero(valid):
        k = int(key[i])
        d = acc.setdefault(k, {})
        bb = int(b[i])
        d[bb] = d.get(bb, 0.0) + float(v[i])
    out = {}
    for k, dd in acc.items():
        s = pd.Series({bb: val for bb, val in dd.items()},
                      dtype=float).sort_index()
        out[(k // 100, k % 100)] = tuple(
            float(x) for x in uc.value_area(s))
    return out


def _naive_stack_count(buckets, buys, sells):
    def runs(side):
        cnt = 0
        run = 0
        prev = None
        for bb in buckets:
            if side == "buy":
                flag = buys[bb] > 0 and buys[bb] >= 3 * sells.get(bb - 10, 0.0)
            else:
                flag = sells[bb] > 0 and sells[bb] >= 3 * buys.get(bb + 10, 0.0)
            if flag:
                run = run + 1 if (prev is not None and bb == prev + 10) else 1
            else:
                run = 0
            prev = bb
            if run == 3:
                cnt += 1
        return cnt
    return runs("buy") - runs("sell")


def brute_checks(kind, t, z, fp, fams, derived, seed=20261226):
    rng = np.random.default_rng(seed + (0 if kind == "perp" else 1))
    n = len(t)
    pc = np.asarray(z["pc"], dtype=float)
    hi = np.asarray(z["hi"], dtype=float)
    lo = np.asarray(z["lo"], dtype=float)
    d = derived["d"]
    delta = derived["delta"]
    stats = derived["stats"]
    lev = np.asarray(z["lev"], dtype=float)
    day_dates = day_dates_for(kind)
    n_days = len(day_dates)
    out = {}
    # ---- A naive window vwap at random rows
    rows_a = rng.integers(2200, n, size=8)
    hour_has_fp = np.bincount(fp["h"], minlength=n) > 0
    maxdiff = 0.0
    ok = True
    for i in rows_a:
        for w, lab in ((168, "7"), (720, "30"), (2160, "90")):
            if i < w:
                continue
            sel = (fp["h"] >= i - w + 1) & (fp["h"] <= i)
            vol = float((fp["buy"][sel] + fp["sell"][sel]).sum())
            pv = float((((fp["bucket"][sel] + 5.0) *
                         (fp["buy"][sel] + fp["sell"][sel])).sum()))
            window_ok = bool(hour_has_fp[i - w + 1:i + 1].all())
            if (not window_ok) or vol <= 0:
                exp = np.nan
            else:
                vwap = pv / vol
                exp = float(np.clip((pc[i] - vwap) / d[i], -8, 8))
            got = float(fams["A"][f"A_dist_{lab}"].iloc[i])
            if np.isnan(exp):
                if not np.isnan(got):
                    ok = False
            elif not (np.isfinite(got) and abs(exp - got) <= 1e-9):
                ok = False
                maxdiff = max(maxdiff, abs(exp - got) if np.isfinite(got) else 9e9)
            if i >= w + 24:
                selp = (fp["h"] >= i - 24 - w + 1) & (fp["h"] <= i - 24)
                volp = float((fp["buy"][selp] + fp["sell"][selp]).sum())
                pvp = float((((fp["bucket"][selp] + 5.0) *
                              (fp["buy"][selp] + fp["sell"][selp])).sum()))
                prev_ok = bool(hour_has_fp[i - 24 - w + 1:i - 24 + 1].all())
                if (not window_ok) or (not prev_ok) or vol <= 0 or volp <= 0:
                    expc = np.nan
                else:
                    expc = float(np.clip((pv / vol - pvp / volp) / d[i],
                                         -8, 8))
                gotc = float(fams["A"][f"A_chg24_{lab}"].iloc[i])
                if np.isnan(expc):
                    if not np.isnan(gotc):
                        ok = False
                elif not (np.isfinite(gotc) and abs(expc - gotc) <= 1e-9):
                    ok = False
    out["A"] = {"rows": int(len(rows_a)), "max_abs_diff": float(maxdiff),
                "ok": bool(ok)}
    # ---- B naive monthly + naked level scan
    naive_monthly = _naive_monthly(fp, day_dates, n_days)
    b_raw = fc.family_b_raw(t, pc, hi, lo, d, lev, derived["monthly"])
    # compare monthly dicts
    mon_ok = set(naive_monthly.keys()) == set(derived["monthly"].keys())
    mon_diff = 0.0
    for k in naive_monthly:
        if k not in derived["monthly"]:
            mon_ok = False
            continue
        a = np.asarray(naive_monthly[k], float)
        b = np.asarray(derived["monthly"][k], float)
        if not np.array_equal(np.isnan(a), np.isnan(b)):
            mon_ok = False
        else:
            diff = float(np.nanmax(np.abs(a - b))) if np.isfinite(a).any() else 0.0
            mon_diff = max(mon_diff, diff)
            if diff > 1e-9:
                mon_ok = False
    rows_b = rng.integers(100, n, size=8)
    ok_b = bool(mon_ok)
    maxdiff_b = mon_diff
    vpoc = lev[:, 2]
    for i in rows_b:
        D = int(i // 24)
        levels = []
        for Dp in range(max(0, D - 90), D):
            v = vpoc[Dp]
            if not np.isfinite(v):
                continue
            seg = slice(24 * (Dp + 1), i + 1)
            touch = np.any((lo[seg] <= v) & (v <= hi[seg]))
            if not touch:
                levels.append(v)
        above = [v for v in levels if v > pc[i]]
        below = [v for v in levels if v < pc[i]]
        exp_ab = (float(np.clip((min(above) - pc[i]) / d[i], -8, 8))
                  if above else np.nan)
        exp_be = (float(np.clip((pc[i] - max(below)) / d[i], -8, 8))
                  if below else np.nan)
        cnt = (sum(1 for v in levels if 0 < v - pc[i] <= 5 * d[i])
               - sum(1 for v in levels if 0 < pc[i] - v <= 5 * d[i]))
        for got, exp, nm in (
            (b_raw["B_near_above"].iloc[i], exp_ab, "na"),
            (b_raw["B_near_below"].iloc[i], exp_be, "nb"),
            (b_raw["B_count5d_raw"].iloc[i], float(cnt), "cnt")):
            got = float(got)
            if np.isnan(exp):
                if not np.isnan(got):
                    ok_b = False
            elif not (np.isfinite(got) and abs(got - exp) <= 1e-9):
                ok_b = False
                maxdiff_b = max(maxdiff_b, abs(got - exp) if np.isfinite(got) else 9e9)
    out["B"] = {"rows": int(len(rows_b)), "monthly_keys": len(naive_monthly),
                "monthly_max_abs_diff": float(mon_diff),
                "max_abs_diff": float(maxdiff_b), "ok": bool(ok_b)}
    # ---- C naive break counts
    rows_c = rng.integers(200, n, size=8)
    c_raw = fc.family_c_raw(t, pc, hi, lo)
    pdh, pdl, pwh, pwl = fc.previous_day_week_levels(t, hi, lo)
    ok_c = True
    for i in rows_c:
        for w in (24, 72, 168):
            if i < w - 1:
                continue
            s = sw = 0.0
            for j in range(i - w + 1, i + 1):
                if np.isfinite(pdh[j]) and hi[j] > pdh[j] and pc[j] < pdh[j]:
                    s += 1
                if np.isfinite(pdl[j]) and lo[j] < pdl[j] and pc[j] > pdl[j]:
                    s -= 1
                if np.isfinite(pwh[j]) and hi[j] > pwh[j] and pc[j] < pwh[j]:
                    sw += 1
                if np.isfinite(pwl[j]) and lo[j] < pwl[j] and pc[j] > pwl[j]:
                    sw -= 1
            if not np.isclose(c_raw[f"C_day_{w}"].iloc[i], s, atol=1e-9):
                ok_c = False
            if not np.isclose(c_raw[f"C_week_{w}"].iloc[i], sw, atol=1e-9):
                ok_c = False
    out["C"] = {"rows": int(len(rows_c)), "ok": bool(ok_c)}
    # ---- D naive range positions
    rows_d = rng.integers(800, n, size=8)
    cd = np.cumsum(delta)
    ok_d = True
    for i in rows_d:
        for w in (7, 14, 30):
            win = w * 24
            seg_p = pc[i - win + 1:i + 1]
            seg_c = cd[i - win + 1:i + 1]
            rp = seg_p.max() - seg_p.min()
            rc = seg_c.max() - seg_c.min()
            exp = ((pc[i] - seg_p.min()) / rp
                   - (cd[i] - seg_c.min()) / rc) if (rp > 0 and rc > 0) else np.nan
            got = float(fams["D"][f"D_pd_{w}"].iloc[i])
            if np.isnan(exp):
                if not np.isnan(got):
                    ok_d = False
            elif not np.isclose(got, exp, atol=1e-12):
                ok_d = False
    out["D"] = {"rows": int(len(rows_d)), "ok": bool(ok_d)}
    # ---- E naive per-hour footprint stats + rolling sums
    rows_e = rng.integers(1000, n, size=8)
    ok_e = True
    fp_dir = (DATA_DIR / "footprint_1m" if kind == "perp"
              else DATA_DIR / "spot_footprint_1m")
    first_day = pd.Timestamp("2020-01-01") if kind == "perp" else \
        pd.Timestamp("2017-08-17")
    e_raw = fc.family_e_raw(t, stats)
    for i in rows_e:
        D = int(i // 24)
        hour_start = (first_day + pd.Timedelta(days=D)
                      + pd.Timedelta(hours=int(i % 24)))
        p = fp_dir / f"{(first_day + pd.Timedelta(days=D)).strftime('%Y-%m-%d')}.fp.parquet"
        df = pd.read_parquet(p, columns=["minute_ms", "bucket", "buy", "sell"])
        hs = _day_ms(hour_start)
        df = df[(df["minute_ms"] >= hs) & (df["minute_ms"] < hs + 3600000)]
        ok_hour = True
        if len(df):
            g = df.groupby("bucket")[["buy", "sell"]].sum().sort_index()
            buckets = [int(x) for x in g.index]
            buys = {int(k): float(v) for k, v in g["buy"].items()}
            sells = {int(k): float(v) for k, v in g["sell"].items()}
            exp_stacks = float(_naive_stack_count(buckets, buys, sells))
            tot = {b: buys[b] + sells[b] for b in buckets}
            poc_b = max(tot, key=lambda b: (tot[b], -b))
            poc_price = poc_b + 5.0
            exp_poc = ((poc_price - lo[i]) / (hi[i] - lo[i])
                       if hi[i] > lo[i] else np.nan)
            exp_unf = float(int(buys[buckets[-1]] > sells[buckets[-1]])
                            - int(sells[buckets[0]] > buys[buckets[0]]))
            got = stats.iloc[i]
            if not (np.isclose(got["stacks"], exp_stacks, atol=1e-9)):
                ok_hour = False
            if np.isfinite(exp_poc) and not np.isclose(got["poc_pos"],
                                                       exp_poc, atol=1e-9):
                ok_hour = False
            if not np.isclose(got["unf"], exp_unf, atol=1e-9):
                ok_hour = False
        else:
            if not stats.iloc[i].isna().all():
                ok_hour = False
        if not ok_hour:
            ok_e = False
        # naive rolling sums for E at row i
        for w in (4, 24, 72):
            seg = stats["stacks"].iloc[i - w + 1:i + 1].to_numpy()
            exp = float(seg.sum()) if np.all(np.isfinite(seg)) else np.nan
            got = float(e_raw[f"E_stacks_{w}"].iloc[i])
            if np.isnan(exp):
                if not np.isnan(got):
                    ok_e = False
            elif not np.isclose(got, exp, atol=1e-9):
                ok_e = False
    out["E"] = {"rows": int(len(rows_e)), "ok": bool(ok_e)}
    # ---- F naive daily bars + mapping
    rows_f = rng.integers(31 * 24, n, size=6)
    f_raw = fc.family_f_raw(t, pc, hi, lo, lev)
    ok_f = True
    for i in rows_f:
        D = int(i // 24)
        dh = np.full(D, np.nan)
        dl = np.full(D, np.nan)
        dc = np.full(D, np.nan)
        for d_ in range(D):
            seg_hi = hi[24 * d_:24 * d_ + 24]
            seg_lo = lo[24 * d_:24 * d_ + 24]
            seg_pc = pc[24 * d_:24 * d_ + 24]
            dh[d_] = np.nanmax(seg_hi) if np.isfinite(seg_hi).any() else np.nan
            dl[d_] = np.nanmin(seg_lo) if np.isfinite(seg_lo).any() else np.nan
            dc[d_] = seg_pc[-1]
        pv = np.full(D, np.nan)
        pvh = np.full(D, np.nan)
        if D > 1:
            pv[1:] = lev[:D - 1, 0]
            pvh[1:] = lev[:D - 1, 1]
        dreg = fc.daily_regime_raw(dh, dl, dc, pv, pvh)
        for c in fc.F_COLUMNS:
            exp = float(dreg[c].iloc[D - 1])
            got = float(f_raw[c].iloc[i])
            if np.isnan(exp):
                if not np.isnan(got):
                    ok_f = False
            elif not np.isclose(got, exp, atol=1e-9):
                ok_f = False
    out["F"] = {"rows": int(len(rows_f)), "ok": bool(ok_f)}
    return out


def list_spot_outages():
    dates = [pd.Timestamp("2017-08-17") + pd.Timedelta(days=k)
             for k in range(867)]
    start_min = _day_ms(dates[0]) // 60000
    end_min = _day_ms(dates[-1]) // 60000 + 1440
    nmin = end_min - start_min
    present_kl = np.zeros(nmin, dtype=bool)
    present_fp = np.zeros(nmin, dtype=bool)
    for d in dates:
        tag = d.strftime("%Y-%m-%d")
        kl = pd.read_parquet(DATA_DIR / "spot_klines_1m" / f"{tag}.parquet",
                             columns=["open_time"])
        m = (kl["open_time"].to_numpy(dtype=np.int64) // 60000) - start_min
        present_kl[m[(m >= 0) & (m < nmin)]] = True
        fp = pd.read_parquet(
            DATA_DIR / "spot_footprint_1m" / f"{tag}.fp.parquet",
            columns=["minute_ms"])
        m2 = (fp["minute_ms"].to_numpy(dtype=np.int64) // 60000) - start_min
        present_fp[m2[(m2 >= 0) & (m2 < nmin)]] = True
    first = int(np.flatnonzero(present_kl)[0])
    last = int(np.flatnonzero(present_kl)[-1])

    def runs(mask):
        out = []
        i = 0
        while i < len(mask):
            if mask[i]:
                j = i
                while j < len(mask) and mask[j]:
                    j += 1
                out.append((i, j))
                i = j
            else:
                i += 1
        return out

    def describe(mask, base):
        res = []
        for a, b in runs(mask):
            if b - a > 60:
                res.append({
                    "start_utc": str(pd.Timestamp((base + a) * 60000,
                                                  unit="ms")),
                    "end_utc_exclusive": str(pd.Timestamp((base + b) * 60000,
                                                          unit="ms")),
                    "missing_minutes": int(b - a)})
        return res

    missing_kl = ~present_kl
    missing_fp = ~present_fp
    missing_kl[:first] = False
    missing_fp[:first] = False
    short_kl = [b - a for a, b in runs(missing_kl) if 1 < b - a <= 60]
    short_fp = [b - a for a, b in runs(missing_fp) if 1 < b - a <= 60]
    return {
        "grid_start_utc": str(pd.Timestamp(start_min * 60000, unit="ms")),
        "first_exchange_minute_utc": str(pd.Timestamp(
            (start_min + first) * 60000, unit="ms")),
        "last_exchange_minute_utc": str(pd.Timestamp(
            (start_min + last) * 60000, unit="ms")),
        "grid_minutes": int(nmin),
        "present_klines_minutes": int(present_kl.sum()),
        "present_footprint_minutes": int(present_fp.sum()),
        "pre_listing_missing_minutes": int(first),
        "outages_over_1h_klines": describe(missing_kl, start_min),
        "outages_over_1h_footprint": describe(missing_fp, start_min),
        "short_gaps_2_60min_klines": {
            "count": len(short_kl), "max_minutes": max(short_kl) if short_kl else 0,
            "total_missing_minutes": int(sum(short_kl))},
        "short_gaps_2_60min_footprint": {
            "count": len(short_fp),
            "max_minutes": max(short_fp) if short_fp else 0,
            "total_missing_minutes": int(sum(short_fp))},
    }


def proofs_stage():
    cached = load_json_complete(PROOF_PATH, ("causality", "brute_force",
                                              "outages", "protocol_sha256"))
    if (cached is not None and cached.get("ok") is True
            and cached.get("protocol_sha256") == EXPECTED_HASH):
        log("data proofs cached", PROOF_PATH)
        return cached
    t0 = time.time()
    fams_p = MEM["fams_p64"]
    fams_s = MEM["fams_s64"]
    fp_p, fp_s = MEM["fp_p"], MEM["fp_s"]
    z_p, z_s = MEM["z"], MEM["zs"]
    T, TS = MEM["T"], MEM["TS"]
    # ----- causality: garbage future, every family, both series
    causality = {}
    for kind, t, z, fp, fams_final in (
            ("perp", T, z_p, fp_p, fams_p), ("spot", TS, z_s, fp_s, fams_s)):
        if kind == "perp":
            cut_day = (pd.Timestamp("2024-06-01")
                       - pd.Timestamp("2020-01-01")).days
        else:
            cut_day = (pd.Timestamp("2018-09-01")
                       - pd.Timestamp("2017-08-17")).days
        cut = cut_day * 24
        z2, fp2 = _perturb(z, fp, cut, cut_day)
        fams2, _ = build_families(t, z2, fp2, day_dates_for(kind))
        per = {}
        for fam in ("A", "B", "C", "D", "E", "F", "H"):
            a = fams_final[fam]
            b = fams2[fam]
            av = a.iloc[:cut].to_numpy(dtype=float)
            bv = b.iloc[:cut].to_numpy(dtype=float)
            nan_match = bool(np.array_equal(np.isnan(av), np.isnan(bv)))
            mask = ~np.isnan(av)
            maxdiff = float(np.max(np.abs(av[mask] - bv[mask]))) if mask.any() else 0.0
            changed_after = not np.array_equal(
                np.nan_to_num(a.iloc[cut:].to_numpy(dtype=float)),
                np.nan_to_num(b.iloc[cut:].to_numpy(dtype=float)))
            per[fam] = {
                "rows_compared": int(cut), "nan_mismatch": 0 if nan_match else -1,
                "max_abs_diff": maxdiff,
                "changed_after_cutoff": bool(changed_after),
                "equal": bool(nan_match and maxdiff == 0.0),
            }
        causality[kind] = {
            "cutoff_day_index": int(cut_day), "cutoff_row": int(cut),
            "families": per,
            "all_equal": bool(all(v["equal"] for v in per.values())),
        }
        log(f"causality {kind}: all_equal="
            f"{causality[kind]['all_equal']} "
            f"{ {k: (v['max_abs_diff'], v['equal']) for k, v in per.items()} }")
    # ----- brute force random rows on both series
    brute = {}
    for kind, t, z, fp, fams_final, derived in (
            ("perp", T, z_p, fp_p, fams_p, MEM["derived_p"]),
            ("spot", TS, z_s, fp_s, fams_s, MEM["derived_s"])):
        b = brute_checks(kind, t, z, fp, fams_final, derived)
        brute[kind] = b
        log(f"brute force {kind}: "
            + json.dumps({k: v.get("ok") for k, v in b.items()}))
    # ----- spot outages
    outages = list_spot_outages()
    log("spot outages: over1h klines=",
        len(outages["outages_over_1h_klines"]), "footprint=",
        len(outages["outages_over_1h_footprint"]),
        "short_kl=", outages["short_gaps_2_60min_klines"])
    out = {
        "protocol_sha256": EXPECTED_HASH,
        "generated_utc": utc(),
        "causality": causality,
        "brute_force": brute,
        "outages": outages,
        "ok": bool(
            all(v["all_equal"] for v in causality.values())
            and all(vv.get("ok", False)
                    for b in brute.values() for vv in b.values())),
        "complete": True,
        "elapsed_seconds": time.time() - t0,
    }
    atomic_write_json(PROOF_PATH, out)
    if not out["ok"]:
        raise RuntimeError("data proofs failed: STOP")
    return out


# ----------------------------------------------------------- reproduction
def _base_eval_specs():
    return {
        "A": {"Q": "A_base", "prefix": "base", "start": "2021-01-01",
              "stop": "2024-01-01", "expected": {"annual": 22.7237,
                                                 "sharpe": 1.5158},
              "kind": "perp"},
        "S": {"Q": "S_base", "prefix": "back_base",
              "start": "2018-02-01", "stop": "2019-12-29",
              "expected": {"annual": 20.68, "sharpe": 1.265,
                           "drawdown": 11.32}, "kind": "spot"},
        "B": {"Q": "v1", "prefix": "base_dom", "start": "2024-01-01",
              "stop": "2026-12-15",
              "expected": {"annual": 19.3206, "sharpe": 1.3163,
                           "drawdown": 26.2906}, "kind": "perp"},
    }


def load_base_predictions():
    MEM["Q_Abase"] = pd.read_parquet(V7 / "pred_A_base.parquet")
    MEM["Q_Sbase"] = pd.read_parquet(V9 / "pred" / "pred_back_base.parquet")
    MEM["Q_v1"] = MEM["qv3"]


def _check_repro(observed, expected, tol=0.01):
    for k, v in expected.items():
        if k not in observed:
            raise fc.ReproductionError(f"missing metric {k}")
        diff = abs(float(observed[k]) - float(v))
        if not np.isfinite(diff) or diff > tol:
            raise fc.ReproductionError(
                f"{k}: observed {observed[k]} vs expected {v} "
                f"(diff {diff} > tol {tol})")
    return True


def reproduction_stage():
    cached = load_json_complete(REPRO_PATH, ("A_base", "S_base", "v1_2024_26",
                                              "one_month_base_dom",
                                              "protocol_sha256"))
    if cached is not None and cached.get("protocol_sha256") == EXPECTED_HASH \
            and cached.get("ok") is True:
        log("reproduction cached ok", REPRO_PATH)
        return cached
    t0 = time.time()
    load_base_predictions()
    z_p, z_s, T, TS = MEM["z"], MEM["zs"], MEM["T"], MEM["TS"]
    av_p, av_s = MEM["av_p"], MEM["av_s"]
    rep = {}
    # A base
    sig = signal_multi(MEM["Q_Abase"], "base", fc.HORIZONS, 5)
    res = pl.evaluate_signal(sig, z_p, T, MEM["IDX_A"], MEM["I1_A"],
                             window=1080, cost_bps=COST, offset=1,
                             av_full=av_p)
    met = eval_metrics(res, T)
    exp = {"annual": 22.7237, "sharpe": 1.5158}
    _check_repro(met, exp, tol=0.01)
    rep["A_base"] = {"observed": met, "expected": exp,
                     "abs_diff": {k: abs(met[k] - exp[k]) for k in exp},
                     "tolerance": 0.01, "window": ["2021-01-01", "2024-01-01"],
                     "ok": True}
    log("reproduction A base:", {k: round(met[k], 6) for k in
                                 ("annual", "sharpe", "drawdown")},
        "stag=", met["stagnation_days"], "trades=", met["trades"])
    # S base
    sig_s = signal_multi(MEM["Q_Sbase"], "back_base", fc.HORIZONS, 5)
    res_s = pl.evaluate_signal(sig_s, z_s, TS, MEM["IDX_S"], MEM["I1_S"],
                               window=1080, cost_bps=COST, offset=1,
                               av_full=av_s)
    met_s = eval_metrics(res_s, TS)
    exp_s = {"annual": 20.68, "sharpe": 1.265, "drawdown": 11.32}
    _check_repro(met_s, exp_s, tol=0.01)
    rep["S_base"] = {"observed": met_s, "expected": exp_s,
                     "abs_diff": {k: abs(met_s[k] - exp_s[k]) for k in exp_s},
                     "tolerance": 0.01, "window": ["2018-02-01", "2019-12-29"],
                     "ok": True}
    log("reproduction S base:", {k: round(met_s[k], 6) for k in
                                 ("annual", "sharpe", "drawdown")},
        "stag=", met_s["stagnation_days"], "trades=", met_s["trades"])
    # v1 2024-2026
    sig_b = signal_multi(MEM["Q_v1"], "base_dom", fc.HORIZONS, 5)
    res_b = pl.evaluate_signal(sig_b, z_p, T, MEM["IDX_B"], MEM["I1_B"],
                               window=1080, cost_bps=COST, offset=1,
                               av_full=av_p)
    met_b = eval_metrics(res_b, T)
    exp_b = {"annual": 19.3206, "sharpe": 1.3163, "drawdown": 26.2906}
    _check_repro(met_b, exp_b, tol=0.01)
    if int(met_b["stagnation_days"]) != 564:
        raise RuntimeError(
            f"v1 2024-26 stagnation {met_b['stagnation_days']} != 564: STOP")
    rep["v1_2024_26"] = {"observed": met_b, "expected": exp_b,
                         "expected_stagnation": 564,
                         "abs_diff": {k: abs(met_b[k] - exp_b[k])
                                      for k in exp_b},
                         "tolerance": 0.01,
                         "window": ["2024-01-01", "2026-12-15"], "ok": True}
    log("reproduction v1 2024-26:", {k: round(met_b[k], 6) for k in
                                     ("annual", "sharpe", "drawdown")},
        "stag=", met_b["stagnation_days"], "trades=", met_b["trades"])
    # retrained base_dom month 2024-01 == pred_v3
    Qv3 = MEM["qv3"]
    base_dom = MEM["base_dom"]
    M_bd = base_dom.to_numpy()
    M_bd0 = np.nan_to_num(M_bd)
    m_test = pd.Timestamp("2024-01-01")
    te_m = (T > m_test) & (T <= m_test + pd.offsets.MonthBegin(1))
    diffs = {}
    for h in fc.HORIZONS:
        yv = MEM["Y3"][h].to_numpy()
        ok = MEM["ok3"][h]
        pr = trmod.fit_ridge(M_bd0, yv, T, ok, alpha=5000.0, purge_hours=73,
                             month_starts=[m_test])
        pg = trmod.fit_gbm(M_bd, yv, T, ok, purge_hours=73,
                           month_starts=[m_test], seeds=5, n_jobs=N_JOBS)
        diffs[f"base_dom|{h}|ridge"] = float(np.nanmax(np.abs(
            pr[te_m] - Qv3.loc[te_m, f"base_dom|{h}|ridge"].to_numpy())))
        for s in range(5):
            col = f"base_dom|{h}|gbm{s}"
            diffs[col] = float(np.nanmax(np.abs(
                pg[s][te_m] - Qv3.loc[te_m, col].to_numpy())))
        log(f"  retrained month h={h} done")
    max_diff = max(diffs.values())
    ok_month = bool(np.isfinite(max_diff) and max_diff <= 1e-9
                    and all(np.isfinite(v) for v in diffs.values()))
    rep["one_month_base_dom"] = {
        "month": "2024-01", "max_abs_diff": float(max_diff),
        "tolerance": 1e-9, "per_column": diffs, "ok": ok_month}
    log("reproduction retrained month base_dom 2024-01 max_abs_diff=",
        max_diff, "ok=", ok_month)
    out = {"protocol_sha256": EXPECTED_HASH, "generated_utc": utc(),
           **rep, "ok": bool(ok_month), "complete": True,
           "elapsed_seconds": time.time() - t0}
    atomic_write_json(REPRO_PATH, out)
    if not out["ok"]:
        raise RuntimeError("reproduction failed: STOP")
    return out


# --------------------------------------------------------------- models
def signal_multi(Q, prefix, horizons=fc.HORIZONS, seeds=5):
    def N(x):
        return x / x.rolling(1440, min_periods=168).std()
    out = []
    for h in horizons:
        out.append(N(Q[f"{prefix}|{h}|ridge"]).to_numpy())
        if int(seeds) == 5:
            cols = [f"{prefix}|{h}|gbm{s}" for s in range(5)]
            out.append(N(Q[cols].mean(axis=1)).to_numpy())
        else:
            out.append(N(Q[f"{prefix}|{h}|gbm0"]).to_numpy())
    return np.mean(out, axis=0)


def eval_metrics(res, t):
    x = res["pnl"]
    met = fc.summary_for(res["position"], res["R"], res["fu"],
                         t[np.asarray(res["idx"])])
    a, s, d = ev.stats(x)
    met["annual"] = float(a)
    met["sharpe"] = float(s)
    met["drawdown"] = float(d)
    return met


def evaluate_run(Q, prefix, z, t, idx, i1, av, horizons=fc.HORIZONS, seeds=5):
    sig = signal_multi(Q, prefix, horizons, seeds)
    res = pl.evaluate_signal(sig, z, t, idx, i1, window=1080, cost_bps=COST,
                             offset=1, av_full=av)
    return res, eval_metrics(res, t)


def evaluate_position(pos, res_base, t):
    x = ev.pnl_series(np.asarray(pos, dtype=float), res_base["R"],
                      res_base["fu"], cost_bps=COST)
    res = {"idx": res_base["idx"], "nx": res_base["nx"], "position":
           np.asarray(pos, dtype=float), "R": res_base["R"],
           "fu": res_base["fu"], "pnl": x}
    return res, eval_metrics(res, t)


def expected_cols(prefix, horizons, seeds):
    cols = []
    for h in horizons:
        cols.append(f"{prefix}|{h}|ridge")
        for s in range(int(seeds)):
            cols.append(f"{prefix}|{h}|gbm{s}")
    return cols


def load_cached_pred(name, prefix, horizons, seeds, index):
    path = PRED_DIR / f"pred_{name}.parquet"
    if not path.exists():
        return None
    try:
        Q = pd.read_parquet(path)
    except Exception:
        return None
    cols = expected_cols(prefix, horizons, seeds)
    if len(Q) != len(index) or any(c not in Q.columns for c in cols):
        return None
    try:
        if not Q.index.equals(pd.DatetimeIndex(index)):
            return None
    except Exception:
        return None
    return Q


def fit_or_load_schedule(run_key, prefix, X, t, Y, ok_by_h, purge_by_h, months,
                         seeds, horizons, index, use_cache=True,
                         save_cache=True):
    if use_cache:
        cached = load_cached_pred(run_key, prefix, horizons, seeds, index)
        if cached is not None:
            log(f"run {run_key}: cached predictions")
            return cached
    t0 = time.time()
    M = X.to_numpy()
    M0 = np.nan_to_num(M)
    log(f"run {run_key}: training X={getattr(X, 'shape', None)} "
        f"horizons={list(horizons)} seeds={int(seeds)}")
    out = {}
    for h in horizons:
        yv = Y[h].to_numpy()
        ok = ok_by_h[h]
        purge = int(purge_by_h[h])
        ridge = trmod.fit_ridge(M0, yv, t, ok, alpha=5000.0,
                                purge_hours=purge, month_starts=months)
        log(f"  run {run_key} h={h} ridge done elapsed={time.time()-t0:.1f}s")
        gbms = trmod.fit_gbm(M, yv, t, ok, purge_hours=purge,
                             month_starts=months, seeds=int(seeds),
                             n_jobs=N_JOBS)
        out[f"{prefix}|{h}|ridge"] = ridge
        for s in range(int(seeds)):
            out[f"{prefix}|{h}|gbm{s}"] = gbms[s]
        log(f"  run {run_key} h={h} done elapsed={time.time()-t0:.1f}s")
    Q = pd.DataFrame(out, index=t)
    if save_cache:
        atomic_write_parquet(Q, PRED_DIR / f"pred_{run_key}.parquet")
    log(f"run {run_key}: trained{'/saved' if save_cache else ''} "
        f"elapsed={time.time()-t0:.1f}s")
    del M, M0
    gc.collect()
    return Q


def fit_or_load_backcast(run_key, prefix, Xtr, Xsp, Y, ok_by_h, purge_by_h,
                         seeds, horizons, index_spot):
    cached = load_cached_pred(run_key, prefix, horizons, seeds, index_spot)
    if cached is not None:
        log(f"run {run_key}: cached predictions")
        return cached
    from sklearn.linear_model import Ridge
    import lightgbm as lgb
    t0 = time.time()
    Xtr_m = Xtr.to_numpy(dtype=np.float32)
    Xsp_m = Xsp.to_numpy(dtype=np.float32)
    idx_p = np.arange(len(MEM["T"]))
    out = {}
    for h in horizons:
        yv = Y[h].to_numpy()
        ok = ok_by_h[h]
        purge = int(purge_by_h[h])
        trm = (ok & (idx_p % 2 == 0)
               & (MEM["T"] <= BACK_END - pd.Timedelta(hours=purge)))
        if int(trm.sum()) < 1000:
            raise RuntimeError(f"backcast {run_key} h={h} too few rows")
        M0tr = np.nan_to_num(Xtr_m[trm])
        M0pr = np.nan_to_num(Xsp_m)
        ridge = Ridge(alpha=5000.0).fit(M0tr, yv[trm]).predict(M0pr)
        params = dict(trmod.FROZEN_GBM)
        params["n_jobs"] = N_JOBS
        gbms = []
        for sd in range(int(seeds)):
            gbms.append(
                lgb.LGBMRegressor(random_state=sd + 1, **params)
                .fit(Xtr_m[trm], yv[trm]).predict(Xsp_m))
        out[f"{prefix}|{h}|ridge"] = ridge
        for s in range(int(seeds)):
            out[f"{prefix}|{h}|gbm{s}"] = gbms[s]
        log(f"  run {run_key} h={h} rows={int(trm.sum())} "
            f"elapsed={time.time()-t0:.1f}s")
    Q = pd.DataFrame(out, index=index_spot)
    atomic_write_parquet(Q, PRED_DIR / f"pred_{run_key}.parquet")
    log(f"run {run_key}: trained/saved elapsed={time.time()-t0:.1f}s")
    del Xtr_m, Xsp_m
    gc.collect()
    return Q


# ------------------------------------------------------- window feature defs
def window_X(kind, name):
    """Training/inference feature matrices for a candidate on a window."""
    if kind == "A":
        base = MEM["Bp"]
        if name in ("A", "B", "C", "D", "E", "F", "H"):
            return pd.concat([base, MEM["fams_p_final"][name]], axis=1)
        return base
    if kind == "B":
        base = MEM["base_dom"]
        if name in ("A", "B", "C", "D", "E", "F", "H"):
            return pd.concat([base, MEM["fams_p_final"][name]], axis=1)
        return base
    if kind == "S":
        tr = MEM["A_PERP"]
        sp = MEM["A_SPOT"]
        if name in ("A", "B", "C", "D", "E", "F", "H"):
            tr = pd.concat([tr, MEM["fams_p_final"][name]], axis=1)
            sp = pd.concat([sp, MEM["fams_s_final"][name]], axis=1)
        return tr, sp
    raise ValueError(kind)


def run_candidate(kind, name):
    """Train (or reuse) and evaluate a candidate on window A/S/B (5 seeds)."""
    if name == "I":
        return None
    prefix = f"{kind}_{name}"
    if name == "G":
        horizons, seeds = fc.HORIZONS_G, 5
        ok_by_h, purge_by_h, Y = MEM["ok5"], PURGE5, MEM["Y5"]
    else:
        horizons, seeds = fc.HORIZONS, 5
        ok_by_h, purge_by_h, Y = MEM["ok3"], PURGE3, MEM["Y3"]
    if kind == "S":
        tr, sp = window_X("S", name)
        Q = fit_or_load_backcast(prefix, prefix, tr, sp, Y, ok_by_h,
                                 purge_by_h, seeds, horizons, MEM["TS"])
        res, met = evaluate_run(Q, prefix, MEM["zs"], MEM["TS"],
                                MEM["IDX_S"], MEM["I1_S"], MEM["av_s"],
                                horizons, seeds)
        return {"Q": Q, "res": res, "metrics": met}
    months = A_MS if kind == "A" else B_MS
    X = window_X(kind, name)
    Q = fit_or_load_schedule(prefix, prefix, X, MEM["T"], Y, ok_by_h,
                             purge_by_h, months, seeds, horizons, MEM["T"])
    z = MEM["z"]
    if kind == "A":
        res, met = evaluate_run(Q, prefix, z, MEM["T"], MEM["IDX_A"],
                                MEM["I1_A"], MEM["av_p"], horizons, seeds)
    else:
        res, met = evaluate_run(Q, prefix, z, MEM["T"], MEM["IDX_B"],
                                MEM["I1_B"], MEM["av_p"], horizons, seeds)
    return {"Q": Q, "res": res, "metrics": met}


def trend_objects():
    if "trend_p" not in MEM:
        MEM["k4_p"], MEM["trend_pos_p"] = fc.trend_position(
            MEM["z"]["pc"], MEM["T"], MEM["av_p"])
        MEM["k4_s"], MEM["trend_pos_s"] = fc.trend_position(
            MEM["zs"]["pc"], MEM["TS"], MEM["av_s"])
    return MEM["k4_p"], MEM["trend_pos_p"], MEM["k4_s"], MEM["trend_pos_s"]


def eval_I_window(kind, base_res, idx, i1):
    k4_p, tp_p, k4_s, tp_s = trend_objects()
    if kind == "S":
        pos = fc.combine_trend_position(base_res["position"], idx, k4_s, tp_s)
        res, met = evaluate_position(pos, base_res, MEM["TS"])
    else:
        pos = fc.combine_trend_position(base_res["position"], idx, k4_p, tp_p)
        res, met = evaluate_position(pos, base_res, MEM["T"])
    return {"Q": None, "res": res, "metrics": met}


# --------------------------------------------------------------- Step 1
def _base_window_results():
    load_base_predictions()
    z_p, z_s, T, TS = MEM["z"], MEM["zs"], MEM["T"], MEM["TS"]
    sigA = signal_multi(MEM["Q_Abase"], "base", fc.HORIZONS, 5)
    resA = pl.evaluate_signal(sigA, z_p, T, MEM["IDX_A"], MEM["I1_A"],
                              window=1080, cost_bps=COST, offset=1,
                              av_full=MEM["av_p"])
    sigS = signal_multi(MEM["Q_Sbase"], "back_base", fc.HORIZONS, 5)
    resS = pl.evaluate_signal(sigS, z_s, TS, MEM["IDX_S"], MEM["I1_S"],
                              window=1080, cost_bps=COST, offset=1,
                              av_full=MEM["av_s"])
    sigB = signal_multi(MEM["Q_v1"], "base_dom", fc.HORIZONS, 5)
    resB = pl.evaluate_signal(sigB, z_p, T, MEM["IDX_B"], MEM["I1_B"],
                              window=1080, cost_bps=COST, offset=1,
                              av_full=MEM["av_p"])
    MEM["res_base_A"], MEM["res_base_S"], MEM["res_base_B"] = resA, resS, resB
    MEM["met_base_A"] = eval_metrics(resA, T)
    MEM["met_base_S"] = eval_metrics(resS, TS)
    MEM["met_base_B"] = eval_metrics(resB, T)


def _row(met):
    return {"annual": met["annual"], "sharpe": met["sharpe"],
            "drawdown": met["drawdown"],
            "stagnation_days": int(met["stagnation_days"]),
            "trades": int(met["trades"]), "win_rate": met["win_rate"],
            "profit_factor": met["profit_factor"],
            "annual_over_dd": met["annual_over_dd"],
            "total": met["total"], "turnover_per_year": met["turnover_per_year"]}


def step1_stage():
    _base_window_results()
    cached = load_json_complete(STEP1_PATH, ("table", "base", "protocol_sha256"))
    if cached is not None and cached.get("protocol_sha256") == EXPECTED_HASH:
        log("step1 cached", STEP1_PATH)
        MEM["step1"] = cached
        return cached
    T, TS = MEM["T"], MEM["TS"]
    tA_dec = T[MEM["IDX_A"]]
    tS_dec = TS[MEM["IDX_S"]]
    resA0, resS0 = MEM["res_base_A"], MEM["res_base_S"]
    metA0, metS0 = MEM["met_base_A"], MEM["met_base_S"]
    base_combined = fc.combined_stagnation(
        resS0["pnl"], tS_dec, resA0["pnl"], tA_dec)
    table = {}
    full = {}
    for name in fc.CANDIDATES:
        t0 = time.time()
        if name == "I":
            outA = eval_I_window("A", resA0, MEM["IDX_A"], MEM["I1_A"])
            outS = eval_I_window("S", resS0, MEM["IDX_S"], MEM["I1_S"])
        else:
            outA = run_candidate("A", name)
            outS = run_candidate("S", name)
        mA, mS = outA["metrics"], outS["metrics"]
        comb = fc.combined_stagnation(
            outS["res"]["pnl"], tS_dec, outA["res"]["pnl"], tA_dec)
        table[name] = {
            "sharpe_A": mA["sharpe"], "sharpe_S": mS["sharpe"],
            "stag_combined": int(comb)}
        full[name] = {
            "A": _row(mA), "S": _row(mS),
            "gain_A_sharpe": float(mA["sharpe"] - metA0["sharpe"]),
            "gain_S_sharpe": float(mS["sharpe"] - metS0["sharpe"]),
            "stag_combined": int(comb),
            "stag_combined_base": int(base_combined),
            "stag_A": int(mA["stagnation_days"]),
            "stag_S": int(mS["stagnation_days"]),
        }
        log(f"step1 {name}: A annual={mA['annual']:.4f} "
            f"sharpe={mA['sharpe']:.4f} dd={mA['drawdown']:.4f} "
            f"stag={mA['stagnation_days']} | S annual={mS['annual']:.4f} "
            f"sharpe={mS['sharpe']:.4f} dd={mS['drawdown']:.4f} "
            f"stag={mS['stagnation_days']} | combined stag={comb} "
            f"elapsed={time.time()-t0:.1f}s")
        gc.collect()
    base_core = {
        "sharpe_A": metA0["sharpe"], "sharpe_S": metS0["sharpe"],
        "stag_combined": int(base_combined),
        "A": _row(metA0), "S": _row(metS0),
    }
    sel = fc.select_candidate(table, base_core)
    for name in fc.CANDIDATES:
        full[name]["eligible"] = bool(sel["eligible"].get(name, False))
        full[name]["mean_sharpe_gain"] = float(
            sel["mean_sharpe_gain"].get(name, float("nan")))
    payload = {
        "protocol_sha256": EXPECTED_HASH,
        "generated_utc": utc(),
        "base": base_core,
        "table": table,
        "selection_core": sel,
        "candidates": full,
        "complete": True,
    }
    atomic_write_json(STEP1_PATH, payload)
    MEM["step1"] = payload
    log("step1 eligibility:", json.dumps(sel["eligible"]),
        "chosen=", sel["chosen"])
    selection_payload = {
        "chosen": sel["chosen"],
        "eligible": sel["eligible"],
        "mean_sharpe_gain": sel["mean_sharpe_gain"],
        "base": base_core,
        "candidates": full,
        "protocol_sha256": EXPECTED_HASH,
        "windows": {"A": ["2021-01-01", "2024-01-01"],
                    "S": ["2018-02-01", "2019-12-29"]},
    }
    written = fc.write_selection(SELECTION_PATH, selection_payload)
    log("selection written", SELECTION_PATH, "timestamp=",
        written.get("timestamp"), "chosen=", written.get("chosen"))
    return payload


# --------------------------------------------------------------- Step 2
def _fake_path(j):
    return FAKE_DIR / f"fake_{j:03d}.json"


def load_fake(j, shift_days):
    p = _fake_path(j)
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(d, dict) or d.get("complete") is not True:
        return None
    if int(d.get("index", -1)) != int(j):
        return None
    if int(d.get("shift_days", -1)) != int(shift_days):
        return None
    try:
        v = float(d["sharpe"])
    except Exception:
        return None
    if not np.isfinite(v):
        return None
    return d


def save_fake(j, payload):
    out = dict(payload)
    out["index"] = int(j)
    out["complete"] = True
    out["saved_utc"] = utc()
    atomic_write_json(_fake_path(j), out)
    return out


def g4_stage(chosen, shifts):
    """100 circular-shift fakes for G4; p only after all 100 complete."""
    T, z_p, av_p = MEM["T"], MEM["z"], MEM["av_p"]
    idxB, i1B = MEM["IDX_B"], MEM["I1_B"]
    FAKE_DIR.mkdir(parents=True, exist_ok=True)
    info = {"chosen": chosen, "shifts": [int(x) for x in shifts],
            "expected": 100}
    if chosen in ("A", "B", "C", "D", "E", "F", "H"):
        base = MEM["base_dom"]
        added = MEM["fams_p_final"][chosen]
        prefix = f"G4_{chosen}"
        X_real = pd.concat([base, added], axis=1)
        Q_real = fit_or_load_schedule(prefix, prefix, X_real, T, MEM["Y3"],
                                      MEM["ok3"], PURGE3, B_MS, 1,
                                      fc.HORIZONS, T)
        res_real, met_real = evaluate_run(Q_real, prefix, z_p, T, idxB, i1B,
                                          av_p, fc.HORIZONS, 1)
        real_sharpe = float(met_real["sharpe"])
        info["real"] = _row(met_real)
        for j in range(100):
            k = int(shifts[j])
            cached = load_fake(j, k)
            if cached is None:
                t0 = time.time()
                rolled = fc.roll_hourly(added, k)
                X = pd.concat([base, rolled], axis=1)
                Q = fit_or_load_schedule(prefix, prefix, X, T, MEM["Y3"],
                                         MEM["ok3"], PURGE3, B_MS, 1,
                                         fc.HORIZONS, T, use_cache=False,
                                         save_cache=False)
                _, met = evaluate_run(Q, prefix, z_p, T, idxB, i1B, av_p,
                                      fc.HORIZONS, 1)
                cached = save_fake(j, {
                    "shift_days": k, "sharpe": float(met["sharpe"]),
                    "annual": float(met["annual"]),
                    "drawdown": float(met["drawdown"]),
                    "elapsed_seconds": time.time() - t0})
                del X, rolled, Q
                gc.collect()
            log_event({"fake": j + 1, "total": 100, "shift_days": k,
                       "sharpe": float(cached["sharpe"])},
                      completed=j + 1, expected=100)
    elif chosen == "G":
        prefix = "G4_G"
        Q_real = fit_or_load_schedule(prefix, prefix, MEM["base_dom"], T,
                                      MEM["Y5"], MEM["ok5"], PURGE5, B_MS,
                                      1, fc.HORIZONS_G, T)
        res_real, met_real = evaluate_run(Q_real, prefix, z_p, T, idxB, i1B,
                                          av_p, fc.HORIZONS_G, 1)
        real_sharpe = float(met_real["sharpe"])
        info["real"] = _row(met_real)
        long_cols = [f"{prefix}|{h}|{m}" for h in (168, 336)
                     for m in ("ridge", "gbm0")]
        for j in range(100):
            k = int(shifts[j])
            cached = load_fake(j, k)
            if cached is None:
                t0 = time.time()
                Qs = Q_real.copy()
                Qs[long_cols] = fc.roll_hourly(
                    Q_real[long_cols], k).to_numpy()
                res, met = evaluate_run(Qs, prefix, z_p, T, idxB, i1B, av_p,
                                        fc.HORIZONS_G, 1)
                cached = save_fake(j, {
                    "shift_days": k, "sharpe": float(met["sharpe"]),
                    "annual": float(met["annual"]),
                    "drawdown": float(met["drawdown"]),
                    "elapsed_seconds": time.time() - t0})
            log_event({"fake": j + 1, "total": 100, "shift_days": k,
                       "sharpe": float(cached["sharpe"])},
                      completed=j + 1, expected=100)
    elif chosen == "I":
        k4_p, tp_p, _, _ = trend_objects()
        resB = MEM["res_base_B"]
        pos_real = fc.combine_trend_position(resB["position"], idxB, k4_p,
                                             tp_p)
        res_real, met_real = evaluate_position(pos_real, resB, T)
        real_sharpe = float(met_real["sharpe"])
        info["real"] = _row(met_real)
        for j in range(100):
            k = int(shifts[j])
            cached = load_fake(j, k)
            if cached is None:
                t0 = time.time()
                rolled = fc.roll_decisions(tp_p, k)
                pos = fc.combine_trend_position(resB["position"], idxB,
                                                k4_p, rolled)
                _, met = evaluate_position(pos, resB, T)
                cached = save_fake(j, {
                    "shift_days": k, "sharpe": float(met["sharpe"]),
                    "annual": float(met["annual"]),
                    "drawdown": float(met["drawdown"]),
                    "elapsed_seconds": time.time() - t0})
            log_event({"fake": j + 1, "total": 100, "shift_days": k,
                       "sharpe": float(cached["sharpe"])},
                      completed=j + 1, expected=100)
    else:
        raise ValueError(f"unknown chosen candidate: {chosen}")
    complete = [load_fake(j, int(shifts[j])) is not None for j in range(100)]
    n_done = int(sum(complete))
    info["fakes_complete"] = n_done
    if n_done != 100:
        raise RuntimeError(f"fakes incomplete: {n_done}/100")
    fakes = [load_fake(j, int(shifts[j])) for j in range(100)]
    fsharpes = np.array([float(f["sharpe"]) for f in fakes], dtype=float)
    p = fc.g4_p_value(real_sharpe, fsharpes, expected=100)
    info.update({
        "real_sharpe": real_sharpe,
        "fakes_sharpe_mean": float(np.mean(fsharpes)),
        "fakes_sharpe_std": float(np.std(fsharpes)),
        "fakes_sharpe_max": float(np.max(fsharpes)),
        "fakes_sharpe_min": float(np.min(fsharpes)),
        "n_fakes_ge_real": int(np.sum(fsharpes >= real_sharpe)),
        "p_value": float(p),
        "p_pass": bool(fc.gate_g4(p)),
    })
    log(f"G4 all 100 fakes complete: real_sharpe={real_sharpe:.5f} "
        f"p={p:.6f} pass={info['p_pass']} "
        f"n_ge={info['n_fakes_ge_real']}")
    return info


def descriptive_b_table():
    """2024-2026 table: v1 + nine candidates on the B schedule (5 seeds)."""
    cached = load_json_complete(OUT / "descriptive_b.json",
                                ("table", "protocol_sha256"))
    if cached is not None and cached.get("protocol_sha256") == EXPECTED_HASH:
        log("descriptive B table cached")
        return cached
    load_base_predictions()
    _base_window_results()
    T = MEM["T"]
    resB0 = MEM["res_base_B"]
    met0 = MEM["met_base_B"]
    rows = {"frozen_v1": _row(met0)}
    for name in fc.CANDIDATES:
        t0 = time.time()
        if name == "I":
            out = eval_I_window("B", resB0, MEM["IDX_B"], MEM["I1_B"])
        else:
            out = run_candidate("B", name)
        rows[name] = _row(out["metrics"])
        log(f"descriptive B {name}: annual={out['metrics']['annual']:.4f} "
            f"sharpe={out['metrics']['sharpe']:.4f} "
            f"dd={out['metrics']['drawdown']:.4f} "
            f"stag={out['metrics']['stagnation_days']} "
            f"elapsed={time.time()-t0:.1f}s")
        gc.collect()
    out = {"protocol_sha256": EXPECTED_HASH, "generated_utc": utc(),
           "window": ["2024-01-01", "2026-12-15"],
           "frozen_v1": _row(met0), "candidates": rows,
           "complete": True}
    atomic_write_json(OUT / "descriptive_b.json", out)
    return out


def step2_stage():
    selection = fc.load_selection_checked(SELECTION_PATH)
    chosen = selection.get("chosen")
    log("step2 start; selection chosen=", chosen, "ts=",
        selection.get("timestamp"))
    cached = load_json_complete(STEP2_PATH, ("chosen", "verdict",
                                             "protocol_sha256",
                                             "descriptive_table"))
    if cached is not None and cached.get("protocol_sha256") == EXPECTED_HASH \
            and cached.get("chosen") == chosen:
        log("step2 cached", STEP2_PATH, "verdict=", cached.get("verdict"))
        MEM["step2"] = cached
        return cached
    _base_window_results()
    T = MEM["T"]
    idxB = MEM["IDX_B"]
    tB = T[idxB]
    resB0 = MEM["res_base_B"]
    met0 = MEM["met_base_B"]
    payload = {"protocol_sha256": EXPECTED_HASH, "generated_utc": utc(),
               "chosen": chosen, "selection_timestamp":
               selection.get("timestamp")}
    if chosen is not None:
        if chosen == "I":
            out = eval_I_window("B", resB0, idxB, MEM["I1_B"])
        else:
            out = run_candidate("B", chosen)
        metc = out["metrics"]
        resc = out["res"]
        xc = resc["pnl"]
        xb = resB0["pnl"]
        posc = resc["position"]
        posb = resB0["position"]
        c_after5 = fc.annual_after_removing_5(xc, posc)
        b_after5 = fc.annual_after_removing_5(xb, posb)
        half1 = (tB >= pd.Timestamp("2024-01-01")) & (
            tB < pd.Timestamp("2025-07-01"))
        half2 = (tB >= pd.Timestamp("2025-07-01")) & (
            tB < pd.Timestamp("2026-12-15"))
        halves = {}
        for tag, mask in (("h1_2024_01_2025_06", half1),
                          ("h2_2025_07_2026_12", half2)):
            ca, cs, cd = ev.stats(xc[mask])
            ba, bs, bd = ev.stats(xb[mask])
            halves[tag] = {
                "cand_annual": float(ca), "cand_sharpe": float(cs),
                "base_annual": float(ba), "base_sharpe": float(bs),
                "n_decisions": int(mask.sum()),
                "pass": bool(fc.gate_g6(cs, bs, ca, ba)),
            }
        g1 = fc.gate_g1(metc["sharpe"], met0["sharpe"], metc["annual"],
                        met0["annual"])
        g2 = fc.gate_g2(metc["drawdown"], met0["drawdown"])
        g3 = fc.gate_g3(metc["stagnation_days"], met0["stagnation_days"])
        g5 = fc.gate_g5(c_after5, b_after5)
        g6 = bool(halves["h1_2024_01_2025_06"]["pass"]
                  and halves["h2_2025_07_2026_12"]["pass"])
        shifts = fc.shifts_100()
        g4info = g4_stage(chosen, shifts)
        g4 = bool(g4info["p_pass"])
        gates = {"G1": bool(g1), "G2": bool(g2), "G3": bool(g3),
                 "G4": bool(g4), "G5": bool(g5), "G6": bool(g6)}
        verdict = fc.verdict_v13(chosen, gates)
        payload.update({
            "gates": gates,
            "verdict": verdict,
            "candidate_metrics": _row(metc),
            "base_metrics": _row(met0),
            "gate_details": {
                "G1": {"cand_sharpe": metc["sharpe"],
                       "base_sharpe": met0["sharpe"],
                       "sharpe_diff": metc["sharpe"] - met0["sharpe"],
                       "cand_annual": metc["annual"],
                       "base_annual": met0["annual"],
                       "rule": "sharpe >= base+0.10 and annual >= base",
                       "pass": bool(g1)},
                "G2": {"cand_drawdown": metc["drawdown"],
                       "base_drawdown": met0["drawdown"],
                       "rule": "drawdown <= base", "pass": bool(g2)},
                "G3": {"cand_stagnation": int(metc["stagnation_days"]),
                       "base_stagnation": int(met0["stagnation_days"]),
                       "ratio": float(metc["stagnation_days"])
                       / float(met0["stagnation_days"]),
                       "rule": "stagnation <= 0.90 * base",
                       "pass": bool(g3)},
                "G4": g4info,
                "G5": {"cand_after5_annual": c_after5,
                       "base_after5_annual": b_after5,
                       "rule": "after removing 5 best episodes of each, "
                               "candidate annual > base annual",
                       "pass": bool(g5)},
                "G6": {"halves": halves,
                       "rule": "each half: cand sharpe > base and "
                               "cand annual >= base", "pass": bool(g6)},
            },
        })
        log("STEP2 gates:", json.dumps(gates), "verdict=", verdict)
    else:
        payload.update({"gates": None, "gate_details": None,
                        "verdict": "NO IMPROVEMENT",
                        "candidate_metrics": None,
                        "base_metrics": _row(met0),
                        "note": "no eligible candidate: Step 2 gates and "
                                "fakes skipped; 2024-2026 table descriptive "
                                "only"})
    desc = descriptive_b_table()
    payload["descriptive_table"] = desc
    payload["complete"] = True
    atomic_write_json(STEP2_PATH, payload)
    MEM["step2"] = payload
    return payload


# --------------------------------------------------------------- tables
def write_tables(results):
    lines = []
    s1 = results["step1"]
    lines.append("## A and S table (Step 1) - base + nine candidates")
    lines.append("")
    lines.append("| Cand | A annual % | A Sharpe | A DD % | A stagn d | A trades "
                 "| A PF | S annual % | S Sharpe | S DD % | S stagn d | "
                 "S trades | S PF | comb stag | mean Sharpe gain | eligible |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    def _pf(v):
        return "n/a" if v is None else f"{v:.3f}"
    b = s1["base"]
    lines.append(
        f"| base | {b['A']['annual']:.4f} | {b['A']['sharpe']:.4f} | "
        f"{b['A']['drawdown']:.4f} | {b['A']['stagnation_days']} | "
        f"{b['A']['trades']} | {_pf(b['A']['profit_factor'])} | "
        f"{b['S']['annual']:.4f} | {b['S']['sharpe']:.4f} | "
        f"{b['S']['drawdown']:.4f} | {b['S']['stagnation_days']} | "
        f"{b['S']['trades']} | {_pf(b['S']['profit_factor'])} | "
        f"{b['stag_combined']} | - | - |")
    for name in fc.CANDIDATES:
        c = s1["candidates"][name]
        lines.append(
            f"| {name} | {c['A']['annual']:.4f} | {c['A']['sharpe']:.4f} | "
            f"{c['A']['drawdown']:.4f} | {c['A']['stagnation_days']} | "
            f"{c['A']['trades']} | {_pf(c['A']['profit_factor'])} | "
            f"{c['S']['annual']:.4f} | {c['S']['sharpe']:.4f} | "
            f"{c['S']['drawdown']:.4f} | {c['S']['stagnation_days']} | "
            f"{c['S']['trades']} | {_pf(c['S']['profit_factor'])} | "
            f"{c['stag_combined']} | {c['mean_sharpe_gain']:.4f} | "
            f"{c['eligible']} |")
    lines.append("")
    lines.append(f"Selection chosen: **{s1['selection_core']['chosen']}** "
                 f"(selection timestamp {results['selection'].get('timestamp')})")
    lines.append("")
    lines.append("## 2024-2026 table (B window, descriptive + gates model)")
    lines.append("")
    lines.append("| Run | annual % | Sharpe | DD % | stagn d | trades | "
                 "win % | PF |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    desc = results["step2"]["descriptive_table"]
    rows = desc["frozen_v1"]
    lines.append(f"| v1 (frozen) | {rows['annual']:.4f} | {rows['sharpe']:.4f} | "
                 f"{rows['drawdown']:.4f} | {rows['stagnation_days']} | "
                 f"{rows['trades']} | {rows['win_rate']:.2f} | "
                 f"{_pf(rows['profit_factor'])} |")
    for name in fc.CANDIDATES:
        m = desc["candidates"][name]
        lines.append(
            f"| {name} | {m['annual']:.4f} | {m['sharpe']:.4f} | "
            f"{m['drawdown']:.4f} | {m['stagnation_days']} | {m['trades']} | "
            f"{m['win_rate']:.2f} | {_pf(m['profit_factor'])} |")
    lines.append("")
    st2 = results["step2"]
    if st2.get("gates"):
        lines.append("## Step 2 gates")
        lines.append("")
        lines.append("| Gate | Pass | Detail |")
        lines.append("|---|---|---|")
        gd = st2["gate_details"]
        lines.append(f"| G1 | {st2['gates']['G1']} | "
                     f"cand Sharpe {gd['G1']['cand_sharpe']:.4f} vs base "
                     f"{gd['G1']['base_sharpe']:.4f} (diff "
                     f"{gd['G1']['sharpe_diff']:.4f}); annual "
                     f"{gd['G1']['cand_annual']:.4f} vs "
                     f"{gd['G1']['base_annual']:.4f} |")
        lines.append(f"| G2 | {st2['gates']['G2']} | dd "
                     f"{gd['G2']['cand_drawdown']:.4f} vs "
                     f"{gd['G2']['base_drawdown']:.4f} |")
        lines.append(f"| G3 | {st2['gates']['G3']} | "
                     f"stagnation {gd['G3']['cand_stagnation']} vs "
                     f"{gd['G3']['base_stagnation']} "
                     f"(ratio {gd['G3']['ratio']:.4f}) |")
        g4 = gd["G4"]
        lines.append(f"| G4 | {st2['gates']['G4']} | real Sharpe "
                     f"{g4['real_sharpe']:.4f}, p={g4['p_value']:.6f}, "
                     f"{g4['n_fakes_ge_real']}/100 fakes >= real |")
        lines.append(f"| G5 | {st2['gates']['G5']} | after5 annual "
                     f"{gd['G5']['cand_after5_annual']:.4f} vs "
                     f"{gd['G5']['base_after5_annual']:.4f} |")
        h1 = gd["G6"]["halves"]["h1_2024_01_2025_06"]
        h2 = gd["G6"]["halves"]["h2_2025_07_2026_12"]
        lines.append(f"| G6 | {st2['gates']['G6']} | h1 cand "
                     f"{h1['cand_sharpe']:.4f}/{h1['cand_annual']:.4f} vs "
                     f"{h1['base_sharpe']:.4f}/{h1['base_annual']:.4f}; h2 "
                     f"cand {h2['cand_sharpe']:.4f}/{h2['cand_annual']:.4f} "
                     f"vs {h2['base_sharpe']:.4f}/{h2['base_annual']:.4f} |")
        lines.append("")
        lines.append(f"Verdict: **{st2['verdict']}**")
    else:
        lines.append(f"Verdict: **{st2['verdict']}** (no eligible candidate; "
                     "fakes and gates skipped)")
    TABLES_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return lines


def final_stage():
    cached = load_json_complete(RESULTS_PATH, ("protocol_sha256", "reproduction",
                                               "step1", "selection", "step2"))
    if cached is not None and cached.get("protocol_sha256") == EXPECTED_HASH:
        log("results.json cached complete")
        if not TABLES_PATH.exists():
            write_tables(cached)
        return cached
    rep = json.loads(REPRO_PATH.read_text(encoding="utf-8"))
    proofs = json.loads(PROOF_PATH.read_text(encoding="utf-8"))
    step1 = json.loads(STEP1_PATH.read_text(encoding="utf-8"))
    selection = fc.load_selection_checked(SELECTION_PATH)
    step2 = MEM.get("step2") or json.loads(STEP2_PATH.read_text(encoding="utf-8"))
    results = {
        "protocol_sha256": EXPECTED_HASH,
        "generated_utc": utc(),
        "reproduction": rep,
        "data_proofs": proofs,
        "step1": step1,
        "selection": selection,
        "step2": step2,
        "complete": True,
    }
    # tables before final results (tables file is a pure view)
    MEM["results_view"] = results
    write_tables(results)
    atomic_write_json(RESULTS_PATH, results)
    log("results.json and tables.md written")
    return results


# --------------------------------------------------------------- main
def main():
    global LOG_FH
    OUT.mkdir(parents=True, exist_ok=True)
    LOG_FH = open(LOG_PATH, "a", encoding="utf-8")
    try:
        try:
            import faulthandler
            faulthandler.dump_traceback_later(1800, repeat=True,
                                              file=sys.stderr)
        except Exception:
            pass
        log("V13 final sweep study start; output", OUT)
        cached = load_json_complete(RESULTS_PATH, ("protocol_sha256",))
        if cached is not None and cached.get("protocol_sha256") == EXPECTED_HASH:
            log("results.json already complete; nothing to do")
            final_line("DONE")
            return
        check_protocol()
        set_low_priority()
        if DECISIONS_SRC.exists():
            dst = OUT / "DECISIONS.md"
            if not dst.exists() or dst.read_bytes() != DECISIONS_SRC.read_bytes():
                tmp = OUT / ".DECISIONS.md.tmp"
                shutil.copyfile(DECISIONS_SRC, tmp)
                os.replace(tmp, dst)
            log("DECISIONS.md copied to output")
        load_base_data()
        build_or_load_plan()
        # footprint caches + families (float64 for proofs/brute, float32 for fits)
        MEM["fp_p"] = build_or_load_fp("perp")
        MEM["fp_s"] = build_or_load_fp("spot")
        t0 = time.time()
        fams_p64, derived_p = build_families(MEM["T"], MEM["z"], MEM["fp_p"],
                                             day_dates_for("perp"))
        fams_s64, derived_s = build_families(MEM["TS"], MEM["zs"], MEM["fp_s"],
                                             day_dates_for("spot"))
        MEM["derived_p"], MEM["derived_s"] = derived_p, derived_s
        MEM["fams_p64"], MEM["fams_s64"] = fams_p64, fams_s64
        MEM["fams_p_final"] = {k: v.astype("float32")
                                for k, v in fams_p64.items()}
        MEM["fams_s_final"] = {k: v.astype("float32")
                                for k, v in fams_s64.items()}
        save_feature_cache(
            pd.concat([fams_p64[k] for k in "ABCDEF"], axis=1)[
                list(fc.H_COLUMNS)], FEAT_PERP)
        save_feature_cache(
            pd.concat([fams_s64[k] for k in "ABCDEF"], axis=1)[
                list(fc.H_COLUMNS)], FEAT_SPOT)
        log(f"families built/saved both series elapsed={time.time()-t0:.1f}s")
        proofs_stage()
        reproduction_stage()
        step1_stage()
        step2 = step2_stage()
        results = final_stage()
        log("VERDICT:", step2.get("verdict"), "chosen:",
            results["selection"].get("chosen"))
        final_line("DONE")
    except Exception:
        tb = traceback.format_exc()
        log("EXCEPTION:\n" + tb)
        final_line("FAILED")
        raise


if __name__ == "__main__":
    main()
