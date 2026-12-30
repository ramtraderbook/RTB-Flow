"""S14 real-process races with offline scratch workers (never production MAREA)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import time

import psutil
import pytest

BOT = "btc_multi_signal_v1"
REPO = Path(__file__).resolve().parents[3]
ITERATIONS = int(os.environ.get("MAREA_RACE_ITERATIONS", "3"))
STABLE_S = 2.5
FLAG = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)

WORKER = '''#!/usr/bin/env python3
import argparse, json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import psutil
from backend_nautilus.model_bot.state import FileLock, _atomic_write_json
p = argparse.ArgumentParser()
p.add_argument("--state-root", required=True)
p.add_argument("--bot-id", required=True)
p.add_argument("--account", required=True)
a, rest = p.parse_known_args()
try:
    psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
except Exception:
    pass
r = Path(a.state_root) / a.bot_id / a.account
r.mkdir(parents=True, exist_ok=True)
lock = FileLock(r / "worker.lock")
if not lock.acquire():
    sys.exit(4)
try:
    me = psutil.Process()
    _atomic_write_json(r / "worker.pid", dict(pid=me.pid, create_time=me.create_time()))
    state_path = r / "state.json"
    data = json.loads(state_path.read_bytes()) if state_path.is_file() else dict(
        status="running", position_qty=0, initial_capital=10, leverage=1,
        equity=10, first_start_ts=time.time_ns())
    ctl = r / "control"
    if (r / "delay").exists():
        time.sleep(float((r / "delay").read_text()))
    while True:
        if (ctl / "stop.request").exists():
            if (r / "stop_delay").exists():
                time.sleep(float((r / "stop_delay").read_text()))
            break
        for command in ("pause", "flatten"):
            request = ctl / (command + ".request")
            if request.is_file():
                if command == "pause":
                    data["status"] = "paused"
                request.unlink(missing_ok=True)
        data["last_heartbeat_ts"] = int(time.time() * 1000)
        _atomic_write_json(state_path, data)
        time.sleep(0.08)
finally:
    lock.release()
'''


class Scratch:
    def __init__(self, base: Path):
        self.checkout = base / "checkout"
        self.state_base = base / "states"
        self.state_base.mkdir(parents=True, exist_ok=True)
        shutil.copytree(REPO / "backend_nautilus" / "model_bot",
                        self.checkout / "backend_nautilus" / "model_bot")
        (self.checkout / "backend_nautilus" / "__init__.py").write_text("", encoding="utf-8")
        (self.checkout / "scripts").mkdir(parents=True)
        for name in ("model_paper_supervisor.py", "keep_marea_alive.py"):
            shutil.copy2(REPO / "scripts" / name, self.checkout / "scripts" / name)
        (self.checkout / "scripts" / "run_model_paper.py").write_text(WORKER, encoding="utf-8")
        self.env = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
        self.env["PYTHONUTF8"] = "1"

    def _kw(self, async_=False):
        kw = dict(cwd=str(self.checkout), env=self.env, stdin=subprocess.DEVNULL,
                  creationflags=FLAG)
        if async_:
            return dict(kw, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        return dict(kw, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def run_script(self, script: str, args: list[str], timeout: float = 90, async_: bool = False):
        argv = [sys.executable, "-B", str(self.checkout / "scripts" / script)] + args
        proc = subprocess.Popen(argv, **self._kw(async_=True))
        if async_:
            return proc
        out, _ = proc.communicate(timeout=timeout)
        return subprocess.CompletedProcess(argv, proc.returncode, out)

    def start(self, root: Path, timeout: float = 90):
        return self.run_script("model_paper_supervisor.py",
                               ["start", "--state-root", str(root)], timeout=timeout)

    def start_async(self, root: Path):
        return self.run_script("model_paper_supervisor.py",
                               ["start", "--state-root", str(root)], async_=True)

    def stop(self, root: Path, timeout: float = 90):
        return self.run_script("model_paper_supervisor.py",
                               ["stop", "--state-root", str(root)], timeout=timeout)

    def stop_async(self, root: Path):
        return self.run_script("model_paper_supervisor.py",
                               ["stop", "--state-root", str(root)], async_=True)

    def watchdog_start(self, root: Path, interval: float = 0.15):
        return self.run_script("keep_marea_alive.py",
                               ["start", "--state-root", str(root),
                                "--interval", str(interval)], timeout=45)

    def watchdog_stop(self, root: Path, timeout: float = 30):
        return self.run_script("keep_marea_alive.py",
                               ["stop", "--state-root", str(root)], timeout=timeout)

    def watchdog_lock_held(self, root: Path) -> bool:
        path = root / BOT / "_supervisor" / "watchdog.lock"
        if not path.exists():
            return False
        try:
            fd = os.open(str(path), os.O_RDWR | os.O_APPEND)
        except OSError:
            return True
        try:
            if os.name == "nt":
                import msvcrt

                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    return False
                except OSError:
                    return True
            else:
                import fcntl

                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(fd, fcntl.LOCK_UN)
                    return False
                except OSError:
                    return True
        finally:
            os.close(fd)


@pytest.fixture(scope="module")
def scratch(tmp_path_factory):
    return Scratch(tmp_path_factory.mktemp("watchdog-races"))


def wait_for(predicate, timeout=30.0, step=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            value = predicate()
            if value:
                return value
        except Exception:
            pass
        time.sleep(step)
    raise AssertionError(f"condition not true after {timeout}s")


def counts(root: Path) -> tuple[int, int, int]:
    sup_n = a_n = b_n = 0
    target = str(root)
    for proc in psutil.process_iter():
        try:
            cmd = proc.cmdline()
            if "--state-root" not in cmd:
                continue
            i = cmd.index("--state-root")
            if i + 1 >= len(cmd) or cmd[i + 1] != target:
                continue
            parent = proc.parent()
            if not (parent and parent.cmdline()[1:] == cmd[1:]):
                continue
            joined = " ".join(cmd)
            if "model_paper_supervisor.py" in joined and "_supervise" in cmd:
                sup_n += 1
            elif "run_model_paper.py" in joined and "--account" in cmd:
                account = cmd[cmd.index("--account") + 1]
                if account == "A":
                    a_n += 1
                elif account == "B":
                    b_n += 1
        except (psutil.Error, OSError, ValueError, IndexError):
            continue
    return sup_n, a_n, b_n


def _lock_file(root: Path, rel: str) -> Path:
    return root / BOT / rel


def lock_held(path: Path) -> bool:
    if not path.exists():
        return False
    fd = os.open(str(path), os.O_RDWR | os.O_APPEND)
    try:
        if os.name == "nt":
            import msvcrt

            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                return False
            except OSError:
                return True
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        except OSError:
            return True
    finally:
        os.close(fd)


def running(root: Path) -> bool:
    return (counts(root) == (1, 1, 1)
            and lock_held(_lock_file(root, "_supervisor/supervisor.lock")))


def stopped(root: Path) -> bool:
    return (counts(root) == (0, 0, 0)
            and not lock_held(_lock_file(root, "_supervisor/supervisor.lock")))


def marea_pids(root: Path) -> list[int]:
    sup_pid = int((root / BOT / "_supervisor" / "supervisor.pid").read_text().strip())
    pids = [sup_pid]
    for account in ("A", "B"):
        record = json.loads((root / BOT / account / "worker.pid").read_bytes())
        pids.append(int(record["pid"]))
    return pids


def kill_marea(root: Path):
    procs = []
    for pid in marea_pids(root):
        proc = psutil.Process(pid)
        cmd = proc.cmdline()
        assert str(root) in cmd
        procs.append(proc)
    for proc in procs:
        proc.kill()
    _, alive = psutil.wait_procs(procs, timeout=8)
    assert not alive, alive
    wait_for(lambda: not lock_held(_lock_file(root, "_supervisor/supervisor.lock")))


def build_root(scratch: Scratch, tmp_path: Path, name: str, delay: float | None = None) -> Path:
    root = tmp_path / name
    if delay is not None:
        folder = root / BOT / "A"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "delay").write_text(str(delay))
    return root


def stable_check(root: Path, expect_running: bool, seconds: float = STABLE_S):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if expect_running:
            assert running(root), counts(root)
        else:
            assert stopped(root), counts(root)
        time.sleep(0.12)
    if expect_running:
        assert running(root), counts(root)
    else:
        assert stopped(root), counts(root)


def _cleanup(scratch: Scratch, root: Path):
    try:
        scratch.watchdog_stop(root)
    except Exception:
        pass
    try:
        if running(root):
            scratch.stop(root, timeout=60)
    except Exception:
        pass
    try:
        if not stopped(root):
            for pid in marea_pids(root):
                try:
                    psutil.Process(pid).kill()
                except psutil.Error:
                    pass
    except Exception:
        pass


@pytest.mark.parametrize("iteration", range(ITERATIONS))
def test_stop_against_revival_ends_stopped(scratch, tmp_path, iteration):
    rng = random.Random(1000 + iteration)
    root = build_root(scratch, tmp_path, f"stop-{iteration}")
    try:
        started = scratch.start(root)
        assert started.returncode == 0, started.stdout
        assert scratch.watchdog_start(root).returncode == 0
        folder = root / BOT / "A"
        (folder / "delay").write_text(str(rng.uniform(0.35, 0.75)))
        kill_marea(root)
        time.sleep(rng.uniform(0.0, 0.45))
        scratch.stop(root, timeout=90)
        wait_for(lambda: stopped(root), timeout=30)
        stable_check(root, False)
    finally:
        _cleanup(scratch, root)


@pytest.mark.parametrize("iteration", range(ITERATIONS))
def test_stop_then_start_against_revival_ends_running(scratch, tmp_path, iteration):
    rng = random.Random(2000 + iteration)
    root = build_root(scratch, tmp_path, f"stop-start-{iteration}")
    try:
        started = scratch.start(root)
        assert started.returncode == 0, started.stdout
        assert scratch.watchdog_start(root).returncode == 0
        folder = root / BOT / "A"
        (folder / "delay").write_text(str(rng.uniform(0.35, 0.75)))
        kill_marea(root)
        time.sleep(rng.uniform(0.0, 0.35))
        stop_proc = scratch.stop_async(root)
        wait_for(lambda: (root / BOT / "_supervisor" / "intent.json").is_file()
                 and json.loads((root / BOT / "_supervisor" / "intent.json").read_text())
                 .get("want") == "stop", timeout=4)
        time.sleep(rng.uniform(0.0, 0.2))
        start_proc = scratch.start_async(root)
        start_proc.communicate(timeout=90)
        stop_proc.communicate(timeout=90)
        wait_for(lambda: running(root), timeout=30)
        stable_check(root, True)
    finally:
        _cleanup(scratch, root)


@pytest.mark.parametrize("iteration", range(ITERATIONS))
def test_start_then_stop_ends_stopped(scratch, tmp_path, iteration):
    rng = random.Random(3000 + iteration)
    root = build_root(scratch, tmp_path, f"start-stop-{iteration}",
                      delay=rng.uniform(0.2, 0.5))
    try:
        start_proc = scratch.start_async(root)
        wait_for(lambda: (root / BOT / "_supervisor" / "intent.json").is_file(), timeout=4)
        time.sleep(rng.uniform(0.0, 0.25))
        stop_proc = scratch.stop_async(root)
        start_proc.communicate(timeout=90)
        stop_proc.communicate(timeout=90)
        wait_for(lambda: stopped(root), timeout=30)
        stable_check(root, False)
    finally:
        _cleanup(scratch, root)


@pytest.mark.parametrize("iteration", range(ITERATIONS))
def test_two_starts_end_single_running(scratch, tmp_path, iteration):
    rng = random.Random(4000 + iteration)
    root = build_root(scratch, tmp_path, f"two-starts-{iteration}")
    try:
        first = scratch.start_async(root)
        time.sleep(rng.uniform(0.0, 0.12))
        second = scratch.start_async(root)
        out1, _ = first.communicate(timeout=90)
        out2, _ = second.communicate(timeout=90)
        assert first.returncode == 0 and second.returncode == 0, (out1, out2)
        wait_for(lambda: running(root), timeout=30)
        stable_check(root, True)
    finally:
        _cleanup(scratch, root)


@pytest.mark.parametrize("iteration", range(ITERATIONS))
def test_watchdog_stop_during_revival_keeps_launched_marea(scratch, tmp_path, iteration):
    rng = random.Random(5000 + iteration)
    root = build_root(scratch, tmp_path, f"wd-stop-{iteration}")
    try:
        started = scratch.start(root)
        assert started.returncode == 0, started.stdout
        assert scratch.watchdog_start(root).returncode == 0
        folder = root / BOT / "A"
        (folder / "delay").write_text(str(rng.uniform(0.5, 0.9)))
        kill_marea(root)
        wait_for(lambda: lock_held(
            _lock_file(root, "_supervisor/supervisor.lock")), timeout=8)
        time.sleep(rng.uniform(0.0, 0.25))
        assert scratch.watchdog_stop(root, timeout=30).returncode == 0
        wait_for(lambda: not scratch.watchdog_lock_held(root), timeout=4)
        wait_for(lambda: running(root), timeout=30)
        stable_check(root, True)
        assert not scratch.watchdog_lock_held(root)
    finally:
        _cleanup(scratch, root)

@pytest.mark.parametrize("iteration", range(ITERATIONS))
def test_stop_then_start_with_slow_stopping_workers_ends_running(scratch, tmp_path, iteration):
    rng = random.Random(6000 + iteration)
    root = build_root(scratch, tmp_path, f"slow-stop-start-{iteration}")
    try:
        assert scratch.start(root).returncode == 0
        assert scratch.watchdog_start(root).returncode == 0
        for account in ("A", "B"):
            (root / BOT / account / "stop_delay").write_text(str(rng.uniform(0.35, 0.8)))
        stop_proc = scratch.stop_async(root)
        wait_for(lambda: (json.loads((root / BOT / "_supervisor" / "supervisor_state.json")
                                     .read_text()).get("stopping")), timeout=10)
        time.sleep(rng.uniform(0.05, 0.25))
        start_proc = scratch.start_async(root)
        stop_proc.communicate(timeout=90)
        start_proc.communicate(timeout=90)
        assert start_proc.returncode == 0, start_proc.stdout
        wait_for(lambda: running(root), timeout=30)
        state = json.loads((root / BOT / "_supervisor" / "supervisor_state.json").read_text())
        assert {a: state["accounts"][a]["status"] for a in ("A", "B")} == {
            "A": "running", "B": "running"}
        stable_check(root, True)
    finally:
        for account in ("A", "B"):
            try: (root / BOT / account / "stop_delay").unlink()
            except OSError: pass
        _cleanup(scratch, root)
