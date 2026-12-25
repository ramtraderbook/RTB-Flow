"""Run the preregistered V10 maker execution study.

Order enforced in code:
  1. protocol hash check, copy DECISIONS, load read-only data, check minute-5
     opens, reproduce both frozen bases, prove the profit engine with TAKER;
  2. compute the four maker policies on A only, write an atomic timestamped
     selection.json;
  3. load/verify that selection file, then compute B policies, gates, stress
     and descriptives. Nothing from B is computed before selection exists.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import re
import shutil
import sys
import time
from ctypes import wintypes
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import maker_core as mc  # noqa: E402
ev = mc.ev
pl = mc._dc.pl

RESEARCH = Path("D:/RTB-Flow/results/multi_signal")
OUT_DIR = RESEARCH / "maker" / "v10"
SEL_PATH = OUT_DIR / "selection.json"
LOG_PATH = OUT_DIR / "run.log"
RESEARCH_KLINES = Path("D:/RTB-Flow/results/research_data/btcusdt/klines_1m")
FALLBACK_KLINES = Path("D:/RTB-Flow/data/btcusdt/klines_1m")

PROTO = HERE.parent / "reference" / "PROTOCOL_V10_MAKER.md"
SEALED_SHA = RESEARCH / "PROTOCOL_V10_MAKER.sha256"
EXPECTED = {
    "A": dict(annual=21.837, sharpe=1.469, drawdown=15.276),
    "B": dict(annual=19.321, sharpe=1.3163, drawdown=26.291),
}
TOL = 0.01
COST = 6.5

_LOG_FH = None


def _log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {msg}"
    print(line, flush=True)
    if _LOG_FH is not None:
        _LOG_FH.write(line + "\n")
        _LOG_FH.flush()


def set_low_priority():
    try:
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.SetPriorityClass.restype = wintypes.BOOL
        ok = k32.SetPriorityClass(k32.GetCurrentProcess(), 0x4000)  # BELOW_NORMAL
        _log(f"priority below-normal set: {bool(ok)}")
    except Exception as exc:
        _log(f"priority warning (non-Windows fallback): {exc!r}")


def peak_memory_mb():
    try:
        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in (
                    "peak", "working", "qpp", "qp", "qpnp", "qnp",
                    "pagefile", "peak_pagefile")]
        counters = Counters(cb=ctypes.sizeof(Counters))
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.K32GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        k32.K32GetProcessMemoryInfo(
            k32.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
        return round(counters.peak / 2 ** 20, 1)
    except Exception:
        return None


def jsonable(obj):
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [jsonable(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        value = float(obj)
        return value if np.isfinite(value) else None
    if isinstance(obj, float):
        return obj if np.isfinite(obj) else None
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, pd.Timestamp):
        return obj.isoformat()
    return obj


def load_minute_bars(start_date, end_date):
    ndays = (end_date - start_date).days + 1
    base_start = (start_date - date(2020, 1, 1)).days * 1440
    length = ndays * 1440
    opens = np.full(length, np.nan, dtype=float)
    highs = np.full(length, np.nan, dtype=float)
    lows = np.full(length, np.nan, dtype=float)
    loaded_rows = 0
    missing_minutes = 0
    src_research = 0
    src_fallback = 0
    t0 = time.time()
    for k in range(ndays):
        d = start_date + timedelta(days=k)
        ds = d.isoformat()
        p1 = RESEARCH_KLINES / f"{ds}.parquet"
        p2 = FALLBACK_KLINES / f"{ds}.parquet"
        if p1.exists():
            p, src = p1, "research"
        elif p2.exists():
            p, src = p2, "fallback"
        else:
            raise FileNotFoundError(f"no klines_1m file for {ds}")
        if src == "research":
            src_research += 1
        else:
            src_fallback += 1
        x = pd.read_parquet(p, columns=["open_time", "open", "high", "low"])
        ot = x["open_time"].to_numpy(dtype=np.int64)
        base_ms = int(pd.Timestamp(ds, tz="UTC").value // 1_000_000)
        rel = (ot - base_ms) // 60000
        valid = (rel >= 0) & (rel < 1440)
        idx = rel[valid].astype(int)
        o = np.full(1440, np.nan, dtype=float)
        h = np.full(1440, np.nan, dtype=float)
        l = np.full(1440, np.nan, dtype=float)
        o[idx] = x["open"].to_numpy(dtype=float)[valid]
        h[idx] = x["high"].to_numpy(dtype=float)[valid]
        l[idx] = x["low"].to_numpy(dtype=float)[valid]
        off = k * 1440
        opens[off:off + 1440] = o
        highs[off:off + 1440] = h
        lows[off:off + 1440] = l
        loaded_rows += int(valid.sum())
        missing_minutes += 1440 - int(len(np.unique(idx)))
        if k and k % 365 == 0:
            _log(f"  loaded {k}/{ndays} days ({time.time() - t0:.1f}s)")
    bars = mc.MinuteBars(opens, highs, lows, start_minute=base_start)
    info = {
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "days": int(ndays),
        "minutes_allocated": int(length),
        "rows_loaded": int(loaded_rows),
        "missing_minutes": int(missing_minutes),
        "source_days_research": int(src_research),
        "source_days_fallback": int(src_fallback),
        "start_minute": int(base_start),
        "seconds": float(time.time() - t0),
    }
    return bars, info


def check_minute5_opens(bars, z):
    o5 = np.asarray(z["o5"], dtype=float)
    first_minute = bars.start
    last_minute = bars.start + len(bars.open) - 1
    j_lo = int(np.ceil((first_minute - 5) / 60.0))
    j_hi = int(np.floor((last_minute - 5) / 60.0))
    j_lo = max(j_lo, 0)
    j_hi = min(j_hi, len(o5) - 1)
    js = np.arange(j_lo, j_hi + 1, dtype=np.int64)
    mins = 60 * js + 5
    vals = bars.open[mins - bars.start]
    diff = np.abs(vals - o5[js])
    finite = np.isfinite(vals)
    max_diff = float(np.nanmax(diff)) if finite.any() else float("nan")
    mismatch = int(np.sum((~finite) | (diff > 1e-9)))
    info = {
        "rows_checked": int(len(js)),
        "first_row": int(j_lo),
        "last_row": int(j_hi),
        "nonfinite": int(np.sum(~finite)),
        "mismatches": mismatch,
        "max_abs_diff": max_diff,
        "ok": bool(mismatch == 0),
    }
    return info


def window_inputs(z, t_minutes, idx, i1):
    idx = np.asarray(idx, dtype=np.int64)
    nx = np.r_[idx[1:], int(i1)].astype(np.int64)
    o5 = np.asarray(z["o5"], dtype=float)
    F = np.asarray(z["F"], dtype=float)
    funding_minutes = (60 * np.arange(len(F), dtype=np.int64))
    funding_rates = F
    return {
        "idx": idx,
        "nx": nx,
        "decision_minutes": t_minutes[idx],
        "period_end_minutes": t_minutes[nx] + 5,
        "ref_prices": o5[idx + 1],
        "end_ref_prices": o5[nx + 1],
        "funding_minutes": funding_minutes,
        "funding_rates": funding_rates,
    }


def run_strategy(win, targets, bars, policy, penetration=mc.BASE_PENETRATION_BPS,
                 maker_fee=mc.MAKER_FEE_BPS):
    res = mc.simulate_strategy(
        decision_minutes=win["decision_minutes"],
        period_end_minutes=win["period_end_minutes"],
        ref_prices=win["ref_prices"],
        end_ref_prices=win["end_ref_prices"],
        target_positions=np.asarray(targets, dtype=float),
        bars=bars,
        funding_minutes=win["funding_minutes"],
        funding_rates=win["funding_rates"],
        policy=policy,
        penetration_bps=penetration,
        maker_fee_bps=maker_fee,
    )
    a, s, d = ev.stats(res["pnl"])
    res["annual"] = float(a)
    res["sharpe"] = float(s)
    res["drawdown"] = float(d)
    return res


def attach_times(res, idx, t_series):
    idx = np.asarray(idx, dtype=np.int64)
    for o in res["orders"]:
        ts = t_series[int(idx[int(o["index"])])]
        o["timestamp"] = ts.strftime("%Y-%m-%dT%H:%M:%S")
        o["year"] = int(ts.year)
        o["month"] = f"{int(ts.year):04d}-{int(ts.month):02d}"


def metrics_of(res):
    return {
        "weighted_saving": float(res["weighted_saving"]),
        "annual": float(res["annual"]),
        "sharpe": float(res["sharpe"]),
        "drawdown": float(res["drawdown"]),
        "fill_rate": float(res["fill_rate"]),
        "fill_rate_weight": float(res["fill_rate_weight"]),
        "n_orders": int(res["n_orders"]),
        "n_maker": int(res["n_maker"]),
        "n_taker": int(res["n_taker"]),
        "total_weight": float(res["total_weight"]),
        "maker_weight": float(res["maker_weight"]),
        "taker_weight": float(res["taker_weight"]),
        "carried_count": int(res["carried_count"]),
        "carried_weight": float(res["carried_weight"]),
    }


def summary_of(res):
    return {
        "filled": res["filled"],
        "unfilled": res["unfilled"],
        "by_size": res["by_size"],
        "entry_exit": res["entry_exit"],
        "carried_count": res["carried_count"],
        "carried_weight": res["carried_weight"],
    }


def weighted_saving_group(orders, key_fn):
    groups = {}
    for o in orders:
        if o["status"] not in ("maker", "taker") or o["weight"] <= 0.0:
            continue
        key = key_fn(o)
        g = groups.setdefault(key, {"weight": 0.0, "num": 0.0,
                                    "n_orders": 0, "n_maker": 0})
        g["weight"] += float(o["weight"])
        g["num"] += float(o["weight"]) * float(o["saving_bps"])
        g["n_orders"] += 1
        g["n_maker"] += int(o["status"] == "maker")
    out = {}
    for key, g in groups.items():
        out[key] = {
            "weighted_saving": g["num"] / g["weight"] if g["weight"] > 0 else float("nan"),
            "weight": g["weight"],
            "n_orders": g["n_orders"],
            "fill_rate": g["n_maker"] / g["n_orders"] if g["n_orders"] else float("nan"),
        }
    return out


def main():
    global _LOG_FH
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    _LOG_FH = open(LOG_PATH, "w", encoding="utf-8")
    set_low_priority()
    _log(f"start V10 maker study; output {OUT_DIR}")

    # ---- 0. protocol hash check and DECISIONS copy ----
    h = hashlib.sha256(PROTO.read_bytes()).hexdigest()
    sealed_text = SEALED_SHA.read_text(encoding="utf-8")
    match = re.search(r"\b[0-9a-fA-F]{64}\b", sealed_text)
    sealed = match.group(0).lower() if match else ""
    _log(f"protocol sha256 {h}; sealed {sealed}; match={h == sealed}")
    if h != sealed:
        raise SystemExit("protocol hash mismatch: STOP")
    shutil.copyfile(HERE / "DECISIONS.md", OUT_DIR / "DECISIONS.md")
    _log("DECISIONS copied to output BEFORE any result")

    # ---- load read-only data ----
    z = np.load(RESEARCH / "hourly.npz")
    Q_real = pd.read_parquet(RESEARCH / "pred_real.parquet")
    Q_v3 = pd.read_parquet(RESEARCH / "pred_v3.parquet")
    t = pd.DatetimeIndex(Q_v3.index)
    n = len(t)
    if len(z["pc"]) != n or len(Q_real) != n:
        raise SystemExit("hourly/prediction row mismatch")
    if not (pd.DatetimeIndex(Q_real.index) == t).all():
        raise SystemExit("pred_real index mismatch")
    T0 = pd.Timestamp("2020-01-01 00:00:00")
    t_minutes = np.rint(
        (t - T0).total_seconds().to_numpy() / 60.0).astype(np.int64)
    _log(f"loaded hourly/preds: rows={n} range={t[0]}..{t[-1]}")

    bars, bar_info = load_minute_bars(date(2021, 1, 1), date(2026, 12, 15))
    _log(f"minute bars loaded: {bar_info}")
    if bar_info["missing_minutes"] != 0:
        _log(f"WARNING missing minutes observed: {bar_info['missing_minutes']}")
    m5 = check_minute5_opens(bars, z)
    _log(f"minute-5 open check: {m5}")
    if not m5["ok"]:
        raise SystemExit("minute-5 open mismatch: STOP")

    av_full = pl.vol_scale(z)
    signal_A = pl.signal_real(Q_real, "all")
    idxA, i1A = pl.decision_indices(t, "2021-01-01", "2024-01-01")
    baseA = pl.evaluate_signal(signal_A, z, t, idxA, i1A, window=1080,
                               cost_bps=COST, offset=1, av_full=av_full)
    aA, sA, dA = ev.stats(baseA["pnl"])
    metA = {"annual": float(aA), "sharpe": float(sA), "drawdown": float(dA)}
    signal_B = pl.signal_v3(Q_v3, "base_dom")
    idxB, i1B = pl.decision_indices(t, "2024-01-01", "2026-12-15")
    baseB = pl.evaluate_signal(signal_B, z, t, idxB, i1B, window=1080,
                               cost_bps=COST, offset=1, av_full=av_full)
    aB, sB, dB = ev.stats(baseB["pnl"])
    metB = {"annual": float(aB), "sharpe": float(sB), "drawdown": float(dB)}
    _log(f"base A: annual={aA:.6f} sharpe={sA:.6f} dd={dA:.6f} n={len(idxA)}")
    _log(f"base B: annual={aB:.6f} sharpe={sB:.6f} dd={dB:.6f} n={len(idxB)}")
    repA = mc.check_reproduction(metA, EXPECTED["A"], tol=TOL)
    repB = mc.check_reproduction(metB, EXPECTED["B"], tol=TOL)
    rep_details = {
        "tolerance": TOL,
        "A": {**metA, "expected": EXPECTED["A"],
              "window": ["2021-01-01", "2024-01-01"],
              "n_decisions": int(len(idxA))},
        "B": {**metB, "expected": EXPECTED["B"],
              "window": ["2024-01-01", "2026-12-15"],
              "n_decisions": int(len(idxB))},
        "ok": bool(repA and repB),
    }
    _log(f"base reproduction ok={rep_details['ok']} (tolerance {TOL})")
    if not rep_details["ok"]:
        raise SystemExit("base reproduction outside tolerance: STOP")

    winA = window_inputs(z, t_minutes, idxA, i1A)
    winB = window_inputs(z, t_minutes, idxB, i1B)

    # ---- proof engine: TAKER on A (B proof after selection, in B stage) ----
    takerA = run_strategy(winA, baseA["position"], bars, "TAKER")
    attach_times(takerA, idxA, t)
    diff_taker_A = float(np.max(np.abs(takerA["pnl"] - baseA["pnl"])))
    _log(f"TAKER proof A: max_abs_pnl_diff={diff_taker_A:.3e} "
         f"annual={takerA['annual']:.6f} sharpe={takerA['sharpe']:.6f} "
         f"dd={takerA['drawdown']:.6f}")
    if diff_taker_A > 1e-9:
        raise SystemExit("TAKER profit-engine proof failed on A: STOP")

    out = {
        "protocol": {
            "source": str(PROTO),
            "sha256": h,
            "sealed_sha256_file": str(SEALED_SHA),
            "match": True,
        },
        "decisions_file": str(OUT_DIR / "DECISIONS.md"),
        "minute_data": bar_info,
        "minute5_check": m5,
        "base_reproduction": rep_details,
        "taker_proof": {
            "A": {"max_abs_pnl_diff": diff_taker_A,
                  "annual": takerA["annual"], "sharpe": takerA["sharpe"],
                  "drawdown": takerA["drawdown"]},
        },
        "base_A": metA,
        "base_B": metB,
        "results_A": {},
        "results_B": {},
        "descriptives": {},
    }

    # ---- stage 2: four policies on A only, then selection file ----
    _log("computing four policies on A ...")
    resA = {}
    metrics_A = {}
    for pol in mc.POLICIES:
        res = run_strategy(winA, baseA["position"], bars, pol)
        attach_times(res, idxA, t)
        resA[pol] = res
        metrics_A[pol] = metrics_of(res)
        _log(f"A {pol}: saving={res['weighted_saving']:.6f} "
             f"fill_rate={res['fill_rate']:.6f} annual={res['annual']:.6f} "
             f"sharpe={res['sharpe']:.6f} dd={res['drawdown']:.6f} "
             f"orders={res['n_orders']} carried={res['carried_count']}")
    sel = mc.select_policy(metrics_A, metA)
    selection_payload = {
        "chosen": sel["chosen"],
        "eligible": sel["eligible"],
        "rule": sel["rule"],
        "highest_saving": sel.get("highest_saving"),
        "policies_A": metrics_A,
        "base_A": metA,
        "window_A": ["2021-01-01", "2024-01-01"],
        "protocol_sha256": h,
    }
    written = mc.write_selection(SEL_PATH, jsonable(selection_payload))
    _log(f"selection written BEFORE any B policy: chosen={written['chosen']} "
         f"timestamp={written['timestamp']} eligible={written['eligible']} "
         f"path={SEL_PATH}")
    out["selection"] = {
        "path": str(SEL_PATH),
        "timestamp": written["timestamp"],
        "chosen": written["chosen"],
        "eligible": written["eligible"],
        "rule": written["rule"],
        "highest_saving": written.get("highest_saving"),
    }
    for pol in mc.POLICIES:
        out["results_A"][pol] = {
            "metrics": metrics_A[pol],
            **summary_of(resA[pol]),
        }

    # ---- stage 3: B stage refuses without valid selection file ----
    chosen = written["chosen"]

    def _do_b_stage():
        _log(f"B stage starting; selected={chosen}")
        takerB = run_strategy(winB, baseB["position"], bars, "TAKER")
        attach_times(takerB, idxB, t)
        diff_taker_B = float(np.max(np.abs(takerB["pnl"] - baseB["pnl"])))
        _log(f"TAKER proof B: max_abs_pnl_diff={diff_taker_B:.3e} "
             f"annual={takerB['annual']:.6f} sharpe={takerB['sharpe']:.6f} "
             f"dd={takerB['drawdown']:.6f}")
        if diff_taker_B > 1e-9:
            raise SystemExit("TAKER profit-engine proof failed on B: STOP")
        out["taker_proof"]["B"] = {
            "max_abs_pnl_diff": diff_taker_B,
            "annual": takerB["annual"], "sharpe": takerB["sharpe"],
            "drawdown": takerB["drawdown"],
        }

        resB = {}
        metrics_B = {}
        for pol in mc.POLICIES:
            res = run_strategy(winB, baseB["position"], bars, pol)
            attach_times(res, idxB, t)
            resB[pol] = res
            metrics_B[pol] = metrics_of(res)
            _log(f"B {pol}: saving={res['weighted_saving']:.6f} "
                 f"fill_rate={res['fill_rate']:.6f} annual={res['annual']:.6f} "
                 f"sharpe={res['sharpe']:.6f} dd={res['drawdown']:.6f} "
                 f"orders={res['n_orders']} carried={res['carried_count']}")
            out["results_B"][pol] = {
                "metrics": metrics_B[pol],
                **summary_of(res),
            }

        # ---- descriptives: maker fee 0 and 2 on both windows ----
        fee_desc = {"A": {}, "B": {}}
        for label, win, targets, res_map in (
                ("A", winA, baseA["position"], resA),
                ("B", winB, baseB["position"], resB)):
            for pol in mc.POLICIES:
                r0 = run_strategy(win, targets, bars, pol, maker_fee=0.0)
                attach_times(r0, idxA if label == "A" else idxB, t)
                fee_desc[label][pol] = {
                    "fee2": {
                        "weighted_saving": float(res_map[pol]["weighted_saving"]),
                        "annual": float(res_map[pol]["annual"]),
                        "sharpe": float(res_map[pol]["sharpe"]),
                        "drawdown": float(res_map[pol]["drawdown"]),
                        "fill_rate": float(res_map[pol]["fill_rate"]),
                    },
                    "fee0": {
                        "weighted_saving": float(r0["weighted_saving"]),
                        "annual": float(r0["annual"]),
                        "sharpe": float(r0["sharpe"]),
                        "drawdown": float(r0["drawdown"]),
                        "fill_rate": float(r0["fill_rate"]),
                    },
                }
                _log(f"fee sensitivity {label} {pol}: saving fee2="
                     f"{res_map[pol]['weighted_saving']:.6f} fee0="
                     f"{r0['weighted_saving']:.6f} annual fee2="
                     f"{res_map[pol]['annual']:.6f} fee0={r0['annual']:.6f}")
        out["descriptives"]["maker_fee_0_2"] = fee_desc

        if chosen is None:
            out["gates"] = None
            out["verdict"] = "NO IMPROVEMENT"
            _log("no policy eligible on A; verdict NO IMPROVEMENT; "
                 "B descriptive only")
            _log(f"peak memory MB: {peak_memory_mb()}")
            _log("DONE")
            return True

        pol = chosen
        res = resB[pol]
        met = metrics_B[pol]
        actual = [o for o in res["orders"]
                  if o["status"] in ("maker", "taker") and o["weight"] > 0.0]

        # E1
        e1_val = float(met["weighted_saving"])
        e1_pass = mc.gate_e1(e1_val)
        # E2 month-block bootstrap
        months_all = sorted({
            f"{int(ts.year):04d}-{int(ts.month):02d}"
            for ts in t[idxB]
        })
        order_months = [o["month"] for o in actual]
        order_weights = [o["weight"] for o in actual]
        order_savings = [o["saving_bps"] for o in actual]
        p_e2 = mc.bootstrap_month_p(
            order_months, order_weights, order_savings,
            all_months=months_all, n_draws=10000, seed=20261225)
        e2_pass = mc.gate_e2(p_e2)
        # E3
        e3_pass = mc.gate_e3(met["annual"], met["sharpe"],
                             met["drawdown"], metB)
        # E4 yearly saving
        by_year = weighted_saving_group(actual, lambda o: int(o["year"]))
        yearly = {
            str(y): (float(by_year[y]["weighted_saving"])
                     if y in by_year else float("nan"))
            for y in (2024, 2025, 2026)
        }
        e4_pass = mc.gate_e4(yearly)
        # E5 stress penetration 2 bps
        res_stress = run_strategy(winB, baseB["position"], bars, pol,
                                  penetration=mc.STRESS_PENETRATION_BPS)
        attach_times(res_stress, idxB, t)
        e5_val = float(res_stress["weighted_saving"])
        e5_pass = mc.gate_e5(e5_val)

        gates = {
            "E1": {
                "description": "weighted saving >= 1.0 bps per unit",
                "observed": e1_val, "threshold": 1.0, "pass": bool(e1_pass),
            },
            "E2": {
                "description": "month-block bootstrap one-sided p of saving <= 0 <= 0.05",
                "observed_p": float(p_e2), "threshold": 0.05,
                "n_draws": 10000, "seed": 20261225,
                "months": len(months_all),
                "pass": bool(e2_pass),
            },
            "E3": {
                "description": "annual and Sharpe above frozen B; drawdown <= base + 1 point",
                "annual": float(met["annual"]),
                "base_annual": float(metB["annual"]),
                "sharpe": float(met["sharpe"]),
                "base_sharpe": float(metB["sharpe"]),
                "drawdown": float(met["drawdown"]),
                "base_drawdown": float(metB["drawdown"]),
                "dd_limit": float(metB["drawdown"]) + 1.0,
                "pass": bool(e3_pass),
            },
            "E4": {
                "description": "weighted saving positive in each of 2024, 2025, 2026",
                "yearly_saving": yearly,
                "pass": bool(e4_pass),
            },
            "E5": {
                "description": "saving still > 0 with required penetration 2.0 bps",
                "observed_saving": e5_val,
                "penetration_bps": mc.STRESS_PENETRATION_BPS,
                "pass": bool(e5_pass),
            },
        }
        passed = {k: v["pass"] for k, v in gates.items()}
        verdict = mc.verdict(passed, chosen=True)
        out["gates"] = gates
        out["verdict"] = verdict
        out["selected_policy_B"] = {
            "policy": pol,
            "stress_metrics": metrics_of(res_stress),
        }
        _log(f"gates {pol} on B: E1={gates['E1']['observed']:.6f} "
             f"pass={gates['E1']['pass']}; E2 p={p_e2:.6f} "
             f"pass={gates['E2']['pass']}; E3 annual={met['annual']:.6f} "
             f"base={metB['annual']:.6f} sharpe={met['sharpe']:.6f} "
             f"base={metB['sharpe']:.6f} dd={met['drawdown']:.6f} "
             f"limit={metB['drawdown'] + 1.0:.6f} pass={gates['E3']['pass']}; "
             f"E4={yearly} pass={gates['E4']['pass']}; E5 saving={e5_val:.6f} "
             f"pass={gates['E5']['pass']}")
        _log(f"VERDICT {verdict}")
        _log(f"peak memory MB: {peak_memory_mb()}")
        _log("DONE")
        return True

    mc.compute_b_after_selection(SEL_PATH, _do_b_stage)
    out["selection"]["loaded_and_verified_before_B"] = True
    (OUT_DIR / "results.json").write_text(
        json.dumps(jsonable(out), indent=2), encoding="utf-8")
    _log("wrote results.json")
    _LOG_FH.close()


if __name__ == "__main__":
    main()
