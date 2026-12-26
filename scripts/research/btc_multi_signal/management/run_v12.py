"""V12 sealed study: manage the open trade better (R1-R6).

Order enforced by the program: reproduction of the frozen model on all three
windows, IN SAMPLE rules on the two in-sample windows, timestamped selection file,
then OUT OF SAMPLE (gates G1-G5, neighbours, placebos, top-ten, causality proof).
"""

import ctypes
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import mgmt_core as mc  # noqa: E402

try:  # below-normal priority on Windows, never fatal
    ctypes.windll.kernel32.SetPriorityClass(
        ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000)
except Exception:
    pass

RESEARCH = Path("D:/RTB-Flow/results/multi_signal")
OUT = RESEARCH / "management" / "v12"
OUT.mkdir(parents=True, exist_ok=True)
TOL = 0.02
COST_BPS = 6.5
G3_START = pd.Timestamp("2025-05-02 00:00:00")
G3_STOP = pd.Timestamp("2026-11-19 00:00:00")  # exclusive -> through 2026-11-18
PLACEBO_SEED = 20261225
PLACEBO_DRAWS = 1000
NEIGHBOUR_FACTORS = (0.5, 0.75, 1.25, 1.5)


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


def dump(name, payload):
    path = OUT / name
    path.write_text(json.dumps(clean(payload), indent=2, ensure_ascii=False),
                    encoding="utf-8")
    return path


def load_npz(path):
    f = np.load(path)
    return {k: f[k] for k in f.files}


print("loading read-only inputs...", flush=True)
z_h = load_npz(RESEARCH / "hourly.npz")
z_s = load_npz(RESEARCH / "unseen" / "v9" / "hourly_spot.npz")
Qa = pd.read_parquet(RESEARCH / "pred_real.parquet")
Qb = pd.read_parquet(RESEARCH / "pred_v3.parquet")
Qs = pd.read_parquet(RESEARCH / "unseen" / "v9" / "pred" / "pred_back_base.parquet")

PERIODS = {
    "2018-19": dict(Q=Qs, z=z_s, kind="v3", prefix="back_base",
                    start="2018-02-01", stop="2019-12-29",
                    expected={"annual": 20.68, "sharpe": 1.265, "drawdown": 11.32},
                    expected_trades=192),
    "2021-23": dict(Q=Qa, z=z_h, kind="real", prefix=None,
                    start="2021-01-01", stop="2024-01-01",
                    expected={"annual": 21.84, "sharpe": 1.469, "drawdown": 15.28},
                    expected_trades=171),
    "2024-26": dict(Q=Qb, z=z_h, kind="v3", prefix="base_dom",
                    start="2024-01-01", stop="2026-12-15",
                    expected={"annual": 19.32, "sharpe": 1.316, "drawdown": 26.29},
                    expected_trades=221),
}


def prepare(spec):
    Q = spec["Q"]
    z = spec["z"]
    t = Q.index
    if spec["kind"] == "real":
        sig = mc.pl.signal_real(Q)
    else:
        sig = mc.pl.signal_v3(Q, spec["prefix"])
    idx, i1 = mc.pl.decision_indices(t, spec["start"], spec["stop"])
    res = mc.pl.evaluate_signal(sig, z, t, idx, i1, window=1080,
                                cost_bps=COST_BPS, offset=1)
    T = t[res["idx"]]
    dvol = mc.daily_vol(z["pc"])
    base = mc.summary_metrics(res["position"], res["position"], res["R"],
                              res["fu"], T, cost_bps=COST_BPS)
    return dict(t=t, idx=res["idx"], i1=i1, q=res["position"], R=res["R"],
                fu=res["fu"], x=res["pnl"], T=T, dvol=dvol, z=z, sig=sig,
                base=base, spec=spec)


print("computing frozen baselines (reproduction stage)...", flush=True)
t0 = time.time()
PREP = {}
for name, spec in PERIODS.items():
    PREP[name] = prepare(spec)
    b = PREP[name]["base"]
    print(f"  {name}: annual={b['annual']:.6f} sharpe={b['sharpe']:.6f} "
          f"dd={b['drawdown']:.6f} trades={b['trades']} "
          f"wr={b['win_rate']:.2f} pf={b['profit_factor']:.4f} "
          f"stagn={b['stagnation_days']}", flush=True)
print(f"  baselines in {time.time() - t0:.1f}s", flush=True)


def reproduce_stage():
    rep = {}
    for name, spec in PERIODS.items():
        b = PREP[name]["base"]
        mc.check_reproduction_metrics(b, spec["expected"],
                                      expected_trades=spec["expected_trades"],
                                      tol=TOL)
        rec = {k: b[k] for k in ("annual", "sharpe", "drawdown", "annual_over_dd",
                                 "stagnation_days", "trades", "win_rate",
                                 "profit_factor", "total")}
        rec["expected"] = dict(spec["expected"], trades=spec["expected_trades"])
        rec["expected_trades"] = spec["expected_trades"]
        rep[name] = rec
    return rep


IN_M = {}
IN_TOP = {}


def top10_payload(p, m_by_rule):
    q, R, fu, T = p["q"], p["R"], p["fu"], p["T"]
    frozen_records = mc.trade_records(q, q, R, fu, T, cost_bps=COST_BPS)
    frozen_top = mc.top_trades(frozen_records, n=10)
    top_keys = [(r["a"], r["b"]) for r in frozen_top]
    per_rule = {}
    for rule in mc.RULES:
        m = m_by_rule[rule]
        recs = mc.trade_records(q, m, R, fu, T, cost_bps=COST_BPS)
        by_key = {(r["a"], r["b"]): r for r in recs}
        mt = mc.top_trades(recs, n=10)
        mt_keys = {(r["a"], r["b"]) for r in mt}
        total = float(sum(r["pnl"] for r in recs))
        top_sum = float(sum(r["pnl"] for r in mt))
        rows = []
        for fr in frozen_top:
            key = (fr["a"], fr["b"])
            mr = by_key[key]
            rows.append({
                "a": key[0], "b": key[1], "open": str(fr["open"]),
                "side": fr["side"], "n_dec": fr["n_dec"],
                "frozen_pnl": fr["pnl"], "rule_pnl": mr["pnl"],
                "delta": mr["pnl"] - fr["pnl"],
            })
        per_rule[rule] = {
            "rows": rows,
            "rule_total": total,
            "rule_top10_sum": top_sum,
            "top10_share": (top_sum / total) if total != 0 else None,
            "frozen_top10_in_rule_top10": int(sum(1 for k in top_keys
                                                  if k in mt_keys)),
        }
    return {
        "frozen_total": float(sum(r["pnl"] for r in frozen_records)),
        "frozen_top10_sum": float(sum(r["pnl"] for r in frozen_top)),
        "frozen_top10": [{
            "a": r["a"], "b": r["b"], "open": str(r["open"]),
            "end": str(r["end"]) if r["end"] is not None else None,
            "side": r["side"], "n_dec": r["n_dec"], "pnl": r["pnl"],
        } for r in frozen_top],
        "per_rule": per_rule,
    }


def rule_table_for(p):
    out = {}
    m_by_rule = {}
    for rule in mc.RULES:
        m, trades_info = mc.managed_position(
            p["q"], p["idx"], p["z"]["pc"], p["z"]["o5"], p["dvol"], rule)
        met = mc.summary_metrics(m, p["q"], p["R"], p["fu"], p["T"],
                                 cost_bps=COST_BPS)
        out[rule] = met
        m_by_rule[rule] = m
    return out, m_by_rule


def insample_stage():
    insample = {}
    top = {}
    for name in ("2018-19", "2021-23"):
        p = PREP[name]
        table, m_by_rule = rule_table_for(p)
        IN_M[name] = m_by_rule
        insample[name] = {"frozen": p["base"], "rules": table}
        top[name] = top10_payload(p, m_by_rule)
    IN_TOP.update(top)
    return insample


OOS_RESULT = {}


def oos_stage(payload):
    p = PREP["2024-26"]
    table, m_by_rule = rule_table_for(p)
    IN_M["2024-26"] = m_by_rule
    top = top10_payload(p, m_by_rule)
    IN_TOP["2024-26"] = top
    chosen = payload["chosen"]
    base = p["base"]
    result = {"chosen": chosen, "base": base, "table": table,
              "top10": top}
    if chosen is not None:
        m = m_by_rule[chosen]
        cm = table[chosen]
        g1 = mc.gate_g1(cm, base)
        g2 = mc.gate_g2(cm, base)
        # G3: net over 2025-05-02..2026-11-18 inclusive
        T = p["T"]
        mask = (T >= G3_START) & (T < G3_STOP)
        x_rule = mc.pnl_series(m, p["R"], p["fu"], cost_bps=COST_BPS)
        x_frozen = p["x"]
        net_rule = float(x_rule[mask].sum() / 100.0)
        net_frozen = float(x_frozen[mask].sum() / 100.0)
        g3 = mc.gate_g3(net_rule, net_frozen)
        # G4: 1,000 circular-shift placebos of the size multipliers
        T0 = T[0].normalize()
        T1 = T[-1].normalize()
        n_days = int((T1 - T0).days) + 1
        if len(p["idx"]) != 6 * n_days:
            raise RuntimeError(
                f"OOS decisions {len(p['idx'])} != 6 * n_days {n_days}")
        shifts = mc.dc.circular_shifts(n_days, n_draws=PLACEBO_DRAWS,
                                       min_days=30, seed=PLACEBO_SEED)
        f = mc.multiplier_series(p["q"], m)
        null_sharpes = mc.placebo_sharpes(p["q"], f, p["R"], p["fu"], shifts,
                                          cost_bps=COST_BPS)
        p_value = float(mc.dc.p_value_one_sided(cm["sharpe"], null_sharpes))
        g4 = mc.gate_g4(p_value)
        count_ge = int(np.sum(null_sharpes >= cm["sharpe"]))
        placebo_summary = {
            "n": int(len(null_sharpes)),
            "seed": PLACEBO_SEED,
            "n_days": n_days,
            "shifts_min": int(shifts.min()), "shifts_max": int(shifts.max()),
            "observed_sharpe": float(cm["sharpe"]),
            "count_ge": count_ge,
            "p_value": p_value,
            "null_mean": float(np.mean(null_sharpes)),
            "null_std": float(np.std(null_sharpes)),
            "null_min": float(np.min(null_sharpes)),
            "null_max": float(np.max(null_sharpes)),
            "null_quantiles": {
                "q05": float(np.quantile(null_sharpes, 0.05)),
                "q50": float(np.quantile(null_sharpes, 0.50)),
                "q95": float(np.quantile(null_sharpes, 0.95)),
            },
        }
        # G5: neighbours
        neighbours = []
        pairs = []
        for factor in NEIGHBOUR_FACTORS:
            m_nb, _ = mc.managed_position(
                p["q"], p["idx"], p["z"]["pc"], p["z"]["o5"], p["dvol"],
                chosen, factor=factor)
            met_nb = mc.summary_metrics(m_nb, p["q"], p["R"], p["fu"], p["T"],
                                        cost_bps=COST_BPS)
            sh, dd = met_nb["sharpe"], met_nb["drawdown"]
            improves = bool(sh > base["sharpe"] and dd < base["drawdown"])
            pairs.append((sh, dd))
            neighbours.append({
                "factor": factor, "params": mc.scaled_params(chosen, factor),
                "annual": met_nb["annual"], "sharpe": sh, "drawdown": dd,
                "improves_both": improves,
            })
        g5 = mc.gate_g5(pairs, base["sharpe"], base["drawdown"])
        gates = {"G1": g1, "G2": g2, "G3": g3, "G4": g4, "G5": g5}
        verdict = mc.verdict(chosen, gates)
        result.update({
            "gates": gates,
            "verdict": verdict,
            "gate_details": {
                "G1": {"rule_sharpe": cm["sharpe"], "base_sharpe": base["sharpe"],
                       "rule_annual": cm["annual"], "base_annual": base["annual"],
                       "annual_ratio": cm["annual"] / base["annual"],
                       "pass": g1},
                "G2": {"rule_drawdown": cm["drawdown"],
                       "base_drawdown": base["drawdown"],
                       "drawdown_ratio": cm["drawdown"] / base["drawdown"],
                       "pass": g2},
                "G3": {"rule_net_pct": net_rule, "base_net_pct": net_frozen,
                       "start": str(G3_START), "stop_exclusive": str(G3_STOP),
                       "n_decisions": int(mask.sum()), "pass": g3},
                "G4": dict(placebo_summary, pass_=g4),
                "G5": {"neighbours": neighbours,
                       "good_count": int(sum(1 for n in neighbours
                                             if n["improves_both"])),
                       "pass": g5},
            },
            "placebo_summary": placebo_summary,
            "null_sharpes": null_sharpes.tolist(),
            "shifts": shifts.tolist(),
            "neighbours": neighbours,
        })
        # keep pass_ key clean (avoid duplicate naming issue)
        result["gate_details"]["G4"] = dict(placebo_summary, **{"pass": g4})
    else:
        result.update({"gates": None, "verdict": "NO IMPROVEMENT",
                       "gate_details": None})
    # Causality proof with changed future data (all six rules)
    result["causality"] = causality_proof(p, m_by_rule)
    OOS_RESULT.update(result)
    return result


def causality_proof(p, m_by_rule):
    Q = PERIODS["2024-26"]["Q"]
    z = p["z"]
    t = p["t"]
    idx = p["idx"]
    i1 = p["i1"]
    T = p["T"]
    cutoff = pd.Timestamp("2025-06-01 00:00:00")
    row_cut = int(np.argmax(t >= cutoff))
    before = T < cutoff
    nextT = pd.DatetimeIndex(np.r_[T[1:], t[i1] if i1 < len(t) else t[-1]])
    period_before = nextT < cutoff
    z2 = {k: np.array(v, copy=True) for k, v in z.items()}
    z2["pc"][row_cut:] *= 1.37
    z2["o5"][row_cut:] *= 1.21
    z2["F"][row_cut:] = z2["F"][row_cut:] + 10.0
    Q2 = Q.copy()
    Q2.loc[Q2.index >= cutoff] = Q2.loc[Q2.index >= cutoff] * -2.0
    sig2 = mc.pl.signal_v3(Q2, "base_dom")
    res2 = mc.pl.evaluate_signal(sig2, z2, t, idx, i1, window=1080,
                                 cost_bps=COST_BPS, offset=1)
    q2 = res2["position"]
    dvol2 = mc.daily_vol(z2["pc"])
    x1_all = {}
    per_rule = {}
    for rule in mc.RULES:
        m1 = m_by_rule[rule]
        m2, _ = mc.managed_position(q2, idx, z2["pc"], z2["o5"], dvol2, rule)
        x1 = mc.pnl_series(m1, p["R"], p["fu"], cost_bps=COST_BPS)
        x2 = mc.pnl_series(m2, res2["R"], res2["fu"], cost_bps=COST_BPS)
        pos_past = float(np.max(np.abs(m2[before] - m1[before]))) if before.any() else 0.0
        pnl_past = (float(np.max(np.abs(x2[period_before] - x1[period_before])))
                    if period_before.any() else 0.0)
        changed_after = int(np.sum(np.abs(m2[~before] - m1[~before]) > 0.0))
        per_rule[rule] = {
            "n_before": int(before.sum()), "n_after": int((~before).sum()),
            "max_abs_position_diff_before": pos_past,
            "max_abs_pnl_diff_fully_before": pnl_past,
            "changed_decisions_after_cutoff": changed_after,
            "ok": bool(pos_past == 0.0 and pnl_past == 0.0),
        }
    q_changed_after = int(np.sum(q2[~before] != p["q"][~before]))
    return {
        "cutoff": str(cutoff),
        "perturbation": {"pc_factor": 1.37, "o5_factor": 1.21,
                         "funding_add": 10.0, "predictions_factor": -2.0},
        "n_decisions_before": int(before.sum()),
        "n_decisions_after": int((~before).sum()),
        "frozen_position_changed_after_cutoff": q_changed_after,
        "rules": per_rule,
        "all_past_unchanged": bool(all(v["ok"] for v in per_rule.values())),
    }


print("running ordered study: reproduce -> insample -> selection -> oos...", flush=True)
timing = {}
_t = time.time()
selection_path = OUT / "selection.json"
ordered = mc.run_ordered(
    selection_path,
    reproduce_stage,
    insample_stage,
    oos_stage,
    timestamp=None,
)
timing["total_seconds"] = time.time() - _t

reproduction = ordered["reproduction"]
insample = ordered["insample"]
selection = ordered["selection"]
print("selection:", json.dumps(clean(selection)), flush=True)
print("verdict:", ordered["oos"]["verdict"], flush=True)

# Persist outputs (all writes are pure result files under OUT)
dump("reproduction.json", reproduction)
dump("insample.json", {"table": insample,
                       "frozen": {n: PREP[n]["base"] for n in ("2018-19", "2021-23")}})
dump("oos.json", {"frozen": PREP["2024-26"]["base"],
                  "table": ordered["oos"]["table"],
                  "chosen": ordered["oos"]["chosen"],
                  "gates": ordered["oos"].get("gates"),
                  "gate_details": ordered["oos"].get("gate_details"),
                  "verdict": ordered["oos"]["verdict"]})
dump("placebos.json", {
    "chosen": ordered["oos"]["chosen"],
    "placebo_summary": ordered["oos"].get("placebo_summary"),
    "null_sharpes": ordered["oos"].get("null_sharpes"),
    "shifts": ordered["oos"].get("shifts"),
})
dump("neighbours.json", {
    "chosen": ordered["oos"]["chosen"],
    "neighbours": ordered["oos"].get("neighbours"),
    "g5": (ordered["oos"].get("gates") or {}).get("G5"),
})
dump("top10.json", IN_TOP)
dump("causality.json", ordered["oos"]["causality"])
dump("summary.json", {
    "selection": selection,
    "reproduction": reproduction,
    "insample": insample,
    "oos": {k: v for k, v in ordered["oos"].items()
            if k not in ("null_sharpes", "shifts", "top10", "causality")},
    "causality": ordered["oos"]["causality"],
    "timing": timing,
})

# Markdown tables for review
lines = []
lines.append("## Frozen reproduction")
for n in ("2018-19", "2021-23", "2024-26"):
    r = reproduction[n]
    lines.append(f"- {n}: annual {r['annual']:.3f} | Sharpe {r['sharpe']:.4f} | "
                 f"dd {r['drawdown']:.3f} | trades {r['trades']} | "
                 f"WR {r['win_rate']:.2f} | PF {r['profit_factor']} | "
                 f"stagn {r['stagnation_days']}")
lines.append("\n## Six rules, three windows")
hdr = ("| Window | Rule | Annual % | Sharpe | DD % | Annual/DD | Stagn d | "
       "Trades | WR % | PF |")
lines.append(hdr)
lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
for per in ("2018-19", "2021-23", "2024-26"):
    base = PREP[per]["base"]
    rows = [("frozen", base)] + list(ordered["insample"][per]["rules"].items()) \
        if per != "2024-26" else [("frozen", base)] + \
        list(ordered["oos"]["table"].items())
    for nm, m in rows:
        pf = "n/a" if m["profit_factor"] is None else f"{m['profit_factor']:.3f}"
        lines.append(
            f"| {per} | {nm} | {m['annual']:.3f} | {m['sharpe']:.4f} | "
            f"{m['drawdown']:.3f} | {m['annual_over_dd']:.3f} | "
            f"{m['stagnation_days']} | {m['trades']} | "
            f"{m['win_rate']:.2f} | {pf} |")
(OUT / "tables.md").write_text("\n".join(lines), encoding="utf-8")
print("\n".join(lines), flush=True)
print("\noutputs written to", OUT, flush=True)
print("total seconds:", round(timing["total_seconds"], 1), flush=True)
