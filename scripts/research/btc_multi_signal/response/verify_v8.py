"""Standalone, read-only V8 verification (separate code from run_v8.py).

Recomputes the 100 paired R1 fake statistics and p-value from the saved
predictions under response/v8/pred, checks all 100 shift result files against
plan.json and the log for single production, and recomputes the five gates and
verdict from results.json. Does not write to the study outputs.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
for _p in (str(HERE.parent / "improve"), str(HERE.parent / "stress"),
           str(HERE.parent / "drought")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import evaluate as ev  # noqa: E402
import features as ft  # noqa: E402
import pipeline as pl  # noqa: E402

RESEARCH = Path("D:/RTB-Flow/results/multi_signal")
V7 = RESEARCH / "improve" / "v7"
OUT = RESEARCH / "response" / "v8"


def single_seed_signal(q, prefix):
    def nscale(x):
        return x / x.rolling(1440, min_periods=168).std()
    out = []
    for h in (8, 24, 72):
        out.append(nscale(q[f"{prefix}|{h}|ridge"]).to_numpy())
        out.append(nscale(q[f"{prefix}|{h}|gbm0"]).to_numpy())
    return np.mean(out, axis=0)


def metrics_from_signal(sig, z, t, idx, i1, av):
    res = pl.evaluate_signal(sig, z, t, idx, i1, window=1080,
                             cost_bps=6.5, offset=1, av_full=av)
    a, s, d = ev.stats(res["pnl"])
    return {"annual": float(a), "sharpe": float(s), "drawdown": float(d)}


def main():
    plan = json.loads((OUT / "plan.json").read_text(encoding="utf-8"))
    results = json.loads((OUT / "results.json").read_text(encoding="utf-8"))
    shifts_days = plan["r1"]["shifts_days"]
    log_text = (OUT / "run.log").read_text(encoding="utf-8")
    problems = []

    # ---- 1. shift file integrity and produced-once checks ----
    for j, k in enumerate(shifts_days):
        p = OUT / "shifts" / f"shift_{j:03d}.json"
        if not p.exists():
            problems.append(f"missing shift file {j:03d}")
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        if d.get("complete") is not True:
            problems.append(f"shift {j:03d} complete != True")
        if int(d.get("index", -1)) != j:
            problems.append(f"shift {j:03d} index mismatch")
        if int(d.get("shift_days", -1)) != int(k):
            problems.append(f"shift {j:03d} days {d.get('shift_days')} != plan {k}")
        if int(d.get("shift_rows", -1)) != 24 * int(k):
            problems.append(f"shift {j:03d} rows mismatch")
        if int(d.get("seed", -1)) != 1:
            problems.append(f"shift {j:03d} seed != 1")
    n_shift_files = len(list((OUT / "shifts").glob("shift_*.json")))
    if n_shift_files != 100:
        problems.append(f"shift file count {n_shift_files} != 100")

    # Logs: each shift result completed exactly once; each prediction fit once.
    shift_completed = re.findall(r"shift (\d{3}) completed", log_text)
    shift_cached = re.findall(r"shift (\d{3}) cached", log_text)
    if sorted(shift_completed) != [f"{j:03d}" for j in range(100)]:
        problems.append("shift completed log lines are not exactly one per shift")
    if sorted(shift_cached) != [f"{j:03d}" for j in range(11)]:
        problems.append(f"cached shifts unexpected: {sorted(shift_cached)}")
    for j in range(100):
        for ab in ("A", "B"):
            key = f"R1_shift_{j:03d}_{ab}"
            fresh = re.findall(
                rf"run {key} completed elapsed=", log_text)
            cached = re.findall(
                rf"run {key} completed \(cached\)", log_text)
            if len(fresh) != 1 or len(cached) > 1:
                problems.append(
                    f"{key} fit counts fresh={len(fresh)} cached={len(cached)}")
    # Shift 011 A was produced precisely once (before the restart) and reused.
    if "run R1_shift_011_A completed (cached)" not in log_text:
        problems.append("shift 011 A was not reported cached after restart")
    # Result files for shifts 000..010 predate the relaunch; 011+ postdate it.
    relaunch = "2026-12-25T03:58:55Z"
    for j in range(100):
        d = json.loads((OUT / "shifts" / f"shift_{j:03d}.json").read_text())
        su = d.get("saved_utc", "")
        if j <= 10 and not (su and su < relaunch):
            problems.append(f"shift {j:03d} saved_utc {su} not before relaunch")
        if j >= 11 and not (su and su > relaunch):
            problems.append(f"shift {j:03d} saved_utc {su} not after relaunch")

    # ---- 2. independent recomputation from saved predictions ----
    z = np.load(RESEARCH / "hourly.npz")
    q_v3 = pd.read_parquet(RESEARCH / "pred_v3.parquet")
    t = q_v3.index
    av = pl.vol_scale(z)
    idx_a, i1_a = pl.decision_indices(t, "2021-01-01", "2024-01-01")
    idx_b, i1_b = pl.decision_indices(t, "2024-01-01", "2026-12-15")

    # Frozen 5-seed bases recomputed from saved V7 predictions.
    base_a_sig = pl.signal_v3(pd.read_parquet(V7 / "pred_A_base.parquet"),
                              "base")
    base_a = metrics_from_signal(base_a_sig, z, t, idx_a, i1_a, av)
    base_b_sig = pl.signal_v3(q_v3, "base_dom")
    base_b = metrics_from_signal(base_b_sig, z, t, idx_b, i1_b, av)

    # Real one-seed model from its saved predictions.
    real_a = metrics_from_signal(single_seed_signal(
        pd.read_parquet(OUT / "pred" / "pred_R1_real_A.parquet"),
        "R1realA"), z, t, idx_a, i1_a, av)
    real_b = metrics_from_signal(single_seed_signal(
        pd.read_parquet(OUT / "pred" / "pred_R1_real_B.parquet"),
        "R1realB"), z, t, idx_b, i1_b, av)
    real_gain_a = real_a["sharpe"] - base_a["sharpe"]
    real_gain_b = real_b["sharpe"] - base_b["sharpe"]
    real_stat = 0.5 * (real_gain_a + real_gain_b)

    fake_stats = []
    fake_gain_a = []
    fake_gain_b = []
    fake_dd_a = []
    fake_dd_b = []
    max_stat_diff_json = 0.0
    max_stat_diff_results = 0.0
    for j in range(100):
        qa = pd.read_parquet(
            OUT / "pred" / f"pred_R1_shift_{j:03d}_A.parquet")
        qb = pd.read_parquet(
            OUT / "pred" / f"pred_R1_shift_{j:03d}_B.parquet")
        ma = metrics_from_signal(
            single_seed_signal(qa, f"R1s{j:03d}A"), z, t, idx_a, i1_a, av)
        mb = metrics_from_signal(
            single_seed_signal(qb, f"R1s{j:03d}B"), z, t, idx_b, i1_b, av)
        ga = ma["sharpe"] - base_a["sharpe"]
        gb = mb["sharpe"] - base_b["sharpe"]
        stat = 0.5 * (ga + gb)
        fake_stats.append(stat)
        fake_gain_a.append(ga)
        fake_gain_b.append(gb)
        fake_dd_a.append(ma["drawdown"])
        fake_dd_b.append(mb["drawdown"])
        sf = json.loads((OUT / "shifts" / f"shift_{j:03d}.json").read_text())
        max_stat_diff_json = max(
            max_stat_diff_json, abs(stat - sf["mean_sharpe_gain"]))
        rf = results["R1"]["fakes"][j]
        max_stat_diff_results = max(
            max_stat_diff_results, abs(stat - rf["mean_sharpe_gain"]))

    p = (1.0 + float(np.sum(np.asarray(fake_stats) >= real_stat))) / 101.0
    p_a = (1.0 + float(np.sum(np.asarray(fake_gain_a) >= real_gain_a))) / 101.0
    p_b = (1.0 + float(np.sum(np.asarray(fake_gain_b) >= real_gain_b))) / 101.0
    p_dd_a = (1.0 + float(np.sum(np.asarray(fake_dd_a)
                                 <= real_a["drawdown"]))) / 101.0
    p_dd_b = (1.0 + float(np.sum(np.asarray(fake_dd_b)
                                 <= real_b["drawdown"]))) / 101.0

    # ---- 3. recompute the five gates from results.json numbers ----
    r1 = results["R1"]
    g1 = bool(r1["p_value"] <= 0.033)
    r2 = results["R2"]
    var = r2["variants"]
    n_pos = sum(1 for v in var if v["mean_sharpe_gain"] > 0.0)
    n_ll = sum(1 for v in var
               if v["subwindow_2025_04_2026_07"]["annual"]
               > v["base_subwindow_annual"])
    g2 = bool(n_pos >= 6 and n_ll >= 6)
    r3 = results["R3"]
    g3 = bool(
        r3["A"]["candidate_annual_after_5_best"]
        > r3["A"]["base_annual_after_5_best"]
        and r3["B"]["candidate_annual_after_5_best"]
        > r3["B"]["base_annual_after_5_best"])
    g4 = bool(results["R4"]["delay_1h"]["mean_sharpe_gain"] > 0.0)
    r5 = results["R5"]
    g5 = bool(
        r5["A"]["candidate_drawdown"] < r5["A"]["base_drawdown"]
        and r5["B"]["candidate_drawdown"] < r5["B"]["base_drawdown"]
        and r5["A"]["candidate_drawdown_at_base_vol"]
        < r5["A"]["base_drawdown_at_base_vol"]
        and r5["B"]["candidate_drawdown_at_base_vol"]
        < r5["B"]["base_drawdown_at_base_vol"])
    gates = {"R1": g1, "R2": g2, "R3": g3, "R4": g4, "R5": g5}
    if all(gates.values()):
        verdict = "V2 CANDIDATE"
    elif gates["R1"] and sum(gates[k] for k in ("R2", "R3", "R4", "R5")) >= 2:
        verdict = "WEAK"
    else:
        verdict = "LUCK CANNOT BE EXCLUDED"

    out = {
        "shift_files": {
            "count": n_shift_files,
            "all_complete_and_match_plan": not any(
                "shift" in x for x in problems),
            "shift_completed_log_lines": len(shift_completed),
            "cached_result_lines": len(shift_cached),
            "cached_shift_ids": sorted(shift_cached),
            "shift_011_A_prediction_cached": (
                "run R1_shift_011_A completed (cached)" in log_text),
        },
        "recomputed": {
            "base_A_sharpe": base_a["sharpe"],
            "base_B_sharpe": base_b["sharpe"],
            "real_A_sharpe": real_a["sharpe"],
            "real_B_sharpe": real_b["sharpe"],
            "real_stat": real_stat,
            "reported_real_stat": r1["real_one_seed"]["statistic"],
            "max_abs_fake_stat_diff_vs_shift_json": max_stat_diff_json,
            "max_abs_fake_stat_diff_vs_results_json": max_stat_diff_results,
            "p_recomputed": p,
            "p_reported": r1["p_value"],
            "abs_p_diff": abs(p - r1["p_value"]),
            "p_A_recomputed": p_a,
            "p_A_reported": r1["descriptive"]["p_A"],
            "p_B_recomputed": p_b,
            "p_B_reported": r1["descriptive"]["p_B"],
            "p_dd_A_recomputed": p_dd_a,
            "p_dd_A_reported": r1["descriptive"]["p_dd_A"],
            "p_dd_B_recomputed": p_dd_b,
            "p_dd_B_reported": r1["descriptive"]["p_dd_B"],
        },
        "gates_from_results_json": gates,
        "gates_reported": results["gates"],
        "verdict_recomputed": verdict,
        "verdict_reported": results["verdict"],
        "problems": problems,
    }
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
