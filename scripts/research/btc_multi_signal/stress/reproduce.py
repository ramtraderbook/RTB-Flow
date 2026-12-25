"""Reproduce the frozen model: one retrained month vs frozen predictions + headline."""

import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import evaluate as ev  # noqa: E402
import features as ft  # noqa: E402
import pipeline as pl  # noqa: E402
import train as tr  # noqa: E402

RESEARCH = Path("D:/RTB-Flow/results/multi_signal")


def main():
    t_start = time.time()
    z = np.load(RESEARCH / "hourly.npz")
    Q = pd.read_parquet(RESEARCH / "pred_v3.parquet")
    t = Q.index
    n = len(t)

    t0 = time.time()
    A, Bp, Dm, t_feat, vol, tb, ts = ft.build_features(z, RESEARCH / "dom_hourly.parquet", W=1440)
    assert (t_feat == t).all()
    print(f"features built in {time.time() - t0:.1f}s: A={A.shape} Bp={Bp.shape} Dm={Dm.shape}", flush=True)
    assert A.shape[1] == 88 and Bp.shape[1] == 101 and Dm.shape[1] == 31

    # --- Retrain base_dom for one test month and compare with frozen predictions ---
    base_dom = pd.concat([Bp, Dm], axis=1)
    M = base_dom.to_numpy()
    M0 = np.nan_to_num(M)
    m = pd.Timestamp("2024-01-01")
    te = (t > m) & (t <= m + pd.offsets.MonthBegin(1))
    Y = ft.build_targets(z, t, vol, (8, 24, 72))
    diffs = {}
    for h in (8, 24, 72):
        y = Y[h]
        yv = y.to_numpy()
        ok = ft.ok_mask_for(A, y)
        t1 = time.time()
        pr = tr.fit_ridge(M0, yv, t, ok, alpha=5000.0, purge_hours=73, month_starts=[m])
        pg = tr.fit_gbm(M, yv, t, ok, purge_hours=73, month_starts=[m], seeds=5, n_jobs=4)
        print(f"  month 2024-01 h={h}: ridge+5gbm in {time.time() - t1:.1f}s", flush=True)
        diffs[f"base_dom|{h}|ridge"] = float(np.nanmax(np.abs(pr[te] - Q.loc[te, f"base_dom|{h}|ridge"].to_numpy())))
        for s in range(5):
            col = f"base_dom|{h}|gbm{s}"
            diffs[col] = float(np.nanmax(np.abs(pg[s][te] - Q.loc[te, col].to_numpy())))

    max_diff = max(diffs.values())
    print("one-month max abs prediction difference (base_dom, 2024-01):", max_diff)
    for k, v in diffs.items():
        if v > 1e-10:
            print("  diff", k, v)

    # --- Headline reproduction on the frozen base_dom predictions ---
    sig = pl.signal_v3(Q, "base_dom")
    idx, i1 = pl.decision_indices(t, "2024-01-01", "2026-12-15")
    res = pl.evaluate_signal(sig, z, t, idx, i1, window=1080, cost_bps=6.5, offset=1)
    x = res["pnl"]
    annual, sharpe, dd = ev.stats(x)
    yr = t[idx].year
    years = {int(y): ev.stats(x[yr == y])[0] for y in (2024, 2025, 2026)}
    published = dict(annual=19.3, sharpe=1.32, dd=26.3, y2024=28, y2025=1, y2026=29)
    # Full-precision values of the reference code (v4avg.py), captured read-only before
    # any stress computation; clean code must match these (and they round to 19.3, 1.32,
    # 26.3, 28/1/29 at the reference's printed precision).
    reference_exact = dict(
        annual=19.320595475925682,
        sharpe=1.3163464994955492,
        drawdown=26.290560457592147,
        y2024=28.40827301448646,
        y2025=1.190851915968119,
        y2026=28.77825760314196,
    )
    exact_diffs = dict(
        annual=abs(annual - reference_exact["annual"]),
        sharpe=abs(sharpe - reference_exact["sharpe"]),
        drawdown=abs(dd - reference_exact["drawdown"]),
        y2024=abs(years[2024] - reference_exact["y2024"]),
        y2025=abs(years[2025] - reference_exact["y2025"]),
        y2026=abs(years[2026] - reference_exact["y2026"]),
    )
    max_exact_diff = max(exact_diffs.values())
    rounded_match = (
        round(annual, 1) == published["annual"]
        and round(sharpe, 2) == published["sharpe"]
        and round(dd, 1) == published["dd"]
        and round(years[2024]) == published["y2024"]
        and round(years[2025]) == published["y2025"]
        and round(years[2026]) == published["y2026"]
    )
    decimal_tol_ok = (
        abs(annual - published["annual"]) <= 0.1
        and abs(sharpe - published["sharpe"]) <= 0.1
        and abs(dd - published["dd"]) <= 0.1
    )
    tol_ok = bool(max_exact_diff <= 1e-9 and rounded_match and decimal_tol_ok)
    out = dict(
        n_decisions=int(len(idx)),
        annual=annual,
        sharpe=sharpe,
        drawdown=dd,
        years=years,
        published=published,
        reference_exact=reference_exact,
        exact_diffs=exact_diffs,
        max_exact_diff=max_exact_diff,
        rounded_match=bool(rounded_match),
        decimal_tolerance_ok=bool(decimal_tol_ok),
        reproduction_ok=tol_ok,
        one_month="2024-01",
        max_abs_prediction_diff=max_diff,
        prediction_diffs=diffs,
        seconds=time.time() - t_start,
    )
    print(json.dumps(out, indent=2))
    out_dir = RESEARCH / "stress"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "reproduction.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    if not tol_ok:
        raise SystemExit("reproduction outside tolerance: STOP")
    return out


if __name__ == "__main__":
    main()
