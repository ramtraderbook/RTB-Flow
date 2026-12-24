"""Parity on real data: (A) live code path versus research, (B) live versus archive inputs."""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import numpy as np
import pandas as pd

import cli
import ms_core as core
import ms_inputs as inputs
from ms_inputs import HOUR, T0

ROOT = Path(__file__).resolve().parents[4]
ARRAYS = ("pc", "hi", "lo", "T", "ext", "F", "M", "o5", "lev", "wk")


def _max_relative(a: np.ndarray, b: np.ndarray) -> dict:
    both = np.isfinite(a) & np.isfinite(b)
    diff = np.abs(a - b)[both] / np.maximum(np.abs(b[both]), 1.0)
    return {"max_rel_diff": float(diff.max()) if diff.size else 0.0,
            "nan_mismatch": int((np.isfinite(a) != np.isfinite(b)).sum())}


def _truncated(z: dict, dom: pd.DataFrame, q: dict, end: int):
    """Only what exists after `end` closed hours (an unfinished day has no levels)."""
    cut = {k: z[k][:end].copy() for k in ARRAYS[:-2]}
    days = -(-end // 24)
    cut["lev"], cut["wk"] = z["lev"][:days].copy(), z["wk"][:days].copy()
    if end % 24:
        cut["lev"][-1] = cut["wk"][-1] = np.nan
    quality = {k: q[k][:end] for k in ("trades_ok", "depth_ok", "klines_ok")}
    return cut, dom.iloc[:end], quality


def archive_parity(src, first: pd.Timestamp, last: pd.Timestamp) -> dict:
    """Walk every decision with inputs truncated at it, predicting only with saved models."""
    research = cli.research_predictions(src)
    base, base_dom = inputs.load_base(src)
    t_base = pd.date_range("2020-01-01", periods=len(base["pc"]), freq="h") + pd.Timedelta(hours=1)
    reference = core.run_rules(research, base["pc"], t_base)

    decisions = pd.date_range(first, last + pd.Timedelta(hours=20), freq="4h")
    # whole days, so the daily archive files are read; every decision truncates them again
    end = cli.hour_index(last + pd.Timedelta(days=1))
    cut = cli.hour_index(first - pd.Timedelta(days=1))
    z, dom, q = inputs.assemble(src, end, T0 + end * HOUR, cut=cut)

    arrays = {}
    for k in ARRAYS:
        rows = slice(cut // 24, len(z[k])) if k in ("lev", "wk") else slice(cut, end)
        arrays[k] = _max_relative(z[k][rows], base[k][rows])
    ref_dom = base_dom.reindex(range(cut, end))[dom.columns].to_numpy(float)
    arrays["dom"] = _max_relative(dom.iloc[cut:].to_numpy(float), ref_dom)

    seam = first - pd.Timedelta(hours=1)
    live = pd.DataFrame(columns=core.COLUMNS, dtype=float)
    previous, exposures, blocked_count = seam, {}, 0
    for decision in decisions:
        cz, cdom, cq = _truncated(z, dom, q, cli.hour_index(decision))
        built = core.build_features(cz, cdom)
        new, _ = cli.live_predictions(src, built, np.asarray(built.t > previous))
        live = pd.concat([live, new]) if len(live) else new
        previous = built.t[-1]
        Q = core.splice_predictions(research, live, built.t, seam)
        blocked = cli.blocked_decisions(built.t, cq, seam)
        blocked_count = int(blocked.sum())
        state = core.run_rules(Q, cz["pc"], built.t, blocked=blocked)
        assert built.t[state.idx[-1]] == decision
        exposures[decision] = float(state.exposure[-1])

    hours = live.index[live.index <= research.index[-1]]
    correlations = {c: float(np.corrcoef(live.loc[hours, c], research.loc[hours, c])[0, 1])
                    for c in core.COLUMNS}
    expected = pd.Series(reference.exposure, index=t_base[reference.idx]).loc[decisions]
    got = pd.Series(exposures)
    difference = float((got - expected).abs().max())
    worst = min(correlations.values())
    return {
        "window": [cli.iso(first), cli.iso(decisions[-1])],
        "decisions": len(decisions), "prediction_hours": len(hours),
        "rebuilt_from": cli.iso(t_base[cut] - pd.Timedelta(hours=1)),
        "min_prediction_correlation": worst,
        "max_abs_prediction_diff": float(
            (live.loc[hours] - research.loc[hours, core.COLUMNS]).abs().max().max()),
        "max_position_diff": difference,
        "position_changes_in_window": int(np.count_nonzero(np.diff(got.to_numpy()))),
        "exposure_range": [float(got.min()), float(got.max())],
        "blocked_decisions": blocked_count,
        "input_arrays_vs_research": arrays,
        "trades_sources": sorted(set(q["trades_source"][cut:].tolist())),
        "depth_sources": sorted(set(q["depth_source"][cut:].tolist())),
        "passed": bool(worst >= 0.999 and difference <= 1e-6),
    }


def rebuild_l2_rows(src, start: int, end: int) -> dict:
    """Hours the running service did not store, rebuilt with its own code, read-only."""
    package = types.ModuleType("backend_nautilus.hourly_flow")
    package.__path__ = [str(ROOT / "backend_nautilus/hourly_flow")]
    sys.path.insert(0, str(ROOT))
    sys.modules["backend_nautilus.hourly_flow"] = package  # skip the FastAPI import
    from backend_nautilus.hourly_flow.hour import build_hour

    cache = src.state / "parity" / "l2_hours.json"
    rows = {int(k): v for k, v in json.loads(cache.read_text()).items()} if cache.is_file() else {}
    stored = inputs.hourly_flow_rows(src, start, end)
    trade_cache: dict = {}
    for done, ts in enumerate(range(start, end, HOUR)):
        if ts in stored or ts in rows:
            continue
        rows[ts] = build_hour(src.data_root, ts, closed=True, trade_cache=trade_cache)
        core.write_json(cache, {str(k): v for k, v in rows.items()})
        if done % 12 == 0:
            print(f"l2 rebuild {inputs.day_name(ts)} hour {done}", file=sys.stderr, flush=True)
    return {ts: row for ts, row in rows.items() if start <= ts < end and ts not in stored}


def live_parity(src) -> dict:
    research = cli.research_predictions(src)
    base_len = len(inputs.load_base(src)[0]["pc"])
    start = T0 + base_len * HOUR
    now_ms = int(pd.Timestamp.now(tz="UTC").timestamp() * 1000)
    # last complete day for which Binance Vision has bookDepth
    end_ms = now_ms - now_ms % inputs.DAY
    while end_ms > start and inputs.vision_csv(src, "bookDepth", inputs.day_name(end_ms - 1)) is None:
        end_ms -= inputs.DAY
    end = (end_ms - T0) // HOUR

    archive_src = inputs.Sources(**{**_paths(src), "mode": "archive"})
    live_src = inputs.Sources(**{**_paths(src), "mode": "live",
                                 "rebuilt_rows": rebuild_l2_rows(src, start, end_ms)})
    runs = {}
    for name, source in (("archive", archive_src), ("live", live_src)):
        z, dom, q = inputs.assemble(source, end, end_ms)
        built = core.build_features(z, dom)
        seam = research.index[-1]
        preds, _ = cli.live_predictions(source, built, np.asarray(built.t > seam))
        Q = core.splice_predictions(research, preds, built.t, seam)
        blocked = cli.blocked_decisions(built.t, q, seam)
        state = core.run_rules(Q, z["pc"], built.t, blocked=blocked)
        ungated = core.run_rules(Q, z["pc"], built.t)
        hours = np.arange(base_len, end)
        runs[name] = dict(
            z=z, dom=dom, q=q, X=built.X.iloc[hours], preds=preds, state=state, ungated=ungated,
            blocked=int(blocked.sum()),
            pct=np.array([core.percentile_at(state.signal, built.t, i) for i in hours], float),
            t=built.t[hours], notes=source.notes)
    a, b = runs["archive"], runs["live"]

    groups = {}
    for group in core.GROUPS:
        names = [c for c in a["X"].columns if core.group_of(c) == group]
        x, y = a["X"][names].to_numpy(float), b["X"][names].to_numpy(float)
        both = np.isfinite(x) & np.isfinite(y)
        diff = np.abs(x - y)[both]
        worst = pd.DataFrame(np.where(both, np.abs(x - y), np.nan), columns=names).mean()
        groups[group] = {
            "features": len(names), "mean_abs_diff_z": float(diff.mean()),
            "p95_abs_diff_z": float(np.quantile(diff, .95)), "max_abs_diff_z": float(diff.max()),
            "nan_mismatch_share": float((np.isfinite(x) != np.isfinite(y)).mean()),
            "largest_mean_diff": {k: round(float(v), 3) for k, v in worst.nlargest(4).items()}}

    raw = {k: _max_relative(b["z"][k][base_len:], a["z"][k][base_len:])
           for k in ("pc", "T", "ext", "F", "M")}
    for p in inputs.BANDS:
        frames = [r["dom"].iloc[base_len:] for r in (a, b)]
        imbalance = [(f[f"b{p}"] - f[f"a{p}"]) / (f[f"b{p}"] + f[f"a{p}"]) for f in frames]
        size = [f[f"b{p}"] + f[f"a{p}"] for f in frames]
        raw[f"depth_{p}pct"] = {
            "live_over_archive_median": float((size[1] / size[0]).median()),
            "live_over_archive_p05_p95": [float(v) for v in (size[1] / size[0]).quantile([.05, .95])],
            "imbalance_mean_abs_diff": float((imbalance[0] - imbalance[1]).abs().mean()),
            "imbalance_correlation": float(imbalance[0].corr(imbalance[1]))}

    def difference(x, y):
        ok = np.isfinite(x) & np.isfinite(y)
        d = np.abs(x - y)[ok]
        return {"compared": int(ok.sum()), "mean": float(d.mean()) if d.size else None,
                "max": float(d.max()) if d.size else None}

    first_decision = len(a["state"].exposure) - int((a["t"].hour % 4 == 0).sum())
    positions = {}
    for kind in ("state", "ungated"):
        x, y = a[kind].exposure[first_decision:], b[kind].exposure[first_decision:]
        positions["gated" if kind == "state" else "ignoring_quality_gate"] = {
            "decisions": len(x), "differing": int((np.abs(x - y) > 1e-6).sum()),
            "max_abs_diff": float(np.abs(x - y).max()), "mean_abs_diff": float(np.abs(x - y).mean()),
            "archive_last": float(x[-1]), "live_last": float(y[-1])}
    signal = [r["state"].signal[base_len:end] for r in (a, b)]
    return {
        "window": [cli.iso(a["t"][0]), cli.iso(a["t"][-1])], "hours": len(a["t"]),
        "live_trades_sources": _count(b["q"]["trades_source"][base_len:]),
        "live_depth_sources": _count(b["q"]["depth_source"][base_len:]),
        "live_depth_status": _count(b["q"]["depth_status"][base_len:]),
        "live_missing_depth_hours": int((~b["q"]["depth_ok"][base_len:]).sum()),
        "blocked_decisions": {"archive": a["blocked"], "live": b["blocked"]},
        "raw_inputs_live_vs_archive": raw, "features_by_group": groups,
        "combined_signal_correlation": float(np.corrcoef(*signal)[0, 1]),
        "score_percentile_points": difference(a["pct"], b["pct"]),
        "positions": positions,
        "notes": sorted(set(a["notes"] + b["notes"])),
    }


def _paths(src) -> dict:
    return {k: getattr(src, k) for k in ("results", "research", "data_root", "hourly_flow", "state")}


def _count(values: np.ndarray) -> dict:
    names, number = np.unique(values, return_counts=True)
    return {str(k): int(v) for k, v in zip(names, number)}


def run(src, first: pd.Timestamp, last: pd.Timestamp, skip_live: bool) -> dict:
    report = {"archive": archive_parity(src, first, last)}
    report["live_inputs"] = None if skip_live else live_parity(src)
    return report
