"""Watchdog (S14): revive MAREA, respect deliberate stops, log every fall."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from backend_nautilus.model_bot.state import FileLock
from scripts import keep_marea_alive as wd
from scripts import model_paper_supervisor as sup

BOT = "btc_multi_signal_v1"
REPO = Path(__file__).resolve().parents[3]

HOLD = (
    "import sys,time; from backend_nautilus.model_bot.state import FileLock; "
    "from pathlib import Path; lock = FileLock(Path(sys.argv[1])); assert lock.acquire(); "
    "print('ok', flush=True); time.sleep(60)"
)


def _root(tmp_path: Path) -> Path:
    return tmp_path / "paper"


def _make_started_root(tmp_path: Path, *, statuses=("running", "running")) -> Path:
    root = _root(tmp_path)
    sup_dir = sup._supervisor_dir(root, BOT)
    sup_dir.mkdir(parents=True, exist_ok=True)
    for account, status in zip(("A", "B"), statuses):
        folder = sup._account_dir(root, BOT, account)
        folder.mkdir(parents=True, exist_ok=True)
        payload = {
            "status": status,
            "last_heartbeat_ts": int((time.time() - 5) * 1000),
            "position_qty": 0.0,
        }
        if status == "paused":
            payload["pause_reason"] = "manual"
        if status == "ended":
            payload["end_reason"] = "drawdown_end"
        (folder / "state.json").write_text(json.dumps(payload), encoding="utf-8")
    return root


def _dead(state_root=None, bot_id=BOT):
    return {
        "alive": False,
        "locked": False,
        "pid": None,
        "detail": "dead: supervisor lock is free",
    }


def _alive(pid=4242):
    return {"alive": True, "locked": True, "pid": pid, "detail": "verified"}


def _args(state_root: Path):
    import argparse

    return argparse.Namespace(
        state_root=str(state_root), bot_id=BOT, dry_run=False,
        decision_source=None, config=None, synthetic_decisions=False,
        synthetic_stage_seconds=45.0, poll_interval=None, log_level="info",
    )


def _spawn_hold(lock_path: Path, extra: list[str] | None = None):
    args = [sys.executable, "-B", "-c", HOLD, str(lock_path)] + (extra or [])
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            text=True, cwd=str(REPO))
    try:
        assert proc.stdout.readline().strip() == "ok"
    except Exception:
        proc.kill()
        proc.wait(10)
        raise
    return proc


def _kill(proc):
    try:
        proc.kill()
        proc.wait(10)
    except Exception:
        pass


def _identity(pid: int, born: float, state_root: Path | None = None):
    return {
        "pid": int(pid), "create_time": float(born), "bot_id": BOT,
        "state_root": str(state_root) if state_root is not None else "",
    }


# ── revival and stop intent ─────────────────────────────────────────────────

def test_fall_revives_with_same_state_root_after_two_dead_checks(tmp_path, monkeypatch):
    root = _make_started_root(tmp_path)
    monkeypatch.setattr(sup, "_supervisor_liveness", lambda r, b: _dead(r, b))
    calls = []

    def start(args):
        calls.append(args)
        return 0

    w = wd.Watchdog(root, BOT, interval=20.0, start_fn=start)
    w.tick(1000.0)
    assert calls == []
    w.tick(1020.0)
    assert len(calls) == 1
    assert Path(calls[0].state_root) == root
    assert calls[0].bot_id == BOT


def test_deliberate_stop_marker_blocks_revival_and_survives_watchdog_restart(tmp_path, monkeypatch):
    root = _make_started_root(tmp_path)
    marker = sup._stop_intent_path(root, BOT)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"ts_ms": 1}), encoding="utf-8")
    monkeypatch.setattr(sup, "_supervisor_liveness", lambda r, b: _dead(r, b))
    calls = []

    def start(args):
        calls.append(args)
        return 0

    first = wd.Watchdog(root, BOT, start_fn=start)
    first.tick(1000.0)
    first.tick(1020.0)
    assert calls == []
    restarted = wd.Watchdog(root, BOT, start_fn=start)
    restarted.tick(1040.0)
    restarted.tick(1060.0)
    assert calls == []
    assert marker.is_file()


def test_supervisor_stop_writes_durable_marker_and_start_clears_only_on_success(
        tmp_path, monkeypatch):
    root = _make_started_root(tmp_path)
    monkeypatch.setattr(sup, "_spawn_detached", lambda *a, **k: 999_999_999)
    monkeypatch.setattr(sup, "START_TIMEOUT_S", 0.1, raising=False)
    assert sup.main(["stop", "--state-root", str(root)]) == 0
    marker = sup._stop_intent_path(root, BOT)
    assert marker.is_file()
    assert sup.main(["start", "--state-root", str(root)]) == 1
    assert marker.is_file()

    def fake_spawn(cmd, log_path, cwd):
        for account in ("A", "B"):
            path = sup._account_dir(root, BOT, account) / "state.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            data["last_heartbeat_ts"] = int(time.time() * 1000) + 5000
            path.write_text(json.dumps(data), encoding="utf-8")
        return 12345

    monkeypatch.setattr(sup, "_spawn_detached", fake_spawn)
    assert sup.main(["start", "--state-root", str(root)]) == 0
    assert not marker.exists()
    assert sup._started_marker_path(root, BOT).is_file()
    assert sup._last_start_path(root, BOT).is_file()


def test_stop_wins_race_with_watchdog_revival(tmp_path, monkeypatch):
    root = _make_started_root(tmp_path)
    monkeypatch.setattr(sup, "_supervisor_liveness", lambda r, b: _dead(r, b))
    entered = threading.Event()
    release = threading.Event()

    def start(args):
        entered.set()
        assert release.wait(10)
        return 0

    w = wd.Watchdog(root, BOT, start_fn=start)
    w.tick(1000.0)
    ticker = threading.Thread(target=lambda: w.tick(1020.0))
    ticker.start()
    assert entered.wait(10)
    result = {}

    def do_stop():
        result["rc"] = sup.main(["stop", "--state-root", str(root)])

    stopper = threading.Thread(target=do_stop)
    stopper.start()
    time.sleep(0.2)
    assert stopper.is_alive()
    release.set()
    ticker.join(10)
    stopper.join(10)
    assert result["rc"] == 0
    assert sup._stop_intent_path(root, BOT).is_file()
    calls = []
    w.start_fn = lambda args: calls.append(args) or 0
    w.tick(1040.0)
    w.tick(1060.0)
    assert calls == []


def test_manual_start_and_watchdog_race_yields_one_supervisor(tmp_path, monkeypatch):
    root = _make_started_root(tmp_path)
    spawns = []
    held = []
    guard = threading.Lock()
    entered = threading.Event()
    release = threading.Event()

    def fake_spawn(cmd, log_path, cwd):
        with guard:
            spawns.append(list(cmd))
        entered.set()
        release.wait(10)
        for account in ("A", "B"):
            path = sup._account_dir(root, BOT, account) / "state.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            data["last_heartbeat_ts"] = int(time.time() * 1000) + 5000
            path.write_text(json.dumps(data), encoding="utf-8")
        lock = FileLock(sup._lock_path(root, BOT))
        assert lock.acquire()
        held.append(lock)
        return 12345

    monkeypatch.setattr(sup, "_spawn_detached", fake_spawn)
    monkeypatch.setattr(sup, "_pid_alive", lambda pid: True)
    w = wd.Watchdog(root, BOT, start_fn=None)
    w.tick(1000.0)
    manual_result = {}

    def manual():
        manual_result["rc"] = sup.main(["start", "--state-root", str(root)])

    t_manual = threading.Thread(target=manual)
    t_watch = threading.Thread(target=lambda: w.tick(1020.0))
    t_manual.start()
    assert entered.wait(10)
    t_watch.start()
    time.sleep(0.2)
    release.set()
    t_manual.join(10)
    t_watch.join(10)
    try:
        assert manual_result["rc"] == 0
        assert len(spawns) == 1
    finally:
        for lock in held:
            lock.release()


def test_surviving_orphan_worker_is_handled_by_supervisor_path(tmp_path, monkeypatch):
    root = _make_started_root(tmp_path)
    folder = sup._account_dir(root, BOT, "B")
    extra = ["run_model_paper.py", "--account", "B", "--bot-id", BOT,
             "--state-root", str(root)]
    worker = _spawn_hold(folder / "worker.lock", extra)
    try:
        import psutil

        real = psutil.Process(worker.pid).children() or [psutil.Process(worker.pid)]
        pid = real[-1].pid
        born = real[-1].create_time()
        (folder / "worker.pid").write_text(
            json.dumps({"pid": pid, "create_time": born}), encoding="utf-8")
        monkeypatch.setattr(sup, "_supervisor_liveness", lambda r, b: _dead(r, b))
        seen = {}

        def start(args):
            kind, _ = sup._identify_worker(root, BOT, "B")
            cleared, message = sup._clear_worker(root, BOT, "B")
            seen.update(kind=kind, cleared=cleared, message=message)
            return 0 if cleared else 1

        w = wd.Watchdog(root, BOT, start_fn=start)
        w.tick(1000.0)
        w.tick(1020.0)
        assert seen["kind"] == "ours"
        assert seen["cleared"] is True
        assert "orphan worker" in seen["message"]
        worker.wait(10)
        record = json.loads(
            sup._supervisor_dir(root, BOT).joinpath("falls.jsonl").read_text(
                encoding="utf-8").splitlines()[-1])
        assert "B" not in record["gone"]
    finally:
        _kill(worker)


def test_blocked_orphan_is_logged_and_watchdog_waits(tmp_path, monkeypatch):
    root = _make_started_root(tmp_path)
    monkeypatch.setattr(sup, "_supervisor_liveness", lambda r, b: _dead(r, b))
    calls = []

    def start(args):
        calls.append(args)
        state = sup._supervisor_state_path(root, BOT)
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"accounts": {"B": {"status": "blocked"}}}),
                         encoding="utf-8")
        return 1

    w = wd.Watchdog(root, BOT, start_fn=start)
    w.tick(1000.0)
    w.tick(1020.0)
    assert len(calls) == 1
    rows = [json.loads(line) for line in sup._supervisor_dir(root, BOT).joinpath(
        "falls.jsonl").read_text(encoding="utf-8").splitlines()]
    assert "blocked" in rows[-1]["result"]
    w.tick(1030.0)
    assert len(calls) == 1
    w.tick(1040.0)
    assert len(calls) == 2


# ── identity: real processes, stale lock, reused pid ────────────────────────

def test_liveness_requires_lock_and_pid_identity_with_real_processes(tmp_path):
    root = _make_started_root(tmp_path)
    lock_path = sup._lock_path(root, BOT)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    # A stale lock file with no holder is not alive.
    lock_path.write_text("", encoding="utf-8")
    assert sup._supervisor_liveness(root, BOT)["alive"] is False

    holder = _spawn_hold(lock_path)
    bystander = subprocess.Popen(
        [sys.executable, "-B", "-c", "import time; time.sleep(60)"],
        stdin=subprocess.DEVNULL)
    try:
        import psutil

        born = psutil.Process(holder.pid).create_time()
        sup._supervisor_identity_path(root, BOT).write_text(
            json.dumps(_identity(holder.pid, born, root)), encoding="utf-8")
        (sup._supervisor_dir(root, BOT) / "supervisor.pid").write_text(
            str(holder.pid), encoding="utf-8")
        assert sup._supervisor_liveness(root, BOT)["alive"] is True

        # Same pid field but a different process creation time: cannot verify.
        sup._supervisor_identity_path(root, BOT).write_text(
            json.dumps(_identity(holder.pid, born + 100.0, root)), encoding="utf-8")
        unknown = sup._supervisor_liveness(root, BOT)
        assert unknown["state"] == "unknown"
        assert "cannot verify" in unknown["detail"].lower()
        assert "dead" not in unknown["detail"].lower()

        # A reused pid (alive bystander) without the lock is dead.
        sup._supervisor_identity_path(root, BOT).unlink()
        (sup._supervisor_dir(root, BOT) / "supervisor.pid").write_text(
            str(bystander.pid), encoding="utf-8")
        _kill(holder)
        time.sleep(0.1)
        assert sup._supervisor_liveness(root, BOT)["alive"] is False
    finally:
        _kill(holder)
        _kill(bystander)


def test_liveness_accepts_older_supervisor_by_pid_and_command(tmp_path):
    root = _make_started_root(tmp_path)
    lock_path = sup._lock_path(root, BOT)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    extra = ["model_paper_supervisor.py", "_supervise", "--bot-id", BOT,
             "--state-root", str(root)]
    proc = _spawn_hold(lock_path, extra)
    try:
        (sup._supervisor_dir(root, BOT) / "supervisor.pid").write_text(
            str(proc.pid), encoding="utf-8")
        live = sup._supervisor_liveness(root, BOT)
        assert live["alive"] is True
        assert live["pid"] == proc.pid
        assert "older supervisor" in live["detail"]
    finally:
        _kill(proc)


# ── fall log ─────────────────────────────────────────────────────────────────

def test_fall_log_has_evidence_and_no_command_lines(tmp_path, monkeypatch):
    root = _make_started_root(tmp_path)
    script = tmp_path / "helper_script.py"
    script.write_text("import time; time.sleep(60)\n", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-B", str(script), "--api-token", "SUPERSECRET123"],
        stdin=subprocess.DEVNULL)
    time.sleep(0.2)
    now = time.time()
    sup_state = sup._supervisor_state_path(root, BOT)
    sup_state.write_text(json.dumps({
        "pid": 7777, "heartbeat_ts": int(now * 1000),
        "accounts": {"A": {"pid": 111, "status": "running"},
                     "B": {"pid": 222, "status": "running"}},
    }), encoding="utf-8")
    try:
        monkeypatch.setattr(sup, "_supervisor_liveness", lambda r, b: _dead(r, b))
        monkeypatch.setattr(sup, "_identify_worker", lambda *a, **k: ("stale", "gone"))
        w = wd.Watchdog(root, BOT, start_fn=lambda args: 0)
        w.tick(now)
        w.tick(now + 1)
        rows = [json.loads(line) for line in
                sup._supervisor_dir(root, BOT).joinpath("falls.jsonl").read_text(
                    encoding="utf-8").splitlines()]
        assert len(rows) == 2
        row, outcome = rows
        assert row["event"] == "fall"
        assert outcome["event"] == "outcome"
        assert row["fall_id"] == outcome["fall_id"]
        for key in ("detected_ts_ms", "last_heartbeat_ts_ms", "supervisor_pid",
                    "worker_pids", "gone", "processes_created_before_heartbeat"):
            assert key in row
        for key in ("result", "revived_ts_ms"):
            assert key in outcome
        assert row["gone"] == ["supervisor", "A", "B"]
        assert outcome["result"] == "revived"
        probes = row["processes_created_before_heartbeat"]
        match = [p for p in probes if p["script"] == "helper_script.py"]
        assert match
        assert all(set(p) == {"pid", "ppid", "name", "create_time", "script"}
                   for p in probes)
        raw = sup._supervisor_dir(root, BOT).joinpath("falls.jsonl").read_text(
            encoding="utf-8")
        assert "SUPERSECRET123" not in raw
        assert "--api-token" not in raw
        assert str(script) not in raw
    finally:
        _kill(proc)


def test_repeated_failures_back_off_and_reset_after_stable_period(tmp_path, monkeypatch):
    root = _make_started_root(tmp_path)
    monkeypatch.setattr(wd, "BACKOFF_S", (20.0, 60.0, 120.0))
    monkeypatch.setattr(wd, "STABLE_RESET_S", 100.0)
    state = {"alive": False}
    monkeypatch.setattr(sup, "_supervisor_liveness",
                        lambda r, b: _alive() if state["alive"] else _dead(r, b))
    calls = []

    def start(args):
        calls.append(args)
        return 1

    w = wd.Watchdog(root, BOT, start_fn=start)
    w.tick(1000.0)
    assert len(calls) == 0
    w.tick(1020.0)
    assert len(calls) == 1
    w.tick(1021.0)
    w.tick(1039.0)
    assert len(calls) == 1
    w.tick(1040.0)
    assert len(calls) == 2
    w.tick(1099.0)
    assert len(calls) == 2
    w.tick(1100.0)
    assert len(calls) == 3

    state["alive"] = True
    w.tick(2000.0)
    w.tick(2100.0)
    assert w.backoff_index == 0
    state["alive"] = False
    w.tick(3000.0)
    w.tick(3020.0)
    assert len(calls) == 4
    w.tick(3021.0)
    assert len(calls) == 4
    w.tick(3040.0)
    assert len(calls) == 5


def test_quick_crash_after_revival_waits_backoff_until_stable(tmp_path, monkeypatch):
    root = _make_started_root(tmp_path)
    monkeypatch.setattr(wd, "BACKOFF_S", (20.0, 60.0))
    monkeypatch.setattr(wd, "STABLE_RESET_S", 100.0)
    state = {"alive": False}
    monkeypatch.setattr(sup, "_supervisor_liveness",
                        lambda r, b: _alive() if state["alive"] else _dead(r, b))
    calls = []

    def start(args):
        calls.append(args)
        state["alive"] = True
        return 0

    w = wd.Watchdog(root, BOT, start_fn=start)
    w.tick(1000.0)
    w.tick(1020.0)
    assert len(calls) == 1
    # It was alive only briefly, so the next fall waits for the backoff.
    state["alive"] = False
    w.tick(1025.0)
    w.tick(1035.0)
    assert len(calls) == 1
    w.tick(1040.0)
    assert len(calls) == 2


def test_paused_and_ended_accounts_keep_status_after_revival(tmp_path, monkeypatch):
    root = _make_started_root(tmp_path, statuses=("paused", "ended"))
    before = {a: (sup._account_dir(root, BOT, a) / "state.json").read_bytes()
              for a in ("A", "B")}
    monkeypatch.setattr(sup, "_supervisor_liveness", lambda r, b: _dead(r, b))
    called = []

    def start(args):
        called.append(args)
        return 0

    w = wd.Watchdog(root, BOT, start_fn=start)
    w.tick(1000.0)
    w.tick(1020.0)
    assert len(called) == 1
    for account in ("A", "B"):
        after = (sup._account_dir(root, BOT, account) / "state.json").read_bytes()
        assert after == before[account]
        state = json.loads(after)
        assert state["status"] == ("paused" if account == "A" else "ended")
        assert state["pause_reason"] == "manual" if account == "A" else (
            state["end_reason"] == "drawdown_end")


def test_never_started_root_is_left_alone(tmp_path, monkeypatch):
    root = tmp_path / "empty" / "paper"
    monkeypatch.setattr(sup, "_supervisor_liveness", lambda r, b: _dead(r, b))
    calls = []
    w = wd.Watchdog(root, BOT, start_fn=lambda args: calls.append(args) or 0)
    w.tick(1000.0)
    w.tick(1020.0)
    assert calls == []
    assert not sup._supervisor_dir(root, BOT).joinpath("falls.jsonl").exists()


# ── status ───────────────────────────────────────────────────────────────────

def test_status_dead_supervisor_reports_real_workers_watchdog_and_falls(
        tmp_path, monkeypatch, capsys):
    root = _make_started_root(tmp_path)
    sup_dir = sup._supervisor_dir(root, BOT)
    sup_state = sup._supervisor_state_path(root, BOT)
    sup_state.write_text(json.dumps({
        "pid": 999999, "dry_run": False,
        "accounts": {
            "A": {"status": "running", "pid": 12345, "restarts": 0,
                  "last_exit_reason": None},
            "B": {"status": "running", "pid": 67890, "restarts": 1,
                  "last_exit_reason": "crashed_exit_3"},
        },
    }), encoding="utf-8")
    falls = sup_dir / "falls.jsonl"
    falls.write_text(
        json.dumps({"fall_id": "one", "result": "revived"}) + "\n" +
        json.dumps({"fall_id": "two", "result": "revived"}) + "\n",
        encoding="utf-8")
    monkeypatch.setattr(sup, "_supervisor_liveness", lambda r, b: _dead(r, b))
    monkeypatch.setattr(wd, "watchdog_liveness",
                        lambda r, b: {"running": True, "pid": 4321, "detail": "verified"})
    assert sup.main(["status", "--state-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "supervisor_running=False" in out
    assert "dead" in out.lower()
    assert "status=running pid=12345" not in out
    assert "status=running pid=67890" not in out
    assert "worker A: status=dead" in out
    assert "worker B: status=dead" in out
    assert "watchdog" in out.lower()
    assert "running=True" in out
    assert "falls=2" in out


def test_status_dead_supervisor_shows_live_worker_process(tmp_path, monkeypatch, capsys):
    root = _make_started_root(tmp_path)
    folder = sup._account_dir(root, BOT, "A")
    extra = ["run_model_paper.py", "--account", "A", "--bot-id", BOT,
             "--state-root", str(root)]
    worker = _spawn_hold(folder / "worker.lock", extra)
    try:
        import psutil

        real = psutil.Process(worker.pid).children() or [psutil.Process(worker.pid)]
        pid = real[-1].pid
        born = real[-1].create_time()
        (folder / "worker.pid").write_text(
            json.dumps({"pid": pid, "create_time": born}), encoding="utf-8")
        sup_state = sup._supervisor_state_path(root, BOT)
        sup_state.write_text(json.dumps({
            "accounts": {
                "A": {"status": "running", "pid": 12345, "restarts": 0,
                      "last_exit_reason": None},
                "B": {"status": "running", "pid": 67890, "restarts": 0,
                      "last_exit_reason": None},
            },
        }), encoding="utf-8")
        monkeypatch.setattr(sup, "_supervisor_liveness", lambda r, b: _dead(r, b))
        monkeypatch.setattr(wd, "watchdog_liveness",
                            lambda r, b: {"running": False, "pid": None, "detail": "down"})
        assert sup.main(["status", "--state-root", str(root)]) == 0
        out = capsys.readouterr().out
        assert f"worker A: status=running pid={pid}" in out
        assert "status=running pid=12345" not in out
        assert "worker B: status=dead" in out
    finally:
        _kill(worker)


def test_status_healthy_keeps_existing_worker_line_format(tmp_path, monkeypatch, capsys):
    root = _make_started_root(tmp_path)
    sup_dir = sup._supervisor_dir(root, BOT)
    sup_dir.mkdir(parents=True, exist_ok=True)
    sup._supervisor_state_path(root, BOT).write_text(json.dumps({
        "dry_run": False,
        "accounts": {
            "A": {"status": "running", "pid": 10, "restarts": 0,
                  "last_exit_reason": None},
            "B": {"status": "paused", "pid": 20, "restarts": 2,
                  "last_exit_reason": "crashed_exit_1"},
        },
    }), encoding="utf-8")
    (sup_dir / "falls.jsonl").write_text("", encoding="utf-8")
    from types import SimpleNamespace
    monkeypatch.setattr(sup, "_supervisor_liveness", lambda r, b: _alive(777))
    monkeypatch.setattr(
        sup, "_identify_worker",
        lambda r, b, account, **k: ("ours", SimpleNamespace(pid=10 if account == "A" else 20)))
    monkeypatch.setattr(wd, "watchdog_liveness",
                        lambda r, b: {"running": False, "pid": None, "detail": "down"})
    assert sup.main(["status", "--state-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "supervisor_running=True" in out
    assert "  worker A: status=running pid=10 restarts=0 last_exit=None" in out
    assert "  worker B: status=running pid=20 restarts=2 last_exit=crashed_exit_1" in out
    assert "falls=0" in out


# ── watchdog process lifecycle ──────────────────────────────────────────────

def test_second_watchdog_refuses_and_stop_does_not_stop_marea(tmp_path, monkeypatch):
    root = _make_started_root(tmp_path)
    lock_path = sup._lock_path(root, BOT)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    marea = _spawn_hold(lock_path)
    try:
        import psutil

        born = psutil.Process(marea.pid).create_time()
        sup._supervisor_identity_path(root, BOT).write_text(
            json.dumps(_identity(marea.pid, born, root)), encoding="utf-8")
        (sup._supervisor_dir(root, BOT) / "supervisor.pid").write_text(
            str(marea.pid), encoding="utf-8")
        rc = wd.main(["start", "--state-root", str(root), "--interval", "0.2"])
        assert rc == 0
        deadline = time.time() + 10
        while time.time() < deadline and not wd.watchdog_liveness(root, BOT)["running"]:
            time.sleep(0.1)
        assert wd.watchdog_liveness(root, BOT)["running"]
        assert wd.main(["start", "--state-root", str(root), "--interval", "0.2"]) == 1
        assert wd.main(["stop", "--state-root", str(root)]) == 0
        assert not wd.watchdog_liveness(root, BOT)["running"]
        assert marea.poll() is None
        assert sup._supervisor_liveness(root, BOT)["alive"] is True
    finally:
        try:
            wd.main(["stop", "--state-root", str(root)])
        except Exception:
            pass
        _kill(marea)
