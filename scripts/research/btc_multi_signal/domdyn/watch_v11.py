import ctypes
import os
import subprocess
import time
from datetime import datetime, timezone

OUT = "D:/RTB-Flow/results/multi_signal/domdyn/v11/"
WORK = "D:/RTB-Flow/.worktrees/ms-dom-dynamics"
PY = "D:/RTB-Flow/results/multi_signal/venv/Scripts/python.exe"
RUNNER = "scripts/research/btc_multi_signal/domdyn/run_v11.py"


def log(m):
    os.makedirs(OUT, exist_ok=True)
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open(OUT + "watch.log", "a", encoding="utf-8") as fh:
        fh.write(f"{ts} {m}\n")


def set_low_priority():
    try:
        k32 = ctypes.windll.kernel32
        k32.SetPriorityClass(k32.GetCurrentProcess(), 0x4000)
    except Exception:
        pass


def new_finished(offset):
    path = OUT + "run.log"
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
        if s.startswith("DONE") or s.startswith("FAILED"):
            return True
    return False


def main():
    set_low_priority()
    log(f"watch start pid={os.getpid()}")
    fast = 0
    while not os.path.exists(OUT + "STOP") and fast < 4:
        path = OUT + "run.log"
        offset = os.path.getsize(path) if os.path.exists(path) else 0
        t0 = time.time()
        with open(OUT + "watch_out.log", "a", encoding="utf-8") as fh:
            p = subprocess.Popen(
                [PY, "-X", "utf8", "-B", RUNNER],
                cwd=WORK,
                stdin=subprocess.DEVNULL,
                stdout=fh,
                stderr=fh,
                creationflags=0x4000 | 0x08000000,
            )
            log(f"start {p.pid}")
            rc = p.wait()
        el = time.time() - t0
        log(f"exit {rc} after {el:.0f}s")
        if new_finished(offset):
            break
        fast = fast + 1 if el < 120 else 0
        time.sleep(10)
    log("watch end")


if __name__ == "__main__":
    main()
