#!/usr/bin/env python
"""Live, display-only btc_multi_signal v1 score. NOT approved for trading; sends no orders.

Run with the research venv (D:/RTB-Flow/results/multi_signal/venv):
  cli.py train [--month YYYY-MM] | score | parity --from D --to D | status
"""
from __future__ import annotations

import os
import sys

for _name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
              "NUMEXPR_NUM_THREADS", "ARROW_IO_THREADS"):
    os.environ[_name] = "6"

import argparse
import ctypes
import json
import time
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np
import pandas as pd
import pyarrow as pa

import ms_core as core
import ms_history
import ms_inputs as inputs
from ms_inputs import HOUR, T0

pa.set_cpu_count(6)


def below_normal_priority() -> None:
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32")
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.SetPriorityClass(kernel.GetCurrentProcess(), 0x00004000)
    else:
        os.nice(10)


def peak_memory_mb() -> float | None:
    if os.name != "nt":
        return None

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in (
                "peak", "working", "qpp", "qp", "qpnp", "qnp", "pagefile", "peak_pagefile")]

    counters = Counters(cb=ctypes.sizeof(Counters))
    kernel = ctypes.WinDLL("kernel32")
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    kernel.K32GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
    return round(counters.peak / 2**20)


def iso(ts) -> str:
    return pd.Timestamp(ts).strftime("%Y-%m-%dT%H:%M:%SZ")


def hour_index(ts: pd.Timestamp) -> int:
    """Number of hourly rows whose decision time is at or before `ts`."""
    return int((ts - pd.Timestamp("2020-01-01")) / pd.Timedelta(hours=1))


def research_predictions(src) -> pd.DataFrame:
    return pd.read_parquet(src.results / "pred_v3.parquet", columns=core.COLUMNS)


def live_predictions(src, built, mask: np.ndarray) -> tuple[pd.DataFrame, dict]:
    """Predict the masked hours with the saved model of each hour's month."""
    months = np.array([core.month_of(ts) for ts in built.t[mask]])
    frames, models = [], {}
    for month in dict.fromkeys(months):
        models[month] = core.load_models(src.state / "models", month, list(built.X.columns))
        frames.append(core.predict_month(models[month], built.X[mask][months == month]))
    live = pd.concat(frames) if frames else pd.DataFrame(columns=core.COLUMNS, dtype=float)
    return live, models


def blocked_decisions(t, q: dict, seam) -> np.ndarray:
    blocked = np.zeros(len(t), bool)
    for i in np.flatnonzero(np.asarray((t > seam) & (t.hour % 4 == 0))):
        blocked[i] = bool(core.gate(q["trades_ok"], q["depth_ok"], q["klines_ok"], i))
    return blocked


def quality(q: dict, reasons: list, notes: list) -> dict:
    i = len(q["trades_ok"]) - 1
    week = slice(max(0, i - 167), i + 1)
    flags: dict[str, int] = {}
    for hour, flag in q["flags"].items():
        if hour >= week.start:
            flags[flag] = flags.get(flag, 0) + 1
    used = int(q["positioning_ts"][i])
    close_ms = T0 + (i + 1) * HOUR

    def counts(values):
        names, number = np.unique(values[week], return_counts=True)
        return {str(k): int(v) for k, v in zip(names, number)}

    return {
        "not_available_reasons": reasons,
        "hours_missing_last_7d": {
            "trades": int((~q["trades_ok"][week]).sum()),
            "depth": int((~q["depth_ok"][week]).sum()),
            "klines": int((~q["klines_ok"][week]).sum()),
            "trades_or_depth": int((~(q["trades_ok"] & q["depth_ok"])[week]).sum())},
        "last_hour": {
            "trades_ok": bool(q["trades_ok"][i]), "klines_ok": bool(q["klines_ok"][i]),
            "depth_ok": bool(q["depth_ok"][i]), "trades_source": str(q["trades_source"][i]),
            "depth_source": str(q["depth_source"][i]), "depth_status": str(q["depth_status"][i])},
        "trades_sources_last_7d": counts(q["trades_source"]),
        "depth_sources_last_7d": counts(q["depth_source"]),
        "flagged_depth_hours_last_7d": flags,
        "positioning_age_minutes": None if used < 0 else round((close_ms - used) / 60_000, 1),
        "notes": notes,
    }


def score_context(src, now_ms: int):
    end = int((now_ms - T0) // HOUR)
    research = research_predictions(src)
    z, dom, q = inputs.assemble(src, end, now_ms)
    built = core.build_features(z, dom)
    t, i = built.t, end - 1
    seam = min(research.index[-1], t[-1])
    live, models = live_predictions(src, built, np.asarray(t > seam))
    Q = core.splice_predictions(research, live, t, seam)
    state = core.run_rules(Q, z["pc"], t, blocked=blocked_decisions(t, q, seam))

    month = core.month_of(t[i])
    models.setdefault(month, core.load_models(src.state / "models", month, list(built.X.columns)))
    reasons = core.gate(q["trades_ok"], q["depth_ok"], q["klines_ok"], i)
    percentile = None if reasons else core.percentile_at(state.signal, t, i)
    times = core.decision_times(t[i])
    d = int(state.idx[-1])
    decision_pct = state.pct[-1] * 100
    decided = bool(np.isfinite(decision_pct))
    now_rules = state.rules[:, -1]

    def number(value):
        return round(float(value), 4) if value is not None and np.isfinite(value) else "not_available"

    result = {
        "approved_for_trading": False,
        "warning": "research candidate, display only; not approved for paper or real money",
        "generated_at": iso(pd.Timestamp(now_ms, unit="ms")),
        "model_month": month,
        "model_train_end": models[month]["manifest"]["train_end"],
        "hour_ts": iso(t[i]),
        "score_status": "ok" if percentile is not None else "not_available",
        "score_percentile": number(percentile),
        "label": core.label(percentile),
        "decision_ts": iso(t[d]),
        "execution_ts": iso(times["execution"]),
        "decision_score_percentile": number(decision_pct),
        "decision_status": "applied" if decided else "held_no_data",
        "target_exposure": round(float(state.exposure[-1]), 6),
        "previous_exposure": round(float(state.exposure[-2]), 6),
        "rules": {"long": int((now_rules > 0).sum()), "short": int((now_rules < 0).sum()),
                  "flat": int((now_rules == 0).sum())},
        "next_decision_ts": iso(times["next"]),
        "contributions_ridge": None if percentile is None else core.contributions(
            models[month], built.X.to_numpy()[i], Q, i),
        "data_quality": quality(q, reasons, src.notes),
    }
    ctx = SimpleNamespace(
        t=t, z=z, dom=dom, q=q, built=built, Q=Q, state=state, models=models,
        month_status={name: "ok" for name in models},
        vol=ms_history.hourly_volatility(z["pc"]),
        generated_at=iso(pd.Timestamp(now_ms, unit="ms")), end=end, research=research,
    )
    return result, ctx


def score(src, now_ms: int) -> dict:
    return score_context(src, now_ms)[0]


def command_score(src, args) -> int:
    started = time.monotonic()
    now_ms = int(time.time() * 1000)
    result, ctx = score_context(src, now_ms)
    core.write_json(src.state / "score.json", result)
    row = {k: result[k] for k in (
        "decision_ts", "execution_ts", "generated_at", "decision_score_percentile",
        "decision_status", "target_exposure", "previous_exposure", "rules", "model_month",
        "approved_for_trading")}
    added = core.append_history(src.state / "history.jsonl", row)
    live_record = ms_history.history_record(ctx, ctx.end - 1, source="live")
    ms_history.merge_history(src.state / ms_history.MODEL_HISTORY_FILENAME, [live_record])
    history_map = ms_history.history_decisions(src.state / "history.jsonl")
    ms_history.update_positions(src, ctx, history_map, ctx.end,
                                window_hours=ms_history.DEFAULT_BACKFILL_HOURS)
    print(json.dumps(result, indent=2))
    print(f"history line added: {added}; {time.monotonic() - started:.1f}s; "
          f"peak RAM {peak_memory_mb()} MB")
    backfill_hours = getattr(args, "backfill_hours", 0) or 0
    if backfill_hours:
        summary = ms_history.backfill(src, now_ms, backfill_hours)
        print(json.dumps(summary, indent=2))
    return 0


def command_train(src, args) -> int:
    started = time.monotonic()
    now_ms = int(time.time() * 1000)
    month = args.month or pd.Timestamp(now_ms, unit="ms").strftime("%Y-%m")
    start = pd.Timestamp(f"{month}-01")
    end = hour_index(start)
    if end > (now_ms - T0) // HOUR:
        raise SystemExit(f"{month} has not started")
    z, dom, q = inputs.assemble(src, end, now_ms)
    built = core.build_features(z, dom)
    hashes = {name: core.sha256_file(src.results / name)
              for name in ("hourly.npz", "dom_hourly.parquet", "pred_v3.parquet")}
    cut = len(inputs.load_base(src)[0]["pc"])
    hashes["rebuilt_hours"] = max(0, end - cut)
    hashes["rebuilt_hours_missing_trades_or_depth"] = int(
        (~(q["trades_ok"] & q["depth_ok"]))[cut:].sum())
    manifest = core.train_month(built, month, src.state / "models", hashes)
    print(f"trained {month}: train_end {manifest['train_end']} rows {manifest['rows']} "
          f"features {len(manifest['features'])}; {time.monotonic() - started:.1f}s; "
          f"peak RAM {peak_memory_mb()} MB")
    return 0


def command_status(src, args) -> int:
    models = sorted((src.state / "models").glob("*/manifest.json"))
    for path in models:
        m = json.loads(path.read_text(encoding="utf-8"))
        print(f"model {m['month']}: train_end {m['train_end']} rows {m['rows']}")
    if not models:
        print("no models: run `train`")
    path = src.state / "score.json"
    if path.is_file():
        s = json.loads(path.read_text(encoding="utf-8"))
        print(f"last score {s['generated_at']}: hour {s['hour_ts']} {s['label']} "
              f"percentile {s['score_percentile']} target {s['target_exposure']} "
              f"(approved_for_trading={s['approved_for_trading']})")
    else:
        print("no score.json yet")
    history = src.state / "history.jsonl"
    count = len(history.read_text(encoding="utf-8").splitlines()) if history.is_file() else 0
    print(f"history decisions: {count}; state {src.state}")
    return 0


def command_backfill(src, args) -> int:
    started = time.monotonic()
    now_ms = int(time.time() * 1000)
    try:
        summary = ms_history.backfill(src, now_ms, args.hours)
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(summary, indent=2))
    print(f"backfill: {summary['filled']} hours filled; {time.monotonic() - started:.1f}s; "
          f"peak RAM {peak_memory_mb()} MB")
    return 0


def command_parity(src, args) -> int:
    import ms_parity

    started = time.monotonic()
    report = ms_parity.run(src, pd.Timestamp(args.from_), pd.Timestamp(args.to), args.skip_live)
    core.write_json(src.state / "parity" / "parity.json", report)
    print(json.dumps(report, indent=2))
    print(f"{time.monotonic() - started:.1f}s; peak RAM {peak_memory_mb()} MB")
    return 0 if report["archive"]["passed"] else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state-dir", type=Path, default=inputs.Sources.state)
    sub = parser.add_subparsers(dest="command", required=True)
    train = sub.add_parser("train", help="fit and save the models of one month (once a month)")
    train.add_argument("--month", help="YYYY-MM, default: current UTC month")
    score_parser = sub.add_parser(
        "score", help="update inputs, score, write score.json and history files")
    score_parser.add_argument(
        "--backfill-hours", nargs="?", const=ms_history.DEFAULT_BACKFILL_HOURS,
        default=0, type=ms_history.parse_backfill_hours, metavar="HOURS",
        help="also fill missing hourly history records of the last HOURS hours "
             f"(1..{ms_history.MAX_BACKFILL_HOURS}, default {ms_history.DEFAULT_BACKFILL_HOURS})")
    backfill = sub.add_parser(
        "backfill", help="fill missing last-7-day hourly history records (recalculated)")
    backfill.add_argument(
        "--hours", type=ms_history.parse_backfill_hours,
        default=ms_history.DEFAULT_BACKFILL_HOURS, metavar="HOURS",
        help=f"hours back to inspect (1..{ms_history.MAX_BACKFILL_HOURS}, "
             f"default {ms_history.DEFAULT_BACKFILL_HOURS})")
    parity = sub.add_parser("parity", help="live code path versus research, and live inputs")
    parity.add_argument("--from", dest="from_", required=True)
    parity.add_argument("--to", required=True)
    parity.add_argument("--skip-live", action="store_true",
                        help="skip the live-inputs versus archive-inputs comparison")
    sub.add_parser("status", help="saved models and last score")
    args = parser.parse_args(argv)
    below_normal_priority()
    src = inputs.Sources(state=args.state_dir)
    commands = {"train": command_train, "score": command_score, "backfill": command_backfill,
                "parity": command_parity, "status": command_status}
    try:
        return commands[args.command](src, args)
    except core.ModelMismatch as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
