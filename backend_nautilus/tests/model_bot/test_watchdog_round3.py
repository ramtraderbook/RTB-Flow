"""Round 3 fixes: intent certainty, stop safety, partial starts, locks, logs, status."""
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import psutil
import pytest

from backend_nautilus.model_bot.state import FileLock
from backend_nautilus.tests.model_bot.test_watchdog_races import (
    BOT, Scratch, _cleanup as cleanup, counts, lock_held, wait_for,
)
from scripts import keep_marea_alive as wd
from scripts import model_paper_supervisor as sup

REPO = Path(__file__).resolve().parents[3]


def seal(path: Path):
    if os.name != "nt":
        pytest.skip("Windows share-denied handle test")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                       wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    handle = create(str(path), 0x80000000, 0, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return kernel, handle


def close_seal(sealed):
    sealed[0].CloseHandle(sealed[1])


def _started(root: Path, *, intent=None):
    sup._started_marker_path(root, BOT).parent.mkdir(parents=True, exist_ok=True)
    sup._started_marker_path(root, BOT).touch()
    sup._atomic_json(sup._last_start_path(root, BOT), {
        "bot_id": BOT, "state_root": str(root), **wd.PLAIN_DEFAULTS})


def _args(root: Path, *, dry_run=True):
    return argparse.Namespace(
        state_root=str(root), bot_id=BOT, decision_source=None, config=None,
        dry_run=dry_run, synthetic_decisions=False, synthetic_stage_seconds=45.0,
        poll_interval=None, log_level="info")


def _hold_lock(path: Path):
    lock = FileLock(path)
    assert lock.acquire()
    return lock


def _kill_tree(proc):
    try:
        for child in psutil.Process(proc.pid).children(recursive=True):
            try: child.kill()
            except Exception: pass
    except Exception:
        pass
    try:
        proc.kill(); proc.wait(10)
    except Exception:
        pass


# 1 intent: certain run only; missing not run; unreadable retried/logged/status
def test_intent_missing_is_not_run_and_adopt_defaults_writes_run(tmp_path, monkeypatch):
    root = tmp_path / "paper"
    _started(root)
    calls = []
    monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda *a: "free")
    w = wd.Watchdog(root, BOT, start_fn=lambda a: calls.append(a) or 0)
    w.tick(1000.0); w.tick(1020.0)
    assert calls == []
    monkeypatch.undo()
    sup._last_start_path(root, BOT).unlink()
    # adopt-defaults writes run when missing, and never over an existing intent.
    lock_path = sup._lock_path(root, BOT)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [sys.executable, "-B", "-c",
         "import sys,time; from backend_nautilus.model_bot.state import FileLock; "
         "from pathlib import Path; l=FileLock(Path(sys.argv[1])); assert l.acquire(); "
         "print('ok',flush=True); time.sleep(30)", str(lock_path)],
        cwd=str(REPO), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "ok"
        assert wd.main(["adopt-defaults", "--state-root", str(root)]) == 0
        assert sup.intent_result(root, BOT)["state"] == "run"
    finally:
        _kill_tree(holder)
    # Existing intent (even stop) is never overwritten by adopt-defaults.
    sup._last_start_path(root, BOT).unlink()
    sup._write_intent(root, BOT, "stop")
    holder = subprocess.Popen(
        [sys.executable, "-B", "-c",
         "import sys,time; from backend_nautilus.model_bot.state import FileLock; "
         "from pathlib import Path; l=FileLock(Path(sys.argv[1])); assert l.acquire(); "
         "print('ok',flush=True); time.sleep(30)", str(lock_path)],
        cwd=str(REPO), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "ok"
        assert wd.main(["adopt-defaults", "--state-root", str(root)]) != 0
        assert sup.intent_result(root, BOT)["state"] == "stop"
    finally:
        _kill_tree(holder)


def test_unreadable_intent_no_start_logged_once_and_shown_in_status(tmp_path, monkeypatch):
    root = tmp_path / "paper"
    _started(root)
    ip = sup._intent_path(root, BOT)
    ip.parent.mkdir(parents=True, exist_ok=True)
    ip.write_text('{"want":"run","id":"x","ts_ms":1}', encoding="utf-8")
    sealed = seal(ip)
    calls = []
    monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda *a: "free")
    try:
        assert sup.intent_result(root, BOT)["state"] == "unreadable"
        w = wd.Watchdog(root, BOT, start_fn=lambda a: calls.append(a) or 0)
        for now in (1000.0, 1020.0, 1040.0):
            w.tick(now)
        assert calls == []
        log = wd._watchdog_log_path(root, BOT).read_text(encoding="utf-8")
        assert sum("owner intent unreadable" in line for line in log.splitlines()) == 1
        intent = sup.intent_info(root, BOT)
        assert intent["state"] == "unreadable"
        assert wd.main(["status", "--state-root", str(root)]) == 0
    finally:
        close_seal(sealed)
    assert sup.main(["status", "--state-root", str(root)]) == 0


def test_running_supervisor_keeps_running_with_missing_or_corrupt_intent(tmp_path):
    sc = Scratch(tmp_path)
    root = tmp_path / "state"
    try:
        assert sc.start(root).returncode == 0
        before = counts(root)
        sup._intent_path(root, BOT).write_text("{", encoding="utf-8")
        time.sleep(0.8)
        assert counts(root) == before and before == (1, 1, 1)
        sup._intent_path(root, BOT).unlink()
        time.sleep(0.8)
        assert counts(root) == (1, 1, 1)
    finally:
        sc.stop(root, timeout=60)


def test_owner_start_intent_write_failure_launches_nothing(tmp_path, monkeypatch, capsys):
    root = tmp_path / "paper"
    path = sup._intent_path(root, BOT)
    path.parent.mkdir(parents=True, exist_ok=True)
    sup._write_intent(root, BOT, "run")
    sealed = seal(path)
    spawned = []
    monkeypatch.setattr(sup, "_spawn_detached", lambda *a, **k: spawned.append(a) or 1)
    try:
        rc = sup.main(["start", "--dry-run", "--state-root", str(root)])
        out = capsys.readouterr()
        assert rc != 0 and spawned == []
        assert "Traceback" not in out.out and "Traceback" not in out.err
        assert "intent" in (out.out + out.err).lower() or "launch" in (out.out + out.err).lower()
    finally:
        close_seal(sealed)


def test_revival_start_requires_certain_run(tmp_path, monkeypatch, capsys):
    root = tmp_path / "paper"
    _started(root)
    spawned = []
    monkeypatch.setattr(sup, "_spawn_detached", lambda *a, **k: spawned.append(a) or 1)
    rc = sup.cmd_start(_args(root), write_intent=False)
    assert rc != 0 and spawned == []
    sup._intent_path(root, BOT).write_text("{", encoding="utf-8")
    rc = sup.cmd_start(_args(root), write_intent=False)
    assert rc != 0 and spawned == []


# 2 stop safety: only certain run with different id supersedes; failed intent still legacy-stops
def test_stop_with_share_denied_intent_uses_legacy_stop_and_reports_not_recorded(tmp_path):
    sc = Scratch(tmp_path)
    root = tmp_path / "state"
    try:
        assert sc.start(root).returncode == 0
        ip = sup._intent_path(root, BOT)
        sup._write_intent(root, BOT, "run")
        sealed = seal(ip)
        try:
            result = sc.run_script("model_paper_supervisor.py",
                                   ["stop", "--state-root", str(root)], timeout=30)
        finally:
            close_seal(sealed)
        assert result.returncode != 0
        assert "Traceback" not in result.stdout
        text = result.stdout.lower()
        assert "not recorded" in text and "watchdog" in text
        wait_for(lambda: counts(root) == (0, 0, 0), timeout=25)
        assert not lock_held(sup._lock_path(root, BOT))
    finally:
        cleanup(sc, root)


def test_stop_repairs_corrupt_intent_and_stops(tmp_path):
    sc = Scratch(tmp_path)
    root = tmp_path / "state"
    try:
        assert sc.start(root).returncode == 0
        sup._intent_path(root, BOT).write_text("{", encoding="utf-8")
        result = sc.run_script("model_paper_supervisor.py",
                               ["stop", "--state-root", str(root)], timeout=30)
        assert result.returncode == 0
        assert sup.intent_result(root, BOT)["state"] == "stop"
        assert counts(root) == (0, 0, 0)
    finally:
        cleanup(sc, root)


# 3 stop then quick start while workers are slow to stop
def test_stop_then_quick_start_with_slow_stopping_workers_ends_running(tmp_path):
    sc = Scratch(tmp_path)
    root = tmp_path / "state"
    try:
        assert sc.start(root).returncode == 0
        pids = [int((root / BOT / "_supervisor" / "supervisor.pid").read_text())]
        pids += [int(json.loads((root / BOT / a / "worker.pid").read_bytes())["pid"])
                 for a in ("A", "B")]
        procs = [psutil.Process(pid) for pid in pids]
        for proc in procs[1:]:
            proc.suspend()
        stop_proc = sc.stop_async(root)
        wait_for(lambda: (sup._read_json(sup._supervisor_state_path(root, BOT)) or {}).get("stopping"),
                 timeout=10)
        start_proc = sc.start_async(root)
        wait_for(lambda: sup.intent_result(root, BOT)["state"] == "run", timeout=6)
        for proc in procs[1:]:
            proc.resume()
        out_stop, _ = stop_proc.communicate(timeout=60)
        out_start, _ = start_proc.communicate(timeout=60)
        wait_for(lambda: counts(root) == (1, 1, 1), timeout=25)
        state = sup._read_json(sup._supervisor_state_path(root, BOT))
        assert start_proc.returncode == 0, (out_stop, out_start)
        assert {a: state["accounts"][a]["status"] for a in ("A", "B")} == {
            "A": "running", "B": "running"}
    finally:
        cleanup(sc, root)


# 4 last_start saved before launch; failure launches nothing
def test_start_saves_options_before_launch_and_refuses_if_it_cannot(tmp_path, capsys):
    root = tmp_path / "paper"
    path = sup._last_start_path(root, BOT)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")
    sealed = seal(path)
    sc = Scratch(tmp_path / "sc")
    try:
        result = sc.run_script("model_paper_supervisor.py",
                               ["start", "--state-root", str(root)], timeout=20)
        assert result.returncode != 0
        assert "last_start" in result.stdout.lower() or "launch options" in result.stdout.lower()
        assert "Traceback" not in result.stdout
        assert not sup._probe_supervisor_lock(root, BOT) == "held"
        assert counts(root) == (0, 0, 0)
    finally:
        close_seal(sealed)
        cleanup(sc, root)


# 5 partial start / blocked account / ownership+new heartbeat
@pytest.mark.parametrize("blocked", [False, True])
def test_start_partial_when_worker_not_owned_or_blocked(tmp_path, monkeypatch, capsys, blocked):
    root = tmp_path / "paper"
    spawned = []

    def fake_spawn(cmd, log_path, cwd):
        spawned.append(cmd)
        accounts = {
            "A": {"status": "running", "pid": 999999, "restarts": 0, "last_exit_reason": None},
            "B": ({"status": "blocked", "pid": None, "restarts": 0,
                   "last_exit_reason": "lock_held_by_unverified_process"} if blocked else
                  {"status": "running", "pid": 999998, "restarts": 0, "last_exit_reason": None}),
        }
        sup._atomic_json(sup._supervisor_state_path(root, BOT), {
            "pid": 999997, "dry_run": True, "accounts": accounts})
        for account in ("A", "B"):
            p = sup._account_dir(root, BOT, account) / "state.json"
            sup._atomic_json(p, {"last_heartbeat_ts": int(time.time() * 1000) + 5000})
        return 999997

    monkeypatch.setattr(sup, "_spawn_detached", fake_spawn)
    monkeypatch.setattr(sup, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(sup, "_supervisor_liveness", lambda *a: {
        "state": "alive", "alive": True, "locked": True, "pid": 999997, "detail": "alive"})
    monkeypatch.setattr(sup, "_identify_worker", lambda *a, **k: ("stale", "gone"))
    monkeypatch.setattr(sup, "START_TIMEOUT_S", 1.2)
    rc = sup.main(["start", "--dry-run", "--state-root", str(root)])
    out = capsys.readouterr()
    assert spawned
    assert rc != 0
    assert "partial" in (out.out + out.err).lower()
    assert wd.Watchdog(root, BOT)._outcome_result(rc) == "partial"


# 6 transient AccessDenied keeps pid record, reports blocked, retries
def test_transient_worker_access_denied_keeps_record_and_reports_blocked(tmp_path, monkeypatch):
    root = tmp_path / "paper"
    folder = sup._account_dir(root, BOT, "A")
    folder.mkdir(parents=True, exist_ok=True)
    code = ("import sys,time; from backend_nautilus.model_bot.state import FileLock; "
            "from pathlib import Path; l=FileLock(Path(sys.argv[1])); assert l.acquire(); "
            "print('ok',flush=True); time.sleep(30)")
    extra = ["run_model_paper.py", "--account", "A", "--bot-id", BOT, "--state-root", str(root)]
    holder = subprocess.Popen([sys.executable, "-B", "-c", code, str(folder / "worker.lock"), *extra],
                              cwd=str(REPO), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "ok"
        proc = psutil.Process(holder.pid)
        sup._atomic_json(folder / "worker.pid", {"pid": proc.pid, "create_time": proc.create_time()})
        real = psutil.Process

        def deny(pid, *a, **k):
            if pid == proc.pid:
                raise psutil.AccessDenied(pid)
            return real(pid, *a, **k)

        monkeypatch.setattr(psutil, "Process", deny)
        cleared, message = sup._clear_worker(root, BOT, "A")
        assert cleared is False
        assert (folder / "worker.pid").is_file()
        assert "blocked" in message.lower() or "cannot" in message.lower()
        monkeypatch.setattr(psutil, "Process", real)
        cleared, message = sup._clear_worker(root, BOT, "A")
        assert cleared is True
        assert not (folder / "worker.pid").exists()
    finally:
        _kill_tree(holder)


# 7 no script field in fall metadata
def test_fall_process_metadata_has_no_script_field(tmp_path):
    proc = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(30)",
                             str(REPO / "scripts" / "run_model_paper.py"), "SECRET_CANARY"],
                            cwd=str(REPO), stdin=subprocess.DEVNULL)
    try:
        time.sleep(0.2)
        rows = wd._recent_processes(int((time.time() + 1) * 1000))
        row = next(x for x in rows if x["pid"] == proc.pid and x["name"].lower().startswith("python"))
        # On Windows the venv launcher has a child; find either matching pid/name.
        if "script" in row:
            pytest.fail(f"script field present: {row}")
        assert set(row) == {"pid", "ppid", "name", "create_time"}
        assert "SECRET_CANARY" not in str(row)
    finally:
        _kill_tree(proc)


# 8 supervisor retries its lock briefly instead of failing on a brief probe
def test_supervisor_retries_lock_after_brief_probe(tmp_path):
    sc = Scratch(tmp_path)
    root = tmp_path / "state"
    lock_path = sup._lock_path(root, BOT)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    sup._write_intent(root, BOT, "run")
    sup._started_marker_path(root, BOT).touch()
    lock = _hold_lock(lock_path)
    proc = subprocess.Popen(
        [sys.executable, "-B", str(sc.checkout / "scripts" / "model_paper_supervisor.py"),
         "_supervise", "--state-root", str(root)],
        cwd=str(sc.checkout), env=sc.env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.4)
        assert proc.poll() is None
        lock.release()
        wait_for(lambda: sup._read_json(sup._supervisor_state_path(root, BOT)) is not None, timeout=12)
        assert counts(root) == (1, 1, 1)
        sup._write_intent(root, BOT, "stop")
        wait_for(lambda: proc.poll() is not None, timeout=25)
        assert sup.intent_result(root, BOT)["state"] == "stop"
    finally:
        try: lock.release()
        except Exception: pass
        _kill_tree(proc)
        cleanup(sc, root)


# 9 log rotation failure drops messages; count includes .1
def test_log_rotation_failure_drops_and_count_falls_reads_backup(tmp_path):
    root = tmp_path / "paper"
    log = wd._watchdog_log_path(root, BOT)
    log.parent.mkdir(parents=True, exist_ok=True)
    backup = log.with_name("watchdog.log.1")
    backup.write_bytes(b"old")
    log.write_bytes(b"a" * wd.LOG_MAX_BYTES)
    sealed = seal(backup)
    try:
        for i in range(8):
            wd._safe_log("volume %s", "b" * 250000, path=log)
        assert log.stat().st_size <= 2 * wd.LOG_MAX_BYTES
    finally:
        close_seal(sealed)
    wd._safe_log("roll again", path=log)
    assert log.stat().st_size < 128 and backup.exists()
    falls = wd._falls_path(root, BOT)
    falls.write_text(json.dumps({"fall_id": "one", "event": "fall"}) + "\n", encoding="utf-8")
    falls.with_name("falls.jsonl.1").write_text(
        json.dumps({"fall_id": "old", "event": "fall"}) + "\n", encoding="utf-8")
    assert wd.count_falls(root, BOT) == 2


# 10 supervisor alive, worker dead: status text says dead
def test_status_alive_supervisor_dead_worker_text_says_dead(tmp_path):
    sc = Scratch(tmp_path)
    root = tmp_path / "state"
    try:
        assert sc.start(root).returncode == 0
        sup_pid = int((root / BOT / "_supervisor" / "supervisor.pid").read_text())
        worker_pid = int(json.loads((root / BOT / "A" / "worker.pid").read_bytes())["pid"])
        owner = psutil.Process(sup_pid)
        owner.suspend()
        try:
            participants = [psutil.Process(worker_pid)]
            parent = participants[0].parent()
            if parent and parent.pid != sup_pid:
                participants.append(parent)
            for proc in participants:
                proc.kill()
            psutil.wait_procs(participants, timeout=8)
            result = sc.run_script("model_paper_supervisor.py",
                                   ["status", "--state-root", str(root)], timeout=20)
            assert "worker A: status=dead" in result.stdout
        finally:
            owner.resume()
    finally:
        cleanup(sc, root)
