"""V5 preregistered stress test of the frozen btc_multi_signal v1 model.

Resumable per variant: each variant writes stress/variants/<name>.parquet atomically and
is skipped if that file already exists. One variant at a time, n_jobs=4, below-normal
process priority.
"""

import argparse
import ctypes
import json
import shutil
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import evaluate as ev  # noqa: E402
import features as ft  # noqa: E402
import gates as gt  # noqa: E402
import pipeline as pl  # noqa: E402
import train as tr  # noqa: E402

RESEARCH = Path("D:/RTB-Flow/results/multi_signal")
HERE = Path(__file__).resolve().parent

# Ordered fast-first so early resumable evidence exists if the job is interrupted.
VARIANTS = [
    ("percentile_window_120d", dict(kind="pct", window=720)),
    ("percentile_window_240d", dict(kind="pct", window=1440)),
    ("ridge_alpha_2000", dict(kind="ridge_alpha", alpha=2000.0)),
    ("ridge_alpha_12500", dict(kind="ridge_alpha", alpha=12500.0)),
    ("feat_window_45d", dict(kind="feat_w", W=1080)),
    ("feat_window_90d", dict(kind="feat_w", W=2160)),
    ("train_last_24m", dict(kind="train24")),
    ("targets_12_36_96_purge97", dict(kind="targets")),
    ("trees_depth_3_leaves_7", dict(kind="gbm", max_depth=3, num_leaves=7)),
    ("trees_depth_5_leaves_20", dict(kind="gbm", max_depth=5, num_leaves=20)),
]


def log(*a):
    print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), *a, flush=True)


def set_low_priority():
    try:
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.SetPriorityClass.restype = wintypes.BOOL
        ok = k32.SetPriorityClass(k32.GetCurrentProcess(), 0x4000)  # BELOW_NORMAL
        log("priority below-normal set:", bool(ok))
    except Exception as e:  # pragma: no cover - non-Windows fallback
        log("priority warning:", repr(e))


def N_series(arr, t):
    s = pd.Series(arr, index=t)
    return (s / s.rolling(1440, min_periods=168).std()).to_numpy()


def signal_from_preds(t, ridge, gbm, horizons):
    out = []
    for h in horizons:
        out.append(N_series(ridge[h], t))
        gmean = pd.DataFrame(np.vstack(gbm[h])).mean(axis=0, skipna=True).to_numpy()
        out.append(N_series(gmean, t))
    return np.mean(out, axis=0)


def save_variant(path, t, idx, signal, pc, position, preds):
    n = len(t)
    data = {"signal": np.asarray(signal, dtype=float)}
    pc_full = np.full(n, np.nan)
    pc_full[idx] = pc
    pos_full = np.full(n, np.nan)
    pos_full[idx] = position
    data["pc"] = pc_full
    data["position"] = pos_full
    for k, v in preds.items():
        data[k] = np.asarray(v, dtype=float)
    df = pd.DataFrame(data, index=t)
    tmp = path.with_suffix(".tmp.parquet")
    df.to_parquet(tmp)
    tmp.replace(path)


def load_variant(path, idx, n):
    df = pd.read_parquet(path)
    if len(df) != n:
        raise RuntimeError(f"bad cached variant shape {path}: {df.shape}")
    signal = df["signal"].to_numpy()
    pc = df["pc"].to_numpy()[idx]
    pos = df["position"].to_numpy()[idx]
    if not np.isfinite(pos).any():
        raise RuntimeError(f"cached variant has no position: {path}")
    return signal, pc, pos


def compute_variant(name, spec, ctx, out_dir):
    t = ctx["t"]
    z = ctx["z"]
    idx = ctx["idx"]
    av = ctx["av_full"][idx]
    Q = ctx["Q"]
    kind = spec["kind"]
    preds = {}
    horizons = (8, 24, 72)
    window = 1080

    if kind == "feat_w":
        A_v, Bp_v, Dm_v, _, vol_v, _, _ = ft.build_features(
            z, RESEARCH / "dom_hourly.parquet", W=spec["W"]
        )
        XX = pd.concat([Bp_v, Dm_v], axis=1)
        M = XX.to_numpy()
        M0 = np.nan_to_num(M)
        ridge, gbm = {}, {}
        for h in horizons:
            y = ctx["Y"][h]
            ok = ft.ok_mask_for(A_v, y)
            t0 = time.time()
            ridge[h] = tr.fit_ridge(M0, y.to_numpy(), t, ok, alpha=5000.0, purge_hours=73,
                                    month_starts=tr.MONTH_STARTS)
            gbm[h] = tr.fit_gbm(M, y.to_numpy(), t, ok, purge_hours=73,
                                month_starts=tr.MONTH_STARTS, seeds=5, n_jobs=4)
            log(f"  {name} h={h} done in {time.time() - t0:.1f}s")
            preds[f"ridge_{h}"] = ridge[h]
            for s in range(5):
                preds[f"gbm{s}_{h}"] = gbm[h][s]
        signal = signal_from_preds(t, ridge, gbm, horizons)

    elif kind == "ridge_alpha":
        XX = ctx["base_dom"]
        M0 = np.nan_to_num(XX.to_numpy())
        ridge = {}
        for h in horizons:
            y = ctx["Y"][h]
            ok = ft.ok_mask_for(ctx["A"], y)
            t0 = time.time()
            ridge[h] = tr.fit_ridge(M0, y.to_numpy(), t, ok, alpha=spec["alpha"],
                                    purge_hours=73, month_starts=tr.MONTH_STARTS)
            log(f"  {name} h={h} ridge done in {time.time() - t0:.1f}s")
            preds[f"ridge_{h}"] = ridge[h]
        gbm = {h: [Q[f"base_dom|{h}|gbm{s}"].to_numpy() for s in range(5)] for h in horizons}
        signal = signal_from_preds(t, ridge, gbm, horizons)

    elif kind == "gbm":
        XX = ctx["base_dom"]
        M = XX.to_numpy()
        params = {"max_depth": spec["max_depth"], "num_leaves": spec["num_leaves"]}
        gbm = {}
        for h in horizons:
            y = ctx["Y"][h]
            ok = ft.ok_mask_for(ctx["A"], y)
            t0 = time.time()
            gbm[h] = tr.fit_gbm(M, y.to_numpy(), t, ok, gbm_params=params, purge_hours=73,
                                month_starts=tr.MONTH_STARTS, seeds=5, n_jobs=4)
            log(f"  {name} h={h} gbm done in {time.time() - t0:.1f}s")
            for s in range(5):
                preds[f"gbm{s}_{h}"] = gbm[h][s]
        ridge = {h: Q[f"base_dom|{h}|ridge"].to_numpy() for h in horizons}
        signal = signal_from_preds(t, ridge, gbm, horizons)

    elif kind == "train24":
        XX = ctx["base_dom"]
        M = XX.to_numpy()
        M0 = np.nan_to_num(M)
        ridge, gbm = {}, {}
        for h in horizons:
            y = ctx["Y"][h]
            ok = ft.ok_mask_for(ctx["A"], y)
            t0 = time.time()
            ridge[h] = tr.fit_ridge(M0, y.to_numpy(), t, ok, alpha=5000.0, purge_hours=73,
                                    month_starts=tr.MONTH_STARTS, train_months=24)
            gbm[h] = tr.fit_gbm(M, y.to_numpy(), t, ok, purge_hours=73,
                                month_starts=tr.MONTH_STARTS, train_months=24,
                                seeds=5, n_jobs=4)
            log(f"  {name} h={h} done in {time.time() - t0:.1f}s")
            preds[f"ridge_{h}"] = ridge[h]
            for s in range(5):
                preds[f"gbm{s}_{h}"] = gbm[h][s]
        signal = signal_from_preds(t, ridge, gbm, horizons)

    elif kind == "targets":
        hz = (12, 36, 96)
        Yn = ft.build_targets(z, t, ctx["vol"], hz)
        XX = ctx["base_dom"]
        M = XX.to_numpy()
        M0 = np.nan_to_num(M)
        ridge, gbm = {}, {}
        for h in hz:
            y = Yn[h]
            ok = ft.ok_mask_for(ctx["A"], y)
            t0 = time.time()
            ridge[h] = tr.fit_ridge(M0, y.to_numpy(), t, ok, alpha=5000.0, purge_hours=97,
                                    month_starts=tr.MONTH_STARTS)
            gbm[h] = tr.fit_gbm(M, y.to_numpy(), t, ok, purge_hours=97,
                                month_starts=tr.MONTH_STARTS, seeds=5, n_jobs=4)
            log(f"  {name} h={h} done in {time.time() - t0:.1f}s")
            preds[f"ridge_{h}"] = ridge[h]
            for s in range(5):
                preds[f"gbm{s}_{h}"] = gbm[h][s]
        signal = signal_from_preds(t, ridge, gbm, hz)

    elif kind == "pct":
        signal = ctx["signal_base_dom"]
        window = spec["window"]

    else:
        raise ValueError(kind)

    pc = pl.percentile_at_decisions(signal, t, idx, window=window, min_obs=180)
    position = ev.twelve_rule_position(pc, av)
    return signal, pc, position, preds


def concentration_result(x, position, t_idx):
    x5 = ev.remove_episodes(x, position, n_best=5, n_worst=0)
    a5, s5, d5 = ev.stats(x5)
    qt = (t_idx.year.to_numpy() * 4 + t_idx.quarter.to_numpy())
    uniq = np.unique(qt)
    sums = {int(q): float(x[qt == q].sum()) for q in uniq}
    best_q = max(sums, key=sums.get)
    xq = x.copy()
    xq[qt == best_q] = 0.0
    aq, sq, dq = ev.stats(xq)
    return {
        "annual_after_removing_5_best_episodes": float(a5),
        "sharpe_after_removing_5_best_episodes": float(s5),
        "drawdown_after_removing_5_best_episodes": float(d5),
        "annual_after_removing_best_quarter": float(aq),
        "sharpe_after_removing_best_quarter": float(sq),
        "drawdown_after_removing_best_quarter": float(dq),
        "best_quarter_sum_bps": float(sums[best_q]),
        "best_quarter": int(best_q),
        "pass": bool(gt.gate_concentration(a5, aq)),
    }


def stationary_bootstrap(x, mean_block=120, n_draws=10000, length=2190, seed=20261224,
                         chunk=500):
    x = np.asarray(x, dtype=float)
    n = len(x)
    rng = np.random.default_rng(seed)
    p_reset = 1.0 / mean_block
    anns = np.empty(n_draws)
    dds = np.empty(n_draws)
    done = 0
    while done < n_draws:
        m = min(chunk, n_draws - done)
        I = np.empty((m, length), dtype=np.int64)
        I[:, 0] = rng.integers(0, n, size=m)
        for tt in range(1, length):
            reset = rng.random(m) < p_reset
            new = rng.integers(0, n, size=m)
            I[:, tt] = np.where(reset, new, (I[:, tt - 1] + 1) % n)
        draws = x[I]
        anns[done:done + m] = draws.mean(axis=1) * ev.AN / 100.0
        cu = np.cumsum(draws, axis=1)
        peak = np.maximum.accumulate(np.maximum(cu, 0.0), axis=1)
        dds[done:done + m] = (peak - cu).max(axis=1) / 100.0
        done += m
    return anns, dds


def pct_summary(a):
    a = np.asarray(a, dtype=float)
    return {
        "p5": float(np.percentile(a, 5)),
        "p25": float(np.percentile(a, 25)),
        "p50": float(np.percentile(a, 50)),
        "p75": float(np.percentile(a, 75)),
        "p95": float(np.percentile(a, 95)),
        "mean": float(a.mean()),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(RESEARCH / "stress"))
    args = ap.parse_args()
    out_dir = Path(args.out)
    var_dir = out_dir / "variants"
    var_dir.mkdir(parents=True, exist_ok=True)
    set_low_priority()
    log("protocol hash", (RESEARCH / "PROTOCOL_V5_STRESS.sha256").read_text().strip())
    shutil.copyfile(HERE / "DECISIONS.md", out_dir / "DECISIONS.md")
    log("DECISIONS copied to output", out_dir / "DECISIONS.md")

    z = np.load(RESEARCH / "hourly.npz")
    Q = pd.read_parquet(RESEARCH / "pred_v3.parquet")
    t = Q.index
    n = len(t)
    idx, i1 = pl.decision_indices(t, "2024-01-01", "2026-12-15")
    nx = np.r_[idx[1:], i1]
    av_full = pl.vol_scale(z)
    R, fu = ev.period_returns_funding(z["o5"], z["F"], idx, nx, offset=1)
    log("window decisions", len(idx), "i1", i1, "n", n)

    # Base frozen model (pred_v3 base_dom) with the clean pipeline.
    signal_base_dom = pl.signal_v3(Q, "base_dom")
    base = pl.evaluate_signal(signal_base_dom, z, t, idx, i1, window=1080, cost_bps=6.5,
                              offset=1, av_full=av_full)
    p_base = base["position"]
    x_base = base["pnl"]
    base_annual, base_sharpe, base_dd = ev.stats(x_base)
    yr_base = t[idx].year.to_numpy()
    log(f"base frozen: annual={base_annual:.4f} sharpe={base_sharpe:.4f} dd={base_dd:.4f}")

    ctx = dict(z=z, Q=Q, t=t, n=n, idx=idx, i1=i1, nx=nx, av_full=av_full,
               signal_base_dom=signal_base_dom)
    # Base feature matrices (W=1440) and targets built once.
    t0 = time.time()
    A, Bp, Dm, t_feat, vol, tb, ts = ft.build_features(z, RESEARCH / "dom_hourly.parquet", W=1440)
    assert (t_feat == t).all()
    base_dom = pd.concat([Bp, Dm], axis=1)
    ctx.update(
        A=A, base_dom=base_dom, vol=vol,
        Y=ft.build_targets(z, t, vol, (8, 24, 72)),
    )
    log(f"base features built in {time.time() - t0:.1f}s; shape {base_dom.shape}")

    # --- Variants, one at a time, resumable ---
    variant_signals = {}
    for name, spec in VARIANTS:
        path = var_dir / f"{name}.parquet"
        if path.exists():
            signal, pc, pos = load_variant(path, idx, n)
            log(f"variant {name}: loaded cached {path}")
            variant_signals[name] = (signal, pc, pos)
            continue
        t0 = time.time()
        log(f"variant {name}: start {spec}")
        signal, pc, pos, preds = compute_variant(name, spec, ctx, out_dir)
        save_variant(path, t, idx, signal, pc, pos, preds)
        log(f"variant {name}: saved in {time.time() - t0:.1f}s")
        variant_signals[name] = (signal, pc, pos)

    # --- Gates ---
    gates = {}

    # G1 late entry
    late1 = pl.evaluate_signal(signal_base_dom, z, t, idx, i1, window=1080, cost_bps=6.5,
                               offset=2, av_full=av_full)
    late4 = pl.evaluate_signal(signal_base_dom, z, t, idx, i1, window=1080, cost_bps=6.5,
                               offset=5, av_full=av_full)
    a1, s1, d1 = ev.stats(late1["pnl"])
    a4, s4, d4 = ev.stats(late4["pnl"])
    gates["G1_late_entry"] = {
        "description": "same decisions executed 1 h and 4 h later (entry/exit/funding shifted)",
        "annual_frozen": float(base_annual),
        "late_1h": {"annual": float(a1), "sharpe": float(s1), "drawdown": float(d1),
                    "ratio_to_frozen_annual": float(a1 / base_annual)},
        "late_4h": {"annual": float(a4), "sharpe": float(s4), "drawdown": float(d4)},
        "thresholds": {"late_1h": ">= 0.70 * frozen annual",
                       "late_4h": "> 0"},
        "pass": bool(gt.gate_late(base_annual, a1, a4)),
    }
    log("G1", gates["G1_late_entry"]["pass"], a1, a4)

    # G2 cost 13 bps
    x13 = ev.pnl_series(p_base, R, fu, cost_bps=13.0)
    a13, s13, d13 = ev.stats(x13)
    gates["G2_cost_13bps"] = {
        "description": "13 bps per unit change of position plus funding",
        "annual": float(a13), "sharpe": float(s13), "drawdown": float(d13),
        "thresholds": {"annual": ">= 8", "sharpe": ">= 0.5"},
        "pass": bool(gt.gate_cost(a13, s13)),
    }
    log("G2", gates["G2_cost_13bps"]["pass"], a13, s13)

    # G3 concentration
    conc = concentration_result(x_base, p_base, t[idx])
    gates["G3_concentration"] = {
        "description": "zero the net result of the 5 best episodes; separately the best calendar quarter",
        "n_episodes": int(len(ev.episode_slices(p_base))),
        **conc,
        "thresholds": {"after_5_best_episodes": "annual > 0", "after_best_quarter": "annual > 0"},
    }
    log("G3", gates["G3_concentration"]["pass"],
        conc["annual_after_removing_5_best_episodes"],
        conc["annual_after_removing_best_quarter"])

    # G4 nearby settings
    variant_metrics = {}
    for name, spec in VARIANTS:
        signal, pc, pos = variant_signals[name]
        xv = ev.pnl_series(pos, R, fu, cost_bps=6.5)
        av_, sv_, dv_ = ev.stats(xv)
        variant_metrics[name] = {
            "spec": spec,
            "annual": float(av_), "sharpe": float(sv_), "drawdown": float(dv_),
            "sharpe_ge_0.5": bool(sv_ >= 0.5),
        }
        log(f"G4 variant {name}: annual={av_:.3f} sharpe={sv_:.3f}")
    sharpes = [variant_metrics[name]["sharpe"] for name, _ in VARIANTS]
    gates["G4_nearby_settings"] = {
        "description": "ten one-change variants, 5 seeds, frozen otherwise",
        "variants": variant_metrics,
        "n_variants": len(VARIANTS),
        "n_with_sharpe_ge_0.5": int(sum(s >= 0.5 for s in sharpes)),
        "median_sharpe": float(np.median(sharpes)),
        "thresholds": {"n_sharpe_ge_0.5": ">= 8 of 10", "median_sharpe": ">= 0.8"},
        "pass": bool(gt.gate_nearby(sharpes)),
    }
    log("G4", gates["G4_nearby_settings"]["pass"], gates["G4_nearby_settings"]["median_sharpe"])

    # G5 market state
    labels, state_ret = ev.market_state_labels(z["pc"], idx, lookback=1440, up=0.15, down=-0.15)
    state_annuals, state_counts, state_detail = {}, {}, {}
    for st in ("up", "down", "sideways"):
        mask = labels == st
        cnt = int(mask.sum())
        state_counts[st] = cnt
        if cnt > 0:
            ann_st, sh_st, dd_st = ev.stats(x_base[mask])
            state_annuals[st] = float(ann_st)
            state_detail[st] = {"n_decisions": cnt, "share": float(cnt / len(idx)),
                                "annual": float(ann_st), "sharpe": float(sh_st),
                                "drawdown": float(dd_st),
                                "mean_ret_60d": float(state_ret[mask].mean())}
        else:
            state_annuals[st] = 0.0
            state_detail[st] = {"n_decisions": 0, "share": 0.0}
    gates["G5_market_state"] = {
        "description": "past 60-day BTC return known at decision: up > +15%, down < -15%, sideways otherwise",
        "states": state_detail,
        "state_annuals": state_annuals,
        "state_counts": state_counts,
        "thresholds": {"positive_states": ">= 2 of 3", "worst_populated_state": ">= -10 annualized"},
        "pass": bool(gt.gate_market_state(state_annuals, state_counts)),
    }
    log("G5", gates["G5_market_state"]["pass"], state_annuals, state_counts)

    # G6 versus holding BTC
    p_btc = np.ones(len(idx))
    x_btc = ev.pnl_series(p_btc, R, fu, cost_bps=6.5)  # one entry cost on first decision
    ab, sb, db = ev.stats(x_btc)
    dates = t[idx].normalize().to_numpy()
    ds_strat, d_u = ev.daily_sums(x_base, dates)
    ds_btc, d_b2 = ev.daily_sums(x_btc, dates)
    assert np.array_equal(d_u, d_b2)
    alpha, se_alpha, t_alpha, beta = ev.newey_west_alpha(ds_strat, ds_btc, lags=10)
    gates["G6_versus_holding_btc"] = {
        "description": "long 1x BTC, funding paid, one entry cost, same window",
        "strategy": {"annual": float(base_annual), "sharpe": float(base_sharpe),
                     "drawdown": float(base_dd)},
        "btc": {"annual": float(ab), "sharpe": float(sb), "drawdown": float(db),
                "entry_cost_bps": 6.5, "leverage": 1.0},
        "alpha_daily_bps": float(alpha), "alpha_se_nw10": float(se_alpha),
        "alpha_t_nw10_one_sided": float(t_alpha), "beta_daily": float(beta),
        "n_daily_obs": int(len(ds_strat)),
        "nw_lags": 10,
        "thresholds": {"sharpe": "> BTC Sharpe", "alpha_t": ">= 1.65"},
        "pass": bool(gt.gate_vs_btc(base_sharpe, sb, t_alpha)),
    }
    log("G6", gates["G6_versus_holding_btc"]["pass"], base_sharpe, sb, t_alpha)

    passed = sum(1 for g in gates.values() if g["pass"])
    verdict = gt.verdict(passed)
    log("VERDICT", verdict, f"{passed}/6")

    # --- Descriptives ---
    desc = {}
    ep_slices = ev.episode_slices(p_base)
    x_b10 = ev.remove_episodes(x_base, p_base, n_best=10, n_worst=0)
    a_, s_, d_ = ev.stats(x_b10)
    desc["remove_best_10_episodes"] = {"annual": float(a_), "sharpe": float(s_),
                                       "drawdown": float(d_), "n_episodes": int(len(ep_slices))}
    x_bw = ev.remove_episodes(x_base, p_base, n_best=5, n_worst=5)
    a_, s_, d_ = ev.stats(x_bw)
    desc["remove_best_and_worst_5_episodes"] = {"annual": float(a_), "sharpe": float(s_),
                                                "drawdown": float(d_)}

    p_long = np.maximum(p_base, 0.0)
    p_short = np.minimum(p_base, 0.0)
    x_long = ev.pnl_series(p_long, R, fu, cost_bps=6.5)
    x_short = ev.pnl_series(p_short, R, fu, cost_bps=6.5)
    a_, s_, d_ = ev.stats(x_long)
    desc["long_side_only"] = {"annual": float(a_), "sharpe": float(s_), "drawdown": float(d_),
                              "mean_abs_position": float(np.abs(p_long).mean())}
    a_, s_, d_ = ev.stats(x_short)
    desc["short_side_only"] = {"annual": float(a_), "sharpe": float(s_), "drawdown": float(d_),
                               "mean_abs_position": float(np.abs(p_short).mean())}

    k = float(np.std(x_base) / np.std(x_btc))
    x_vm = k * x_btc
    a_, s_, d_ = ev.stats(x_vm)
    desc["volatility_matched_btc"] = {
        "exposure_k_in_sample": k, "annual": float(a_), "sharpe": float(s_),
        "drawdown": float(d_),
        "note": "in-sample constant exposure k = std(strategy 4h pnl) / std(BTC 4h net), descriptive only",
    }

    log("descriptive: stationary block bootstrap (10,000 draws) ...")
    t0 = time.time()
    bs_ann, bs_dd = stationary_bootstrap(x_base, mean_block=120, n_draws=10000, length=2190,
                                         seed=20261224)
    desc["stationary_block_bootstrap"] = {
        "mean_block_days": 20.0, "mean_block_decisions": 120, "n_draws": 10000,
        "length_decisions": 2190, "length_years": 1.0, "seed": 20261224,
        "annual_return_pct": {**pct_summary(bs_ann),
                              "prob_le_0": float((bs_ann <= 0).mean())},
        "max_drawdown_pct": {**pct_summary(bs_dd),
                             "prob_ge_26_3": float((bs_dd >= 26.3).mean())},
        "seconds": float(time.time() - t0),
    }
    log("bootstrap done in", round(time.time() - t0, 1), "s")

    # No-DOM version through G1-G3
    signal_base = pl.signal_v3(Q, "base")
    nd = pl.evaluate_signal(signal_base, z, t, idx, i1, window=1080, cost_bps=6.5,
                            offset=1, av_full=av_full)
    p_nd = nd["position"]
    x_nd = nd["pnl"]
    and_, snd_, dnd_ = ev.stats(x_nd)
    nd_late1 = pl.evaluate_signal(signal_base, z, t, idx, i1, window=1080, cost_bps=6.5,
                                  offset=2, av_full=av_full)
    nd_late4 = pl.evaluate_signal(signal_base, z, t, idx, i1, window=1080, cost_bps=6.5,
                                  offset=5, av_full=av_full)
    nd_a1, nd_s1, nd_d1 = ev.stats(nd_late1["pnl"])
    nd_a4, nd_s4, nd_d4 = ev.stats(nd_late4["pnl"])
    nd_13 = ev.stats(ev.pnl_series(p_nd, R, fu, cost_bps=13.0))
    nd_conc = concentration_result(x_nd, p_nd, t[idx])
    desc["no_dom_through_G1_G3"] = {
        "base": {"annual": float(and_), "sharpe": float(snd_), "drawdown": float(dnd_)},
        "G1_late": {
            "late_1h_annual": float(nd_a1), "late_1h_ratio": float(nd_a1 / and_),
            "late_4h_annual": float(nd_a4),
            "pass": bool(gt.gate_late(and_, nd_a1, nd_a4)),
        },
        "G2_cost_13bps": {
            "annual": float(nd_13[0]), "sharpe": float(nd_13[1]), "drawdown": float(nd_13[2]),
            "pass": bool(gt.gate_cost(nd_13[0], nd_13[1])),
        },
        "G3_concentration": nd_conc,
    }

    # No-DOM model on 2021-2023 (pred_real 'all')
    Q_real = pd.read_parquet(RESEARCH / "pred_real.parquet")
    sig_real = pl.signal_real(Q_real, "all")
    idx21, i1_21 = pl.decision_indices(t, "2021-01-01", "2024-01-01")
    rx = pl.evaluate_signal(sig_real, z, t, idx21, i1_21, window=1080, cost_bps=6.5,
                            offset=1, av_full=av_full)
    xr = rx["pnl"]
    ar, sr, dr = ev.stats(xr)
    yr21 = t[idx21].year.to_numpy()
    desc["no_dom_2021_2023"] = {
        "source": "pred_real.parquet columns all_{8,24,72}_{ridge,gbm}",
        "window": ["2021-01-01", "2024-01-01"],
        "n_decisions": int(len(idx21)),
        "annual": float(ar), "sharpe": float(sr), "drawdown": float(dr),
        "years": {int(y): float(ev.stats(xr[yr21 == y])[0]) for y in (2021, 2022, 2023)},
    }

    base_years = {int(y): float(ev.stats(x_base[yr_base == y])[0])
                  for y in (2024, 2025, 2026)}
    results = {
        "protocol": {
            "source": str(RESEARCH / "PROTOCOL_V5_STRESS.md"),
            "sha256": "b51438e166741728506071dee0563f62662a9104f71a71deb74168aff3f753f7",
            "sealed_sha256_file": str(RESEARCH / "PROTOCOL_V5_STRESS.sha256"),
        },
        "choices_file": str(out_dir / "DECISIONS.md"),
        "window": {"start": "2024-01-01", "stop": "2026-12-15",
                   "n_decisions": int(len(idx)), "decision_hours": 4,
                   "execution_minutes_after_decision_hour": 5,
                   "cost_bps": 6.5, "annualization_periods": ev.AN},
        "base_frozen": {
            "annual": float(base_annual), "sharpe": float(base_sharpe),
            "drawdown": float(base_dd), "years": base_years,
            "mean_abs_position": float(np.abs(p_base).mean()),
            "mean_position": float(p_base.mean()),
            "turnover_per_year": float(np.abs(np.diff(p_base, prepend=0.0)).sum() / len(p_base) * ev.AN),
        },
        "reproduction": json.loads((out_dir / "reproduction.json").read_text(encoding="utf-8")),
        "gates": gates,
        "gates_passed": int(passed),
        "verdict": verdict,
        "descriptives": desc,
    }
    (out_dir / "stress_results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    log("wrote", out_dir / "stress_results.json")


if __name__ == "__main__":
    main()
