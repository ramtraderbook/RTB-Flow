"""Small restart supervisor for the full-history replay (own copy of watch_v8.py).

Runs the orchestrator below-normal priority, restarts it on silent death, and
stops on DONE/FAILED or a STOP file. Logs pid and verified priority class.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

OUT = "D:/RTB-Flow/results/multi_signal/full_replay/"
WORK = "D:/RTB-Flow/.worktrees/ms-full-replay"
PY = "D:/RTB-Flow/.venv-nautilus/Scripts/python.exe"
RUNNER = "scripts/research/btc_multi_signal/full_replay/run_full_replay.py"


def log(message: str) -> None:
    os.makedirs(OUT + "logs", exist_ok=True)
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open(OUT + "logs/watch.log", "a", encoding="utf-8") as fh:
        fh.write(f"{ts} {message}\n")


def set_below_normal() -> int:
    try:
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        k32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.SetPriorityClass.restype = wintypes.BOOL
        k32.GetPriorityClass.argtypes = [wintypes.HANDLE]
        k32.GetPriorityClass.restype = wintypes.DWORD
        h = k32.GetCurrentProcess()
        k32.SetPriorityClass(h, 0x4000)
        return int(k32.GetPriorityClass(h))
    except Exception:
        return -1


def new_finished(offset: int) -> bool:
    path = OUT + "logs/run.log"
    if not os.path.exists(path):
        return False
    try:
        with open(path, "rb") as fh:
            fh.seek(offset)
            text = fh.read().decode("utf-8", errors="replace")
    except Exception:
        return False
    for ln in text.splitlines():
        s = ln.strip()
        if s.endswith(" DONE") or s == "DONE" or " FAILED" in s or s.startswith("FAILED"):
            return True
    return False


def main() -> int:
    stage = sys.argv[1] if len(sys.argv) > 1 else "all"
    extra = sys.argv[2:]
    cls = set_below_normal()
    os.makedirs(OUT + "logs", exist_ok=True)
    with open(OUT + "logs/watch.pid", "w", encoding="utf-8") as fh:
        fh.write(str(os.getpid()))
    log(
        f"watch start pid={os.getpid()} stage={stage} priority_class={cls} "
        f"verified={cls == 0x4000}"
    )
    fast = 0
    while not os.path.exists(OUT + "STOP") and fast < 4:
        path = OUT + "logs/run.log"
        offset = os.path.getsize(path) if os.path.exists(path) else 0
        t0 = time.time()
        with open(OUT + "logs/watch_out.log", "a", encoding="utf-8") as fh:
            p = subprocess.Popen(
                [PY, "-X", "utf8", "-B", RUNNER, "--stage", stage, *extra],
                cwd=WORK,
                stdin=subprocess.DEVNULL,
                stdout=fh,
                stderr=fh,
                creationflags=0x4000 | 0x08000000,
            )
            log(f"start child pid={p.pid}")
            rc = p.wait()
        elapsed = time.time() - t0
        log(f"child exit {rc} after {elapsed:.0f}s")
        if new_finished(offset):
            break
        fast = fast + 1 if elapsed < 120 else 0
        time.sleep(10)
    log("watch end")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
