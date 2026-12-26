"""Restart supervisor for V14 runner with a stall timeout (Windows child)."""
import datetime as D
import os
import subprocess
import time

OUT = "D:/RTB-Flow/results/multi_signal/partners/v14/"
WORKDIR = "D:/RTB-Flow/.worktrees/ms-partners"
PY = "D:/RTB-Flow/results/multi_signal/venv/Scripts/python.exe"
RUNNER = "scripts/research/btc_multi_signal/partners/run_v14.py"
STALL_S = 900


def log(m):
    with open(OUT + "watch.log", "a", encoding="utf-8") as fh:
        fh.write(D.datetime.now(D.timezone.utc).isoformat(timespec="seconds")
                 + " " + m + "\n")


def last_terminal():
    try:
        lines = [ln for ln in open(OUT + "run.log", errors="replace")
                 .read().splitlines() if ln.strip()]
    except Exception:
        return False
    if not lines:
        return False
    last = lines[-1]
    return ("DONE" in last or "FAILED" in last)


def log_size():
    try:
        return os.path.getsize(OUT + "run.log")
    except Exception:
        return -1


os.makedirs(OUT, exist_ok=True)
with open(OUT + "run.log", "a", encoding="utf-8") as fh:
    fh.write("== watch start ==\n")
log("watch start")
fast = 0
while not last_terminal() and not os.path.exists(OUT + "STOP") and fast < 4:
    s = time.time()
    with open(OUT + "watch_out.log", "a", encoding="utf-8") as f:
        p = subprocess.Popen(
            [PY, "-X", "utf8", "-B", RUNNER], cwd=WORKDIR,
            stdin=subprocess.DEVNULL, stdout=f, stderr=f,
            creationflags=0x4000 | 0x08000000)
        log(f"start {p.pid}")
        last_size = log_size()
        last_change = time.time()
        while p.poll() is None:
            time.sleep(15)
            sz = log_size()
            if sz != last_size:
                last_size = sz
                last_change = time.time()
            elif time.time() - last_change > STALL_S:
                log(f"stall {int(time.time()-last_change)}s; killing {p.pid}")
                subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
                break
        r = p.wait()
    log(f"exit {r} after {time.time()-s:.0f}s")
    fast = fast + 1 if time.time() - s < 120 else 0
    time.sleep(10)
log("watch end")
