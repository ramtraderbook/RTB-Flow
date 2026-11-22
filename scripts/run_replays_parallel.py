"""run_replays_parallel.py -- run independent fresh Replay Nautilus backtests in parallel.

Each strategy runs in its OWN process through ``scripts/run_backtest_nautilus.py``
with its own engine state and output directory, without splitting a replay.
This can improve batch throughput, not the runtime of one strategy.

What it never does: split ONE replay into time chunks. Indicators, positions
and orders carry state across days, so a chunked replay is not the same
simulation.

Usage::

    .venv-nautilus/Scripts/python.exe scripts/run_replays_parallel.py \
        --strategies momentum_long vpoc_4h_breakout_long trapped_squeeze_long \
        --from 2026-01-01 --to 2026-10-26 --workers 12 \
        --output results/batch_2026 -- --capital 1000 --leverage 5

Pass replay options after ``--`` using their full names. Writes a new output
root with one sub-directory per strategy plus ``summary.json``. Exits 0 if
every replay succeeded, 1 if a replay failed, or 2 for invalid batch input.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
import threading
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RUNNER = PROJECT_ROOT / "scripts" / "run_backtest_nautilus.py"
FORBIDDEN_PASSTHROUGH = ("--strategy", "--output", "--from", "--to", "--use-nautilus-cache")
STRATEGY_STEM = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL"} | {f"{p}{n}" for p in ("COM", "LPT") for n in range(10)}


def available_memory_gib() -> tuple[str, float | None]:
    """Return available physical memory, or an explicitly unavailable probe."""
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD),
                            *[(name, ctypes.c_ulonglong) for name in
                              ("total_phys", "avail_phys", "total_page", "avail_page",
                               "total_virtual", "avail_virtual", "avail_extended")]]
            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return "windows", status.avail_phys / 2**30
        elif sys.platform.startswith("linux"):
            with open('/proc/meminfo', encoding='ascii') as source:
                for line in source:
                    if line.startswith('MemAvailable:'):
                        return 'linux', int(line.split()[1]) / 2**20
    except (OSError, ValueError, IndexError, AttributeError):
        pass
    return 'unavailable', None


def default_workers(n_runs: int) -> int:
    """Limit default concurrency; CPU count does not predict memory headroom."""
    return min(n_runs, os.cpu_count() or 1, 2)


def build_command(strategy: str, date_from: str, date_to: str, out_dir: Path, extra: list[str]) -> list[str]:
    return [sys.executable, str(RUNNER), "--strategy", strategy, "--from", date_from, "--to", date_to,
            "--output", str(out_dir), *extra]


def _summarize(strategy: str, out_dir: Path, returncode: int, elapsed: float, stderr: str) -> dict:
    entry = {"strategy": strategy, "exit_code": returncode, "status": "ERROR" if returncode else "OK",
             "elapsed_s": round(elapsed, 1), "output_dir": str(out_dir)}
    metrics_path = out_dir / "metrics.json"
    if returncode == 0:
        try:
            m = json.loads(metrics_path.read_text(encoding="utf-8"))
            if not isinstance(m, dict) or not all((out_dir / name).is_file() for name in ("trades.json", "equity.json")):
                raise ValueError("incomplete replay artifacts")
        except (OSError, ValueError) as exc:
            entry.update(status="ERROR", error_tail=f"Replay output not usable: {exc}")
        else:
            for key in ("total_trades", "total_pnl", "win_rate", "exit_model", "execution_mode", "result_class",
                        "days_requested", "days_covered", "days_missing"):
                entry[key] = m.get(key)
            if m.get("result_class") == "BLOCKED":
                entry["status"] = "BLOCKED"
            elif m.get("days_missing"):
                entry["status"] = "PARTIAL"
    else:
        entry["error_tail"] = stderr[-1500:].strip() or f"exit code {returncode}, see run.log"
    return entry


class ChildManager:
    """Serialize cancellation with process creation so no child starts afterwards."""

    def __init__(self):
        self.lock = threading.Lock()
        self.cancelled = False
        self.active = set()

    def start(self, command, **kwargs):
        with self.lock:
            if self.cancelled:
                return None
            child = subprocess.Popen(command, **kwargs)
            self.active.add(child)
            return child

    def discard(self, child):
        with self.lock:
            self.active.discard(child)

    def cancel(self):
        with self.lock:
            self.cancelled = True
            children = list(self.active)
            for child in children:
                try:
                    child.terminate()
                except OSError:
                    pass
        deadline = time.monotonic() + 2
        for child in children:
            try:
                child.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                try:
                    child.kill()
                except OSError:
                    pass


def run_one(strategy: str, date_from: str, date_to: str, root: Path, extra: list[str],
            manager: ChildManager | None = None) -> dict:
    out_dir = root / strategy
    env = os.environ.copy()
    # A standalone batch must not claim or publish to its caller's Lab run.
    for key in ("RTB_FRESH_ARTIFACT_DIR", "RTB_FRESH_STARTED_AT_NS", "RTB_FRESH_GENERATION_ID"):
        env.pop(key, None)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(PROJECT_ROOT), env.get("PYTHONPATH"))))
    started = time.perf_counter()
    try:
        out_dir.mkdir()
        with (out_dir / "run.log").open("wb") as log:
            manager = manager or ChildManager()
            proc = manager.start(build_command(strategy, date_from, date_to, out_dir, extra),
                                 env=env, stdout=log, stderr=subprocess.STDOUT)
            if proc is None:
                return {"strategy": strategy, "exit_code": None, "status": "CANCELLED",
                        "elapsed_s": round(time.perf_counter() - started, 1), "output_dir": str(out_dir)}
            try:
                proc.wait()
            finally:
                manager.discard(proc)
        tail = ""
        if proc.returncode:
            with (out_dir / "run.log").open("rb") as log:
                log.seek(-min(log.seek(0, os.SEEK_END), 1500), os.SEEK_END)
                tail = log.read().decode("utf-8", errors="replace")
        return _summarize(strategy, out_dir, proc.returncode, time.perf_counter() - started, tail)
    except OSError as exc:
        return {"strategy": strategy, "exit_code": None, "status": "ERROR",
                "elapsed_s": round(time.perf_counter() - started, 1), "output_dir": str(out_dir),
                "error_tail": str(exc)}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    extra: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, extra = argv[:cut], argv[cut + 1:]
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--strategies", nargs="+", required=True, help="Strategy names (YAML stems).")
    parser.add_argument("--from", dest="date_from", required=True)
    parser.add_argument("--to", dest="date_to", required=True)
    parser.add_argument("--workers", type=int, default=None, help="Parallel processes (default: up to 2).")
    parser.add_argument("--output", required=True, help="New output directory; one sub-directory per strategy.")
    parser.add_argument("--worker-ram-gib", type=float, default=3.0, help="Estimated RAM per replay in GiB (default: 3).")
    parser.add_argument("--reserve-ram-gib", type=float, default=2.0, help="Free RAM reserve in GiB (default: 2).")
    parser.add_argument("--memory-settle-s", type=float, default=120.0, help="Reserve growth for recently admitted workers (default: 120 seconds).")
    parser.add_argument("--no-memory-guard", action="store_true", help="Disable memory admission control.")
    args = parser.parse_args(argv)
    if any(not STRATEGY_STEM.fullmatch(s) or s.upper() in WINDOWS_DEVICES for s in args.strategies):
        parser.error("strategy names must be YAML stems using letters, digits, underscores or hyphens")
    if len({s.casefold() for s in args.strategies}) != len(args.strategies):
        parser.error("duplicate strategy names")
    for token in extra:
        flag = token.split("=", 1)[0]
        if flag.startswith("--") and any(name.startswith(flag) for name in FORBIDDEN_PASSTHROUGH):
            parser.error(f"{flag} is not allowed after --; use full replay option names")
    if args.workers is not None and args.workers < 1:
        parser.error("--workers must be >= 1")
    if not math.isfinite(args.worker_ram_gib) or args.worker_ram_gib <= 0:
        parser.error("--worker-ram-gib must be finite and > 0")
    if not math.isfinite(args.reserve_ram_gib) or args.reserve_ram_gib < 0:
        parser.error("--reserve-ram-gib must be finite and >= 0")
    if not math.isfinite(args.memory_settle_s) or args.memory_settle_s < 0:
        parser.error("--memory-settle-s must be finite and >= 0")
    workers = min(args.workers or default_workers(len(args.strategies)), len(args.strategies))
    root = Path(args.output).absolute()
    try:
        root.mkdir(parents=True)
    except OSError as exc:
        parser.error(f"cannot create a new output directory: {exc}")
    started = time.perf_counter()
    manager = ChildManager()
    pool = ThreadPoolExecutor(max_workers=workers)
    futures = {}
    pending = set()
    admitted_at = {}
    next_index = 0
    memory_waits = {}
    wait_started = None
    guard = {"enabled": not args.no_memory_guard, "worker_ram_gib": args.worker_ram_gib,
             "reserve_ram_gib": args.reserve_ram_gib, "memory_settle_s": args.memory_settle_s,
             "required_gib": args.worker_ram_gib * 1.3 + args.reserve_ram_gib,
             "probe": "not_probed", "throttled": False, "wait_s": 0.0}
    probe_unavailable = False
    if guard['enabled']:
        probe, available = available_memory_gib()
        probe_unavailable = available is None
        guard['probe'] = 'unavailable' if probe_unavailable else probe
    interrupted = False
    try:
        while True:
            while len(pending) < workers and next_index < len(args.strategies):
                if guard['enabled']:
                    probe, available = available_memory_gib()
                    probe_unavailable |= available is None
                    guard['probe'] = 'unavailable' if probe_unavailable else probe
                    now = time.monotonic()
                    young = sum(now - admitted_at[f] < args.memory_settle_s for f in pending)
                    required = guard['required_gib'] + young * args.worker_ram_gib
                    # Always permit one replay for forward progress, as before.
                    if pending and (available is None or available < required):
                        guard['throttled'] = True
                        if wait_started is None:
                            wait_started = time.perf_counter()
                        break
                s = args.strategies[next_index]
                next_index += 1
                if wait_started is not None:
                    elapsed = time.perf_counter() - wait_started
                    memory_waits[s] = elapsed
                    guard['wait_s'] += elapsed
                    wait_started = None
                future = pool.submit(run_one, s, args.date_from, args.date_to, root, extra, manager)
                futures[s] = future
                pending.add(future)
                admitted_at[future] = time.monotonic()
            if not pending:
                break
            # A bounded wait lets Windows dispatch SIGINT before any replenishment.
            done, pending = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
            for future in done:
                admitted_at.pop(future, None)
    except KeyboardInterrupt:
        interrupted = True
        manager.cancel()
        for future in futures.values():
            future.cancel()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    results = [futures[s].result() if s in futures and not futures[s].cancelled() else
               {"strategy": s, "exit_code": None, "status": "CANCELLED", "elapsed_s": 0,
                "output_dir": str(root / s)} for s in args.strategies]
    if wait_started is not None:
        elapsed = time.perf_counter() - wait_started
        memory_waits[args.strategies[next_index]] = elapsed
        guard['wait_s'] += elapsed
    for result in results:
        result['memory_wait_s'] = round(memory_waits.get(result['strategy'], 0.0), 3)
    guard['wait_s'] = round(guard['wait_s'], 3)
    wall = time.perf_counter() - started
    summary = {"memory_guard": guard, "date_from": args.date_from, "date_to": args.date_to, "workers": workers, "passthrough": extra,
               "wall_s": round(wall, 1), "sum_of_run_s": round(sum(r["elapsed_s"] for r in results), 1),
               "runs": sorted(results, key=lambda r: r["strategy"])}
    (root / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for r in summary["runs"]:
        print(f"{r['status']:<9} {r['strategy']:<45} {r['elapsed_s']:>8.1f}s "
              f"trades={r.get('total_trades')} pnl={r.get('total_pnl')} "
              f"days={r.get('days_covered')}/{r.get('days_requested')} missing={r.get('days_missing')}")
    if guard['throttled']:
        print(f"MEMORY_THROTTLED wait_s={guard['wait_s']}")
    if probe_unavailable:
        print("MEMORY_PROBE_UNAVAILABLE: memory headroom unknown; guard admits at most one replay")
    print(f"wall={summary['wall_s']}s sum_of_runs={summary['sum_of_run_s']}s workers={workers}")
    return 130 if interrupted else (0 if all(r["status"] == "OK" for r in results) else 1)


if __name__ == "__main__":
    raise SystemExit(main())
