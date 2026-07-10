"""Sample backend RSS + scheduler health once a minute into a CSV.

Purpose: produce the post-fix RSS curve for the heap-leak validation run.
The pre-fix baseline (VPS) climbed ~1.3 GB in 31 min from a fresh process and
tripped the 2500 MB recycle threshold repeatedly. A flat curve here is the
claim under test.

Reads the backend PID from the supervisor state file so it always tracks the
CURRENT backend, including across a recycle (pid change => new_pid column).
"""

from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = r"C:\Users\ramir\Desktop\RTB-Flow-v1.0\.worktrees\heap-leak"
STATE_CANDIDATES = [
    os.path.join(ROOT, "logs", "supervisor_state.json"),
    os.path.join(ROOT, "logs", "supervisor.state"),
    os.path.join(ROOT, "logs", "supervisor.json"),
]
OUT_CSV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "rss_curve.csv")
INTERVAL_S = 60.0


def backend_pid() -> int | None:
    for path in STATE_CANDIDATES:
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        pid = data.get("backend_pid")
        if isinstance(pid, int) and pid > 0:
            return pid
    return None


def rss_mb(pid: int) -> float | None:
    """WorkingSet64 via PowerShell — same measurement the supervisor uses."""
    try:
        out = subprocess.run(
            [
                "powershell", "-NoProfile", "-Command",
                f"$p = Get-Process -Id {pid} -ErrorAction SilentlyContinue; "
                f"if ($p) {{ $p.WorkingSet64 }} else {{ '' }}",
            ],
            capture_output=True, text=True, timeout=20,
        ).stdout.strip()
        return int(out) / (1024 * 1024) if out else None
    except (subprocess.SubprocessError, ValueError):
        return None


def get_json(path: str, timeout: float = 5.0):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:8000{path}", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return None


DIFF_DIR = os.path.join(ROOT, "data", "btcusdt", "depth_l2_raw", "diff")
CKPT_DIR = os.path.join(ROOT, "data", "btcusdt", "depth_l2_raw", "checkpoint")


def shard_count(root_dir: str) -> int:
    """Cuántos shards hay en disco: cada flush escribe exactamente uno."""
    total = 0
    try:
        for day in os.listdir(root_dir):
            day_path = os.path.join(root_dir, day)
            if os.path.isdir(day_path):
                total += sum(1 for f in os.listdir(day_path) if f.endswith(".parquet"))
    except OSError:
        return -1
    return total


FIELDS = [
    "ts", "elapsed_min", "pid", "rss_mb",
    "sched_avg_ms", "sched_max_ms", "sched_cycles",
    "hf_running", "l2_running", "l2_diffs", "l2_ckpts",
    "diff_shards", "ckpt_shards", "dropped_diff", "pending_diff",
    "backend_up",
]


def main() -> None:
    started = time.time()
    new_file = not os.path.exists(OUT_CSV)
    with open(OUT_CSV, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        if new_file:
            w.writeheader()
            fh.flush()
        while True:
            pid = backend_pid()
            rss = rss_mb(pid) if pid else None
            sched = get_json("/api/scheduler/stats") or {}
            hf = get_json("/api/recorder/depth-hf/status") or {}
            l2 = get_json("/api/recorder/depth-l2-raw/status") or {}
            row = {
                "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                "elapsed_min": round((time.time() - started) / 60.0, 1),
                "pid": pid or "",
                "rss_mb": round(rss, 1) if rss is not None else "",
                "sched_avg_ms": sched.get("avg_cycle_ms", ""),
                "sched_max_ms": sched.get("max_cycle_ms", ""),
                "sched_cycles": sched.get("cycles_total", ""),
                "hf_running": hf.get("running", ""),
                "l2_running": l2.get("running", ""),
                "l2_diffs": l2.get("current_session_diffs", ""),
                "l2_ckpts": l2.get("current_session_checkpoints", ""),
                "diff_shards": shard_count(DIFF_DIR),
                "ckpt_shards": shard_count(CKPT_DIR),
                "dropped_diff": l2.get("dropped_diff_count", ""),
                "pending_diff": l2.get("pending_diff_count", ""),
                "backend_up": bool(sched),
            }
            w.writerow(row)
            fh.flush()
            time.sleep(INTERVAL_S)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
