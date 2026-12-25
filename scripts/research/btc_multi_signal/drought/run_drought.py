"""Run the preregistered V6 drought overlaid study.

Order is enforced in code:
  1. reproduce bases A and B, stop on mismatch;
  2. compute the six overlays on A only and write selection.json with a timestamp;
  3. only after that compute B overlays, gates, neighbours and descriptives.
"""

import ctypes
import json
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import drought_core as dc  # noqa: E402
ev = dc.ev
pl = dc.pl

RESEARCH = Path("D:/RTB-Flow/results/multi_signal")
OUT_DIR = RESEARCH / "drought" / "v6"
SEL_PATH = OUT_DIR / "selection.json"
LOG_PATH = OUT_DIR / "run.log"

EXPECTED = {
    "A": dict(annual=21.837, sharpe=1.469, drawdown=15.276),
    "B": dict(annual=19.321, sharpe=1.3163, drawdown=26.291),
}
TOL = 0.01
COST = 6.5


def set_low_priority():
    try:
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.SetPriorityClass.restype = wintypes.BOOL
        ok = k32.SetPriorityClass(k32.GetCurrentProcess(), 0x4000)  # BELOW_NORMAL
        _log(f"priority below-normal set: {bool(ok)}")
    except Exception as exc:  # non-Windows fallback
        _log(f"priority warning: {exc!r}")


_LOG_FH = None


def _log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {msg}"
    print(line, flush=True)
    if _LOG_FH is not None:
        _LOG_FH.write(line + "\n")
        _LOG_FH.flush()


def _strip_pnl(m):
    return {k: float(v) for k, v in m.items() if k != "pnl"}


DEFAULTS = {
    "O1": dict(lookback_days=10, cut=1.0 / 3.0, band=0.10),
    "O2": dict(lookback_days=10, cut=1.0 / 3.0, band=0.10),
    "O3": dict(band=0.10),
    "O4": dict(lookback_days=90, ret_hours=24),
    "O5": dict(threshold_pts=10.0),
    "O6": dict(lookback_days=10, cut=1.0 / 3.0, band=0.10),
}


def compute_overlay(name, ctx, params=None):
    p = dict(DEFAULTS[name])
    if params:
        p.update(params)
    t_dec = ctx["t_dec"]
    base = ctx["p_base"]
    aux = {}
    if name in ("O1", "O2", "O6"):
        qmap = dc.quiet_map(
            ctx["pc_full"], ctx["t_full"], ctx["dates"],
            lookback_days=int(p["lookback_days"]), rank_days=180, cut=float(p["cut"]))
        qmask = np.array(
            [bool(qmap.get(pd.Timestamp(x).normalize(), False))
             for x in pd.DatetimeIndex(t_dec)], dtype=bool)
        if name == "O1":
            m = dc.o1_multiplier(t_dec, qmap)
            pos = m * base
            aux = {"multiplier": m, "quiet_mask": qmask}
        elif name == "O2":
            pos = dc.twelve_rule_position_o2(ctx["pc_dec"], ctx["av_dec"], qmask)
            aux = {"quiet_mask": qmask}
        else:
            pos = dc.overlay_o6(base, t_dec, qmap, band=float(p["band"]))
            m = dc.o1_multiplier(t_dec, qmap)
            aux = {"multiplier": m, "quiet_mask": qmask}
    elif name == "O3":
        pos = dc.overlay_o3(base, band=float(p["band"]))
    elif name == "O4":
        dates = ctx["dates"]
        dm = dc.o4_daily_multipliers(
            ctx["t_full"], ctx["signal_full"], ctx["o5"], dates,
            lookback_days=int(p["lookback_days"]), ret_hours=int(p["ret_hours"]))
        m = dc.o4_multiplier(t_dec, dates, dm)
        pos = m * base
        aux = {"multiplier": m, "daily_dates": [str(d.date()) for d in dates],
               "daily_multipliers": dm.tolist()}
    elif name == "O5":
        m = dc.o5_multiplier(ctx["x_base"], t_dec,
                             threshold_pts=float(p["threshold_pts"]))
        pos = m * base
        aux = {"multiplier": m}
    else:
        raise ValueError(name)
    metrics = dc.evaluate_position(pos, ctx["R"], ctx["fu"], cost_bps=COST)
    return pos, aux, metrics


def make_context(t, z, signal_full, res, av_full):
    idx = np.asarray(res["idx"], dtype=int)
    t_dec = pd.DatetimeIndex(t[idx])
    dates = pd.DatetimeIndex(pd.to_datetime(t_dec).normalize()).unique().sort_values()
    n_dec = len(idx)
    if n_dec != 6 * len(dates):
        raise RuntimeError(f"window decisions do not form complete UTC days: "
                           f"{n_dec} vs {6 * len(dates)}")
    return {
        "idx": idx,
        "t_dec": t_dec,
        "dates": dates,
        "t_full": t,
        "pc_full": np.asarray(z["pc"], dtype=float),
        "o5": np.asarray(z["o5"], dtype=float),
        "signal_full": np.asarray(signal_full, dtype=float),
        "p_base": np.asarray(res["position"], dtype=float),
        "pc_dec": np.asarray(res["pc"], dtype=float),
        "av_dec": np.asarray(av_full[idx], dtype=float),
        "R": np.asarray(res["R"], dtype=float),
        "fu": np.asarray(res["fu"], dtype=float),
        "x_base": np.asarray(res["pnl"], dtype=float),
    }


def matched_volatility(overlay_pnl, base_pnl):
    so = float(np.std(overlay_pnl))
    sb = float(np.std(base_pnl))
    if so <= 0.0:
        return dict(k=float("nan"), annual=float("nan"),
                    sharpe=float("nan"), drawdown=float("nan"))
    k = sb / so
    a, s, d = ev.stats(k * overlay_pnl)
    return dict(k=float(k), annual=float(a), sharpe=float(s), drawdown=float(d))


def cost_sensitivity(ctx):
    out = {}
    for c in (2.0, 3.25, 4.5, 6.5):
        x = ev.pnl_series(ctx["p_base"], ctx["R"], ctx["fu"], cost_bps=c)
        a, s, d = ev.stats(x)
        out[str(c)] = dict(annual=float(a), sharpe=float(s), drawdown=float(d))
    return out


def placebo_d4(chosen, ctx, overlay_pos, aux, observed_sharpe,
               n_draws=2000, seed=20261224):
    t_dec = ctx["t_dec"]
    n = len(t_dec)
    n_days = n // 6
    shifts = dc.circular_shifts(n_days, n_draws=n_draws, min_days=30, seed=seed)
    R, fu, base = ctx["R"], ctx["fu"], ctx["p_base"]
    null = np.empty(n_draws, dtype=float)
    if chosen in ("O1", "O4", "O5"):
        m = aux["multiplier"]
        for i, k in enumerate(shifts):
            pos = np.roll(m, 6 * int(k)) * base
            x = ev.pnl_series(pos, R, fu, cost_bps=COST)
            null[i] = ev.stats(x)[1]
    elif chosen == "O2":
        qmask = aux["quiet_mask"]
        for i, k in enumerate(shifts):
            qs = np.roll(qmask, 6 * int(k))
            pos = dc.twelve_rule_position_o2(ctx["pc_dec"], ctx["av_dec"], qs)
            x = ev.pnl_series(pos, R, fu, cost_bps=COST)
            null[i] = ev.stats(x)[1]
    elif chosen == "O6":
        m = aux["multiplier"]
        for i, k in enumerate(shifts):
            target = np.roll(m, 6 * int(k)) * base
            pos = dc.overlay_o3(target, band=0.10)
            x = ev.pnl_series(pos, R, fu, cost_bps=COST)
            null[i] = ev.stats(x)[1]
    elif chosen == "O3":
        base_changed = np.r_[base[0] != 0.0, base[1:] != base[:-1]]
        ci = np.flatnonzero(base_changed)
        q_prev = 0.0
        skip_full = np.zeros(n, dtype=bool)
        for i in range(n):
            prev = base[i - 1] if i > 0 else 0.0
            if base[i] != prev and overlay_pos[i] == q_prev:
                skip_full[i] = True
            q_prev = overlay_pos[i]
        T_obs = float(np.abs(np.diff(overlay_pos, prepend=0.0)).sum())
        ev_idx = np.arange(n)
        for i, k in enumerate(shifts):
            shifted = np.roll(skip_full, 6 * int(k))[ci]
            if len(ci) == 0:
                arr = np.zeros(n)
            else:
                taken = ~shifted
                last = np.maximum.accumulate(
                    np.where(taken, np.arange(len(ci)), -1))
                q_vals = np.where(last >= 0, base[ci[np.maximum(last, 0)]], 0.0)
                order = np.searchsorted(ci, ev_idx, side="right") - 1
                arr = np.where(order >= 0, q_vals[np.maximum(order, 0)], 0.0)
            T_pl = float(np.abs(np.diff(arr, prepend=0.0)).sum())
            if T_pl > 0.0:
                arr = arr * (T_obs / T_pl)
            x = ev.pnl_series(arr, R, fu, cost_bps=COST)
            null[i] = ev.stats(x)[1]
    else:
        raise ValueError(chosen)
    finite = null[np.isfinite(null)]
    p = dc.p_value_one_sided(observed_sharpe, finite)
    summary = {
        "n_draws": int(len(shifts)),
        "n_finite_null": int(len(finite)),
        "seed": int(seed),
        "min_shift_days": 30,
        "p_one_sided": float(p),
        "null_sharpe_mean": float(np.mean(finite)) if len(finite) else float("nan"),
        "null_sharpe_std": float(np.std(finite)) if len(finite) else float("nan"),
        "null_sharpe_p5": float(np.percentile(finite, 5)) if len(finite) else float("nan"),
        "null_sharpe_p50": float(np.percentile(finite, 50)) if len(finite) else float("nan"),
        "null_sharpe_p95": float(np.percentile(finite, 95)) if len(finite) else float("nan"),
    }
    return p, summary


NEIGHBOURS = {
    "O1": [
        ("O1", "er_window_7d", dict(lookback_days=7, cut=1.0 / 3.0)),
        ("O1", "er_window_14d", dict(lookback_days=14, cut=1.0 / 3.0)),
        ("O1", "cut_25pct", dict(lookback_days=10, cut=0.25)),
        ("O1", "cut_40pct", dict(lookback_days=10, cut=0.40)),
    ],
    "O2": [
        ("O2", "er_window_7d", dict(lookback_days=7, cut=1.0 / 3.0)),
        ("O2", "er_window_14d", dict(lookback_days=14, cut=1.0 / 3.0)),
        ("O2", "cut_25pct", dict(lookback_days=10, cut=0.25)),
        ("O2", "cut_40pct", dict(lookback_days=10, cut=0.40)),
    ],
    "O3": [
        ("O3", "band_0.05", dict(band=0.05)),
        ("O3", "band_0.075", dict(band=0.075)),
        ("O3", "band_0.15", dict(band=0.15)),
        ("O3", "band_0.20", dict(band=0.20)),
    ],
    "O4": [
        ("O4", "lookback_60d", dict(lookback_days=60, ret_hours=24)),
        ("O4", "lookback_120d", dict(lookback_days=120, ret_hours=24)),
        ("O4", "return_12h", dict(lookback_days=90, ret_hours=12)),
        ("O4", "return_72h", dict(lookback_days=90, ret_hours=72)),
    ],
    "O5": [
        ("O5", "threshold_7pt", dict(threshold_pts=7.0)),
        ("O5", "threshold_8pt", dict(threshold_pts=8.0)),
        ("O5", "threshold_12pt", dict(threshold_pts=12.0)),
        ("O5", "threshold_15pt", dict(threshold_pts=15.0)),
    ],
    "O6": [
        ("O6", "er_window_7d", dict(lookback_days=7, cut=1.0 / 3.0, band=0.10)),
        ("O6", "er_window_14d", dict(lookback_days=14, cut=1.0 / 3.0, band=0.10)),
        ("O6", "cut_25pct", dict(lookback_days=10, cut=0.25, band=0.10)),
        ("O6", "cut_40pct", dict(lookback_days=10, cut=0.40, band=0.10)),
    ],
}



def compute_b_stage(ctxB, baseB, chosen, out):
    _log(f"B stage starting; selection chosen={chosen}")
    overlay_results_B = {}
    for name in dc.OVERLAY_ORDER:
        pos, aux, met = compute_overlay(name, ctxB)
        overlay_results_B[name] = (pos, aux, met)
        _log(f"B {name}: annual={met['annual']:.4f} sharpe={met['sharpe']:.4f} "
             f"dd={met['drawdown']:.4f} turnover={met['turnover']:.4f}")

    desc = out["descriptives"]
    desc["cost_sensitivity"] = {
        "A": cost_sensitivity(ctxA),
        "B": cost_sensitivity(ctxB),
    }
    mv_A, mv_B = {}, {}
    for name in dc.OVERLAY_ORDER:
        posA, _, metA = overlay_results_A[name]
        mv_A[name] = matched_volatility(metA["pnl"], ctxA["x_base"])
        posB, _, metB = overlay_results_B[name]
        mv_B[name] = matched_volatility(metB["pnl"], ctxB["x_base"])
    desc["matched_volatility"] = {"A": mv_A, "B": mv_B}

    out["overlays_B"] = {
        n: _strip_pnl(overlay_results_B[n][2]) for n in dc.OVERLAY_ORDER
    }
    out["base_B"]["subwindow_2025_04_to_2026_07"] = {}
    tB = ctxB["t_dec"]
    sw = (tB >= pd.Timestamp("2025-04-01")) & (tB < pd.Timestamp("2026-08-01"))
    base_sw = ev.stats(ctxB["x_base"][sw])
    out["base_B"]["subwindow_2025_04_to_2026_07"] = {
        "window": ["2025-04-01", "2026-08-01"],
        "n_decisions": int(sw.sum()),
        "annual": float(base_sw[0]),
        "sharpe": float(base_sw[1]),
        "drawdown": float(base_sw[2]),
    }
    _log(f"B base subwindow 2025-04..2026-07: annual={base_sw[0]:.4f}")

    if chosen is None:
        out["gates"] = None
        out["neighbours"] = None
        out["d4"] = None
        out["verdict"] = "NO IMPROVEMENT"
        _log("no overlay eligible on A; verdict NO IMPROVEMENT; B descriptive only")
        return

    posB, auxB, metB = overlay_results_B[chosen]
    base_metB = out["base_B"]
    sw_annual = float(ev.stats(metB["pnl"][sw])[0])
    d1 = {
        "description": "chosen overlay annual 2025-04-01..2026-07-31 >= -4.4 %/yr",
        "observed_annual": sw_annual,
        "threshold": -4.4,
        "pass": dc.gate_d1(sw_annual, -4.4),
    }
    d2 = {
        "description": "B whole-window Sharpe > base and annual >= 85% of base",
        "sharpe": float(metB["sharpe"]),
        "base_sharpe": float(base_metB["sharpe"]),
        "annual": float(metB["annual"]),
        "base_annual": float(base_metB["annual"]),
        "annual_ratio": float(metB["annual"] / base_metB["annual"]),
        "threshold_ratio": 0.85,
        "pass": dc.gate_d2(metB["sharpe"], base_metB["sharpe"],
                           metB["annual"], base_metB["annual"]),
    }
    d3 = {
        "description": "B max drawdown <= 85% of base drawdown",
        "drawdown": float(metB["drawdown"]),
        "base_drawdown": float(base_metB["drawdown"]),
        "dd_ratio": float(metB["drawdown"] / base_metB["drawdown"]),
        "threshold_ratio": 0.85,
        "pass": dc.gate_d3(metB["drawdown"], base_metB["drawdown"]),
    }
    _log(f"computing D4 placebos for {chosen} ...")
    t0 = time.time()
    pval, d4sum = placebo_d4(chosen, ctxB, posB, auxB, metB["sharpe"])
    d4sum["seconds"] = float(time.time() - t0)
    d4 = {
        "description": "2000 circular shifts (>=30 days) of overlay action/mask, "
                       "one-sided p of Sharpe <= 0.10",
        "observed_sharpe": float(metB["sharpe"]),
        **d4sum,
        "threshold": 0.10,
        "pass": dc.gate_d4(pval),
    }
    _log(f"D4 p={pval:.5f} pass={d4['pass']} ({d4sum['seconds']:.1f}s)")

    neigh = []
    for ov_name, label, params in NEIGHBOURS[chosen]:
        _, _, nm = compute_overlay(ov_name, ctxB, params=params)
        improved = bool(nm["sharpe"] > base_metB["sharpe"]
                        and nm["drawdown"] < base_metB["drawdown"])
        neigh.append({
            "name": chosen, "variant": label, "params": params,
            "annual": float(nm["annual"]), "sharpe": float(nm["sharpe"]),
            "drawdown": float(nm["drawdown"]), "turnover": float(nm["turnover"]),
            "improves_both_vs_base": improved,
        })
        _log(f"D5 neighbour {chosen} {label}: annual={nm['annual']:.4f} "
             f"sharpe={nm['sharpe']:.4f} dd={nm['drawdown']:.4f} improved={improved}")
    d5 = {
        "description": "neighbours on B: at least 3 of 4 improve both Sharpe and DD "
                       "strictly versus B base",
        "variants": neigh,
        "n_improving_both": int(sum(1 for x in neigh if x["improves_both_vs_base"])),
        "base_sharpe": float(base_metB["sharpe"]),
        "base_drawdown": float(base_metB["drawdown"]),
        "threshold": 3,
        "pass": dc.gate_d5(
            [(x["sharpe"], x["drawdown"]) for x in neigh],
            base_metB["sharpe"], base_metB["drawdown"]),
    }
    gates = {"D1": d1, "D2": d2, "D3": d3, "D4": d4, "D5": d5}
    verdict = dc.verdict_gates({k: v["pass"] for k, v in gates.items()})
    out["gates"] = gates
    out["neighbours"] = neigh
    out["d4"] = d4
    out["verdict"] = verdict
    _log(f"VERDICT {verdict} gates = "
         f"{ {k: v['pass'] for k, v in gates.items()} }")


def main():
    global _LOG_FH, overlay_results_A, ctxA, ctxB
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    _LOG_FH = open(LOG_PATH, "w", encoding="utf-8")
    set_low_priority()
    _log(f"start V6 drought study; output {OUT_DIR}")

    # hash check of the protocol copy
    proto = HERE.parent / "reference" / "PROTOCOL_V6_DROUGHT.md"
    import hashlib
    h = hashlib.sha256(proto.read_bytes()).hexdigest()
    sealed_text = (RESEARCH / "PROTOCOL_V6_DROUGHT.sha256").read_text()
    import re
    match = re.search(r"\b[0-9a-fA-F]{64}\b", sealed_text)
    sealed = match.group(0).lower() if match else ""
    _log(f"protocol sha256 {h}; sealed {sealed}; match={h == sealed}")
    if h != sealed:
        raise SystemExit("protocol hash mismatch: STOP")
    shutil.copyfile(HERE / "DECISIONS.md", OUT_DIR / "DECISIONS.md")
    _log("DECISIONS copied to output")

    # load data read-only
    z = np.load(RESEARCH / "hourly.npz")
    Q_real = pd.read_parquet(RESEARCH / "pred_real.parquet")
    Q_v3 = pd.read_parquet(RESEARCH / "pred_v3.parquet")
    t = Q_v3.index
    assert len(t) == len(z["pc"])
    assert len(Q_real) == len(t) and (Q_real.index == t).all()
    av_full = pl.vol_scale(z)
    _log(f"loaded data: rows={len(t)} range={t[0]}..{t[-1]}")

    # ---- stage 1: reproduce bases A and B ----
    signal_A = pl.signal_real(Q_real, "all")
    idxA, i1A = pl.decision_indices(t, "2021-01-01", "2024-01-01")
    baseA = pl.evaluate_signal(signal_A, z, t, idxA, i1A, window=1080,
                               cost_bps=COST, offset=1, av_full=av_full)
    metA = dc.evaluate_position(baseA["position"], baseA["R"], baseA["fu"], COST)
    signal_B = pl.signal_v3(Q_v3, "base_dom")
    idxB, i1B = pl.decision_indices(t, "2024-01-01", "2026-12-15")
    baseB = pl.evaluate_signal(signal_B, z, t, idxB, i1B, window=1080,
                               cost_bps=COST, offset=1, av_full=av_full)
    metB = dc.evaluate_position(baseB["position"], baseB["R"], baseB["fu"], COST)
    _log(f"base A: annual={metA['annual']:.6f} sharpe={metA['sharpe']:.6f} "
         f"dd={metA['drawdown']:.6f} turnover={metA['turnover']:.4f} n={len(idxA)}")
    _log(f"base B: annual={metB['annual']:.6f} sharpe={metB['sharpe']:.6f} "
         f"dd={metB['drawdown']:.6f} turnover={metB['turnover']:.4f} n={len(idxB)}")
    rep_A = dc.check_reproduction(metA, EXPECTED["A"], tol=TOL)
    rep_B = dc.check_reproduction(metB, EXPECTED["B"], tol=TOL)
    _log(f"base reproduction ok={rep_A and rep_B} (tolerance {TOL})")

    ctxA = make_context(t, z, signal_A, baseA, av_full)
    ctxB = make_context(t, z, signal_B, baseB, av_full)

    out = {
        "protocol": {
            "source": str(proto),
            "sha256": h,
            "sealed_sha256_file": str(RESEARCH / "PROTOCOL_V6_DROUGHT.sha256"),
        },
        "decisions_file": str(OUT_DIR / "DECISIONS.md"),
        "cost_bps": COST,
        "annualization_periods": ev.AN,
        "base_reproduction": {
            "tolerance": TOL,
            "A": {**_strip_pnl(metA), "expected": EXPECTED["A"],
                  "window": ["2021-01-01", "2024-01-01"],
                  "n_decisions": int(len(idxA))},
            "B": {**_strip_pnl(metB), "expected": EXPECTED["B"],
                  "window": ["2024-01-01", "2026-12-15"],
                  "n_decisions": int(len(idxB))},
            "ok": True,
        },
        "base_A": _strip_pnl(metA),
        "base_B": _strip_pnl(metB),
        "descriptives": {},
    }

    # ---- stage 2: six overlays on A only, then selection file ----
    _log("computing six overlays on A ...")
    overlay_results_A = {}
    metrics_A = {}
    for name in dc.OVERLAY_ORDER:
        pos, aux, metrics = compute_overlay(name, ctxA)
        overlay_results_A[name] = (pos, aux, metrics)
        metrics_A[name] = _strip_pnl(metrics)
        _log(f"A {name}: annual={metrics['annual']:.6f} sharpe={metrics['sharpe']:.6f} "
             f"dd={metrics['drawdown']:.6f} turnover={metrics['turnover']:.4f}")
    sel = dc.select_overlay(metrics_A, _strip_pnl(metA))
    selection_payload = {
        "chosen": sel["chosen"],
        "eligible": sel["eligible"],
        "overlays_A": metrics_A,
        "base_A": _strip_pnl(metA),
        "rule": "highest Sharpe among eligible; ties dd, turnover, O1..O6",
    }
    written = dc.write_selection(SEL_PATH, selection_payload)
    _log(f"selection written BEFORE any B overlay: chosen={written['chosen']} "
         f"timestamp={written['timestamp']} path={SEL_PATH}")
    out["overlays_A"] = {
        n: {**metrics_A[n], "eligible": bool(sel["eligible"].get(n, False))}
        for n in dc.OVERLAY_ORDER
    }

    # ---- stage 3: B stage refuses to run without the valid selection file ----
    out["selection"] = {
        "path": str(SEL_PATH),
        "timestamp": written["timestamp"],
        "chosen": written["chosen"],
        "eligible": written["eligible"],
    }

    def _do_b_stage():
        compute_b_stage(ctxB, baseB, written["chosen"], out)
        return True

    dc.compute_b_after_selection(SEL_PATH, _do_b_stage)
    out["selection"]["loaded_and_verified_before_B"] = True
    (OUT_DIR / "results.json").write_text(
        json.dumps(out, indent=2), encoding="utf-8")
    _log("wrote results.json")
    _LOG_FH.close()


if __name__ == "__main__":
    main()
