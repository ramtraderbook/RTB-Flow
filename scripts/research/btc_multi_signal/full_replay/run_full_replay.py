"""Resumable full-history replay orchestrator (P1/P2 btc_multi_signal v1).

Stages are atomic/idempotent:
  plan -> downloads (monthly zips, resumable) -> local ticks -> sparse proof
  -> Nautilus replays P1/P2 (existing unmodified runner) -> stats -> RESULT.

Runs below-normal priority and refuses to write outside its output directory.
"""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[4]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.research.btc_multi_signal.full_replay import build_ticks as bt

DATA_DIR = Path("D:/RTB-Flow/results/multi_signal")
OUT_ROOT = DATA_DIR / "full_replay"
TICKS_DIR = OUT_ROOT / "ticks"
STATE_DIR = OUT_ROOT / "state"
LOG_DIR = OUT_ROOT / "logs"
TICKS_STATE = TICKS_DIR / "progress.json"
LOCAL_START = "2025-11-01"
LOCAL_AGG_DIR = Path("D:/RTB-Flow/data/btcusdt/aggTrades")
FUNDING_PATH = Path("D:/RTB-Flow/results/research_data/btcusdt/funding_rates_2020_2026.json")
PROD_PY = Path("D:/RTB-Flow/.venv-nautilus/Scripts/python.exe")
RESEARCH_PY = Path("D:/RTB-Flow/results/multi_signal/venv/Scripts/python.exe")

VERSIONS = {
    "P1": {
        "manifest": OUT_ROOT / "P1" / "schedule_manifest.json",
        "from": "2021-01-01",
        "to": "2024-01-01",
        "years": [2021, 2022, 2023],
        "klines": OUT_ROOT / "P1" / "klines",
    },
    "P2": {
        "manifest": OUT_ROOT / "P2" / "schedule_manifest.json",
        "from": "2024-01-01",
        "to": "2026-12-15",
        "years": [2024, 2025, 2026],
        "klines": OUT_ROOT / "P2" / "klines",
    },
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def set_below_normal_and_verify() -> int:
    try:
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.SetPriorityClass.restype = wintypes.BOOL
        k32.GetPriorityClass.argtypes = [wintypes.HANDLE]
        k32.GetPriorityClass.restype = wintypes.DWORD
        handle = k32.GetCurrentProcess()
        k32.SetPriorityClass(handle, 0x4000)  # BELOW_NORMAL_PRIORITY_CLASS
        cls = int(k32.GetPriorityClass(handle))
        if cls != 0x4000:
            raise RuntimeError(f"priority verification failed: {cls}")
        return cls
    except Exception:
        return -1


def _log_fn(log_path: Path):
    log_path.parent.mkdir(parents=True, exist_ok=True)

    def log(message: str) -> None:
        line = f"{utc_now()} {message}\n"
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()

    return log


def _ms_iso(ms: int) -> str:
    return datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _ms_date(ms: int) -> str:
    return _ms_iso(ms)[:10]


def _utc_ms(text: str) -> int:
    dt = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(round(dt.timestamp() * 1000.0))


def _max_abs_target_delta(rows) -> float:
    prev = 0.0
    worst = 0.0
    for row in rows:
        worst = max(worst, abs(float(row.target) - prev))
        prev = float(row.target)
    return max(worst, 1.0)


def _choose_proof_days(rows, years: list[int]) -> dict[str, list[str]]:
    by_day: dict[str, list[int]] = {}
    for row in rows:
        by_day.setdefault(_ms_date(int(row.execution_time_ms)), []).append(
            int(row.execution_time_ms)
        )
    out: dict[str, list[str]] = {}
    for year in years:
        days = sorted(d for d in by_day if d.startswith(f"{year:04d}-"))
        if len(days) < 3:
            raise RuntimeError(f"not enough event days in {year} for sparse proof")
        out[str(year)] = days[:3]
    return out


def build_plan() -> dict[str, Any]:
    """Compute needed days, event times and proof days from both verified schedules."""
    from backend_nautilus.analysis.multi_signal.schedule import load_verified_schedule
    from backend_nautilus.analysis.multi_signal.replay import EXECUTION_DELAY_MS

    schedules = {}
    rows_by_version = {}
    max_deltas = {}
    for version, cfg in VERSIONS.items():
        rows = load_verified_schedule(cfg["manifest"])
        rows_by_version[version] = rows
        schedules[version] = rows
        max_deltas[version] = _max_abs_target_delta(rows)

    needed_by_version = {
        "P1": bt.days_in_window(VERSIONS["P1"]["from"], VERSIONS["P1"]["to"]),
        "P2": bt.days_in_window(VERSIONS["P2"]["from"], VERSIONS["P2"]["to"]),
    }
    needed_days = sorted(set(needed_by_version["P1"]) | set(needed_by_version["P2"]))
    needed_set = set(needed_days)
    events_by_day: dict[str, list[int]] = {d: [] for d in needed_days}
    for version, rows in rows_by_version.items():
        cfg = VERSIONS[version]
        for row in rows:
            day = _ms_date(int(row.execution_time_ms))
            if day in needed_set:
                events_by_day[day].append(int(row.execution_time_ms))
        start_ms = _utc_ms(cfg["from"]) + EXECUTION_DELAY_MS
        start_day = _ms_date(start_ms)
        if start_day in needed_set:
            events_by_day[start_day].append(start_ms)
    for day in events_by_day:
        events_by_day[day] = sorted(set(events_by_day[day]))

    proof_by_version = {}
    for version, rows in rows_by_version.items():
        proof_by_version[version] = _choose_proof_days(rows, VERSIONS[version]["years"])
    proof_days = sorted(
        {d for by_year in proof_by_version.values() for days in by_year.values() for d in days}
    )
    missing_proof = [d for d in proof_days if d not in needed_set]
    if missing_proof:
        raise RuntimeError(f"proof days outside needed window: {missing_proof}")

    download_months: dict[str, list[str]] = {}
    local_days: list[str] = []
    for day in needed_days:
        if day < LOCAL_START:
            download_months.setdefault(day[:7], []).append(day)
        else:
            local_days.append(day)

    return {
        "schema": "btc_multi_signal_full_replay_plan_v1",
        "versions": {
            v: {
                "window": {"start": VERSIONS[v]["from"], "end_inclusive": VERSIONS[v]["to"]},
                "schedule_rows": len(rows_by_version[v]),
                "max_abs_target_delta": max_deltas[v],
                "proof_days_by_year": proof_by_version[v],
            }
            for v in VERSIONS
        },
        "needed_days": needed_days,
        "events_by_day": events_by_day,
        "proof_days": proof_days,
        "proof_days_by_version": proof_by_version,
        "download_months": download_months,
        "local_days": local_days,
        "max_delta_global": max(1.0, max(max_deltas.values())),
        "notional": 100_000.0,
    }


def stage_plan(log) -> dict:
    plan = build_plan()
    TICKS_DIR.mkdir(parents=True, exist_ok=True)
    target = TICKS_DIR / "plan.json"
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(plan, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    log(
        f"plan needed_days={len(plan['needed_days'])} months={len(plan['download_months'])} "
        f"local_days={len(plan['local_days'])} proof_days={plan['proof_days']} "
        f"max_delta={plan['max_delta_global']}"
    )
    return plan


def load_plan() -> dict:
    path = TICKS_DIR / "plan.json"
    if not path.exists():
        return stage_plan(_log_fn(LOG_DIR / "downloads.log"))
    return json.loads(path.read_text(encoding="utf-8"))


def stage_downloads(plan: dict, log, *, max_months: int | None = None) -> None:
    months = sorted(plan["download_months"].keys())
    events_by_day = plan["events_by_day"]
    proof_days = set(plan["proof_days"])
    notional = float(plan["notional"])
    max_delta = float(plan["max_delta_global"])
    progress = bt.load_progress(TICKS_STATE)
    pending = bt.pending_months(months, progress)
    log(f"downloads: total_months={len(months)} pending={len(pending)}")
    processed = 0
    for month in pending:
        if max_months is not None and processed >= max_months:
            log(f"downloads: max_months={max_months} reached")
            return
        result = bt.process_downloaded_month(
            month,
            needed_days=plan["download_months"][month],
            events_by_day=events_by_day,
            proof_days=proof_days,
            out_dir=TICKS_DIR,
            state_path=TICKS_STATE,
            downloads_dir=TICKS_DIR / "_downloads",
            guard_root=OUT_ROOT,
            notional=notional,
            max_delta=max_delta,
            log=log,
        )
        processed += 1
        log(f"downloads: month {month} {result.get('status')}")
    # Local days (>= 2025-11-01) read directly from the read-only repo data dir.
    local_days = plan["local_days"]
    local_manifest = TICKS_DIR / "local_manifest.json"
    if not local_manifest.exists():
        info = bt.process_local_days(
            local_agg_dir=LOCAL_AGG_DIR,
            days=local_days,
            events_by_day=events_by_day,
            proof_days=proof_days,
            out_dir=TICKS_DIR,
            notional=notional,
            max_delta=max_delta,
            log=log,
        )
        local_manifest.write_text(
            json.dumps({"local_days": len(local_days), **info}, sort_keys=True, indent=2)
            + "\n",
            encoding="utf-8",
        )
        log(f"downloads: local done {info}")
    else:
        log("downloads: local already done")


def run_subprocess(cmd: list[str], log_path: Path, log) -> int:
    log("exec: " + " ".join(str(x) for x in cmd))
    with log_path.open("a", encoding="utf-8") as fh:
        proc = subprocess.Popen(
            cmd,
            cwd=PROJECT_ROOT,
            stdin=subprocess.DEVNULL,
            stdout=fh,
            stderr=fh,
            creationflags=0x4000 | 0x08000000,
        )
        log(f"child pid={proc.pid}")
        rc = proc.wait()
    log(f"child exit={rc}")
    return rc


def stage_proof(version: str, plan: dict, log) -> None:
    out = OUT_ROOT / version / "sparse_proof.json"
    if out.exists():
        log(f"proof {version} already done")
        return
    cfg = VERSIONS[version]
    cmd = [
        str(PROD_PY), "-B",
        str(PROJECT_ROOT / "scripts/research/btc_multi_signal/full_replay/prove_sparse_years.py"),
        "--version", version,
        "--manifest", str(cfg["manifest"]),
        "--agg-dir", str(TICKS_DIR),
        "--out", str(out),
    ]
    rc = run_subprocess(cmd, LOG_DIR / f"proof_{version}.log", log)
    if rc != 0:
        raise RuntimeError(f"sparse proof {version} failed rc={rc}")
    proof = json.loads(out.read_text(encoding="utf-8"))
    if not proof.get("all_identical"):
        raise RuntimeError(f"sparse proof {version} not identical")


def stage_replay(version: str, plan: dict, log) -> None:
    done_marker = OUT_ROOT / version / "replay_done.json"
    if done_marker.exists():
        log(f"replay {version} already done")
        return
    cfg = VERSIONS[version]
    cmd = [
        str(PROD_PY), "-B",
        str(PROJECT_ROOT / "scripts/research/btc_multi_signal/run_nautilus_replay.py"),
        "--manifest", str(cfg["manifest"]),
        "--agg-dir", str(TICKS_DIR),
        "--klines-dir", str(cfg["klines"]),
        "--funding", str(FUNDING_PATH),
        "--out", str(OUT_ROOT / version),
        "--from", cfg["from"],
        "--to", cfg["to"],
        "--prove-sparse-days", "3",
    ]
    rc = run_subprocess(cmd, LOG_DIR / f"replay_{version}.log", log)
    if rc != 0:
        raise RuntimeError(f"replay {version} failed rc={rc}")
    marker = {"version": version, "finished_utc": utc_now(), "runner_exit": rc}
    tmp = done_marker.with_name(done_marker.name + ".tmp")
    tmp.write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, done_marker)
    log(f"replay {version} done")


def stage_stats(log) -> None:
    marker = OUT_ROOT / "stats_done.json"
    if marker.exists():
        log("stats already done")
        return
    cmd = [
        str(RESEARCH_PY), "-B",
        str(PROJECT_ROOT / "scripts/research/btc_multi_signal/full_replay/build_stats.py"),
    ]
    rc = run_subprocess(cmd, LOG_DIR / "stats.log", log)
    if rc != 0:
        raise RuntimeError(f"stats failed rc={rc}")
    marker.write_text(json.dumps({"finished_utc": utc_now()}, indent=2) + "\n", encoding="utf-8")
    log("stats done")


def stage_result(log) -> None:
    marker = OUT_ROOT / "result_done.json"
    if marker.exists():
        log("result already done")
        return
    cmd = [
        str(RESEARCH_PY), "-B",
        str(PROJECT_ROOT / "scripts/research/btc_multi_signal/full_replay/build_result.py"),
    ]
    rc = run_subprocess(cmd, LOG_DIR / "result.log", log)
    if rc != 0:
        raise RuntimeError(f"result failed rc={rc}")
    marker.write_text(json.dumps({"finished_utc": utc_now()}, indent=2) + "\n", encoding="utf-8")
    log("result done")


def run_all(stages: list[str], *, max_months: int | None = None) -> int:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    log = _log_fn(LOG_DIR / "run.log")
    priority = set_below_normal_and_verify()
    log(f"run start pid={os.getpid()} priority_class={priority} (0x4000=below normal)")
    try:
        plan = load_plan()
        if "plan" in stages:
            plan = stage_plan(log)
        if "downloads" in stages:
            stage_downloads(plan, log, max_months=max_months)
        if "proof" in stages:
            for version in ("P1", "P2"):
                stage_proof(version, plan, log)
        if "replay" in stages:
            for version in ("P1", "P2"):
                stage_replay(version, plan, log)
        if "stats" in stages:
            stage_stats(log)
        if "result" in stages:
            stage_result(log)
        log("DONE")
        return 0
    except Exception as exc:  # noqa: BLE001
        log(f"FAILED {type(exc).__name__}: {exc}")
        return 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Full-history multi-signal replay orchestrator")
    parser.add_argument(
        "--stage",
        default="all",
        choices=["all", "plan", "downloads", "proof", "replay", "stats", "result"],
    )
    parser.add_argument("--max-months", type=int, default=None)
    args = parser.parse_args(argv)
    stages = (
        ["plan", "downloads", "proof", "replay", "stats", "result"]
        if args.stage == "all"
        else [args.stage]
    )
    return run_all(stages, max_months=args.max_months)


if __name__ == "__main__":
    raise SystemExit(main())
