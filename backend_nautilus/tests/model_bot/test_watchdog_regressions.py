"""S14 watchdog regressions: intent, lock-only liveness, options, logs, status."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from backend_nautilus.model_bot.state import FileLock
from scripts import keep_marea_alive as wd
from scripts import model_paper_supervisor as sup

BOT = "btc_multi_signal_v1"
REPO = Path(__file__).resolve().parents[3]


def started(root: Path):
    p = sup._started_marker_path(root, BOT)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.touch()


def _defaults(root: Path):
    sup._atomic_json(sup._last_start_path(root, BOT), {
        "bot_id": BOT, "state_root": str(root),
        "decision_source": None, "config": None, "dry_run": False,
        "synthetic_decisions": False, "synthetic_stage_seconds": 45.0,
        "poll_interval": None, "log_level": "info",
    })


def _kill_tree(proc):
    try:
        import psutil
        for child in psutil.Process(proc.pid).children(recursive=True):
            try:
                child.kill()
            except Exception:
                pass
    except Exception:
        pass
    try:
        proc.kill()
        proc.wait(10)
    except Exception:
        pass


def _hold_lock(path: Path):
    lock = FileLock(path)
    assert lock.acquire()
    return lock


# ── intent and last owner order ──────────────────────────────────────────────

def test_stop_writes_intent_stop_before_lock_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(sup, "_acquire_operation_lock", lambda *a: None)
    assert sup.main(["stop", "--state-root", str(tmp_path)]) == 1
    intent = sup.read_intent(tmp_path, BOT)
    assert intent and intent["want"] == "stop" and intent["id"]


def test_start_writes_intent_run_before_lock_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(sup, "_acquire_operation_lock", lambda *a: None)
    assert sup.main(["start", "--dry-run", "--state-root", str(tmp_path)]) == 1
    intent = sup.read_intent(tmp_path, BOT)
    assert intent and intent["want"] == "run" and intent["id"]


def test_last_writer_wins_intent_with_unique_ids(tmp_path, monkeypatch):
    monkeypatch.setattr(sup, "_acquire_operation_lock", lambda *a: None)
    assert sup.main(["start", "--dry-run", "--state-root", str(tmp_path)]) == 1
    run = sup.read_intent(tmp_path, BOT)
    assert sup.main(["stop", "--state-root", str(tmp_path)]) == 1
    stop = sup.read_intent(tmp_path, BOT)
    assert stop["want"] == "stop" and stop["id"] != run["id"]
    assert sup.main(["start", "--dry-run", "--state-root", str(tmp_path)]) == 1
    run2 = sup.read_intent(tmp_path, BOT)
    assert run2["want"] == "run" and run2["id"] != stop["id"]


def test_other_commands_never_change_intent(tmp_path):
    sup._write_intent(tmp_path, BOT, "stop")
    for argv in (
        ["pause", "--account", "A", "--state-root", str(tmp_path)],
        ["resume", "--account", "A", "--state-root", str(tmp_path)],
        ["flatten", "--account", "B", "--state-root", str(tmp_path)],
        ["reset-account", "--account", "B", "--confirm", "--state-root", str(tmp_path)],
    ):
        sup.main(argv)
        assert sup.read_intent(tmp_path, BOT)["want"] == "stop"


def test_stop_then_start_settles_running_after_stop_timed_out(tmp_path, monkeypatch):
    started(tmp_path)
    _defaults(tmp_path)
    monkeypatch.setattr(sup, "_acquire_operation_lock", lambda *a: None)
    assert sup.main(["stop", "--state-root", str(tmp_path)]) == 1
    assert sup.read_intent(tmp_path, BOT)["want"] == "stop"
    assert sup.main(["start", "--dry-run", "--state-root", str(tmp_path)]) == 1
    assert sup.read_intent(tmp_path, BOT)["want"] == "run"
    monkeypatch.undo()
    spawned = []

    def fake_spawn(cmd, log_path, cwd):
        spawned.append(cmd)
        for account in ("A", "B"):
            p = sup._account_dir(tmp_path, BOT, account) / "state.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            sup._atomic_json(p, {"last_heartbeat_ts": int(time.time() * 1000) + 5000})
        return 12345

    monkeypatch.setattr(sup, "_spawn_detached", fake_spawn)
    monkeypatch.setattr(sup, "_pid_alive", lambda pid: True)
    assert sup.main(["start", "--state-root", str(tmp_path)]) == 0
    assert sup.read_intent(tmp_path, BOT)["want"] == "run"
    assert len(spawned) == 1 and sup._last_start_path(tmp_path, BOT).is_file()


def test_start_then_stop_settles_stopped_after_stop_timed_out(tmp_path, monkeypatch):
    spawned = []
    monkeypatch.setattr(sup, "_spawn_detached", lambda *a, **k: spawned.append(a) or 12345)
    monkeypatch.setattr(sup, "_acquire_operation_lock", lambda *a: None)
    assert sup.main(["start", "--dry-run", "--state-root", str(tmp_path)]) == 1
    assert sup.read_intent(tmp_path, BOT)["want"] == "run"
    assert sup.main(["stop", "--state-root", str(tmp_path)]) == 1
    assert sup.read_intent(tmp_path, BOT)["want"] == "stop"
    assert spawned == []


def test_intent_stop_blocks_watchdog_and_survives_restart(tmp_path, monkeypatch):
    started(tmp_path)
    _defaults(tmp_path)
    monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda *a: "free")
    calls = []

    def start(args):
        calls.append(args)
        return 0

    assert sup.main(["stop", "--state-root", str(tmp_path)]) == 0
    for watch in (wd.Watchdog(tmp_path, BOT, start_fn=start),
                  wd.Watchdog(tmp_path, BOT, start_fn=start)):
        watch.tick(1000.0)
        watch.tick(1020.0)
    assert calls == []
    assert sup.read_intent(tmp_path, BOT)["want"] == "stop"


def test_missing_or_unreadable_intent_means_no_change(tmp_path):
    path = sup._intent_path(tmp_path, BOT)
    assert sup.read_intent(tmp_path, BOT) is None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    assert sup.read_intent(tmp_path, BOT) is None
    path.write_text(json.dumps({"want": "maybe", "id": "x"}), encoding="utf-8")
    assert sup.read_intent(tmp_path, BOT) is None


# ── lock-only liveness and probe errors ─────────────────────────────────────

def test_probe_error_is_unknown_never_dead_and_logged_once_per_change(tmp_path, monkeypatch):
    started(tmp_path)
    _defaults(tmp_path)
    lock_path = sup._lock_path(tmp_path, BOT)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text("", encoding="utf-8")

    def broken(path):
        raise OSError("device unavailable")

    monkeypatch.setattr(sup, "_is_locked", broken)
    live = sup._supervisor_liveness(tmp_path, BOT)
    assert live["state"] == "unknown" and "dead" not in live["detail"].lower()
    calls = []
    watch = wd.Watchdog(tmp_path, BOT, start_fn=lambda args: calls.append(args) or 0)
    for now in range(1000, 1200, 20):
        watch.tick(now)
    assert calls == []
    log = wd._watchdog_log_path(tmp_path, BOT).read_text(encoding="utf-8")
    assert log.count("cannot verify") == 1
    # A change back to held then error logs the new change once.
    monkeypatch.setattr(sup, "_is_locked", lambda path: True)
    watch.tick(1220)
    monkeypatch.setattr(sup, "_is_locked", broken)
    watch.tick(1240)
    watch.tick(1260)
    log = wd._watchdog_log_path(tmp_path, BOT).read_text(encoding="utf-8")
    assert log.count("cannot verify") == 2


def test_lock_held_is_alive_whoever_holds_it_and_argv_is_ignored(tmp_path):
    root = tmp_path / "paper"
    lock_path = sup._lock_path(root, BOT)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    # Misleading argv without the lock is dead.
    bystander = subprocess.Popen(
        [sys.executable, "-B", "-c", "import time; time.sleep(60)",
         "model_paper_supervisor.py", "_supervise", "--bot-id", BOT,
         "--state-root", str(root)],
        stdin=subprocess.DEVNULL,
    )
    try:
        time.sleep(0.2)
        assert sup._supervisor_liveness(root, BOT)["state"] == "dead"
        # Whoever holds the lock is alive, no identity or command line needed.
        holder = subprocess.Popen(
            [sys.executable, "-B", "-c",
             "import sys,time; from backend_nautilus.model_bot.state import FileLock; "
             "from pathlib import Path; l=FileLock(Path(sys.argv[1])); assert l.acquire(); "
             "print('ok',flush=True); time.sleep(60)", str(lock_path)],
            cwd=str(REPO), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True,
        )
        try:
            assert holder.stdout.readline().strip() == "ok"
            live = sup._supervisor_liveness(root, BOT)
            assert live["state"] == "alive" and live["alive"] is True
            assert not hasattr(sup, "_supervisor_identity_path")
        finally:
            _kill_tree(holder)
        deadline = time.time() + 5
        while time.time() < deadline and sup._supervisor_liveness(root, BOT)["state"] != "dead":
            time.sleep(0.05)
        assert sup._supervisor_liveness(root, BOT)["state"] == "dead"
    finally:
        _kill_tree(bystander)


# ── launch options and adopt-defaults ───────────────────────────────────────

def test_saved_options_are_used_exactly_and_never_read_from_argv(tmp_path):
    started(tmp_path)
    sup._atomic_json(sup._last_start_path(tmp_path, BOT), {
        "bot_id": BOT, "state_root": str(tmp_path),
        "decision_source": "D:/fixture/' quoted", "config": "D:/cfg.json",
        "dry_run": True, "synthetic_decisions": True,
        "synthetic_stage_seconds": 12.5, "poll_interval": 1.75,
        "log_level": "debug",
    })
    args = wd._build_start_args(tmp_path, BOT)
    assert args.decision_source == "D:/fixture/' quoted"
    assert args.config == "D:/cfg.json" and args.dry_run is True
    assert args.synthetic_decisions is True and args.synthetic_stage_seconds == 12.5
    assert args.poll_interval == 1.75 and args.log_level == "debug"
    assert not hasattr(wd, "_parse_legacy_start_options")
    assert not hasattr(sup, "_cmdline_is_supervisor")


def test_missing_last_start_never_revives_and_both_statuses_say_so(
        tmp_path, monkeypatch, capsys):
    started(tmp_path)
    monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda *a: "free")
    calls = []
    watch = wd.Watchdog(tmp_path, BOT, start_fn=lambda args: calls.append(args) or 0)
    watch.tick(1000.0)
    watch.tick(1020.0)
    watch.tick(1040.0)
    assert calls == []
    log = wd._watchdog_log_path(tmp_path, BOT).read_text(encoding="utf-8")
    assert "last_start.json" in log and "adopt-defaults" in log
    rows = [json.loads(x) for x in wd._falls_path(tmp_path, BOT).read_text(
        encoding="utf-8").splitlines()]
    assert [r["event"] for r in rows] == ["fall", "outcome"]
    assert rows[1]["result"] == "not_revived_missing_last_start"
    assert rows[0]["fall_id"] == rows[1]["fall_id"]

    capsys.readouterr()
    assert sup.main(["status", "--state-root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "last_start" in out and "missing" in out
    assert wd.main(["status", "--state-root", str(tmp_path)]) == 0
    out2 = capsys.readouterr().out
    assert "last_start" in out2 and "missing" in out2


def test_adopt_defaults_requires_held_lock_missing_file_and_not_dry_run(tmp_path, capsys):
    # Lock free: refuse.
    assert wd.main(["adopt-defaults", "--state-root", str(tmp_path)]) != 0
    assert not sup._last_start_path(tmp_path, BOT).exists()
    lock_path = sup._lock_path(tmp_path, BOT)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [sys.executable, "-B", "-c",
         "import sys,time; from backend_nautilus.model_bot.state import FileLock; "
         "from pathlib import Path; l=FileLock(Path(sys.argv[1])); assert l.acquire(); "
         "print('ok',flush=True); time.sleep(60)", str(lock_path)],
        cwd=str(REPO), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "ok"
        # Refuses when saved supervisor state says dry_run.
        sup._atomic_json(sup._supervisor_state_path(tmp_path, BOT), {"dry_run": True})
        assert wd.main(["adopt-defaults", "--state-root", str(tmp_path)]) != 0
        assert not sup._last_start_path(tmp_path, BOT).exists()
        # Declares plain defaults once and writes started marker.
        sup._atomic_json(sup._supervisor_state_path(tmp_path, BOT), {"dry_run": False})
        assert wd.main(["adopt-defaults", "--state-root", str(tmp_path)]) == 0
        saved = sup._read_json(sup._last_start_path(tmp_path, BOT))
        assert saved and saved["dry_run"] is False
        assert saved["decision_source"] is None and saved["config"] is None
        assert sup._started_marker_path(tmp_path, BOT).is_file()
        # Refuses when the file already exists.
        assert wd.main(["adopt-defaults", "--state-root", str(tmp_path)]) != 0
    finally:
        _kill_tree(holder)


# ── watchdog never stops anything, fall log, backoff, logs ───────────────────

def test_stop_after_final_check_prevents_launch_and_no_stop_is_replayed(
        tmp_path, monkeypatch):
    started(tmp_path)
    _defaults(tmp_path)
    monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda *a: "free")
    resolve = wd._resolve_start_options
    spawned = []
    replayed = []

    def resolve_then_stop(*args):
        value = resolve(*args)
        sup._write_intent(tmp_path, BOT, "stop")
        return value

    def fake_spawn(*args):
        spawned.append(True)
        return 12345

    monkeypatch.setattr(wd, "_resolve_start_options", resolve_then_stop)
    monkeypatch.setattr(sup, "_spawn_detached", fake_spawn)
    monkeypatch.setattr(sup, "cmd_stop", lambda a: replayed.append(a) or 0)
    watch = wd.Watchdog(tmp_path, BOT)
    watch.tick(1000)
    watch.tick(1020)
    assert not spawned
    assert not replayed
    assert sup.read_intent(tmp_path, BOT)["want"] == "stop"


def test_watchdog_never_replays_stop_and_stop_intent_blocks(tmp_path, monkeypatch):
    started(tmp_path)
    _defaults(tmp_path)
    monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda *a: "free")
    monkeypatch.setattr(sup, "cmd_stop", lambda a: pytest.fail("watchdog replayed stop"))

    def start(args):
        sup._write_intent(tmp_path, BOT, "stop")
        return 0

    watch = wd.Watchdog(tmp_path, BOT, start_fn=start)
    watch.tick(1000)
    watch.tick(1020)
    watch.tick(1040)
    assert sup.read_intent(tmp_path, BOT)["want"] == "stop"


def test_failed_fall_append_cannot_skip_backoff(tmp_path, monkeypatch):
    started(tmp_path)
    _defaults(tmp_path)
    monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda *a: "free")
    calls = []

    def fail_write(*a):
        raise PermissionError("test log unavailable")

    monkeypatch.setattr(wd, "append_jsonl", fail_write)
    watch = wd.Watchdog(tmp_path, BOT, start_fn=lambda a: calls.append(a) or 1)
    for now in (1000.0, 1020.0, 1020.1, 1020.2, 1039.0):
        watch.tick(now)
    assert len(calls) == 1
    watch.tick(1040.0)
    assert len(calls) == 2


def test_fall_is_logged_even_if_stop_prevents_retry(tmp_path, monkeypatch):
    started(tmp_path)
    _defaults(tmp_path)
    monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda *a: "free")
    watch = wd.Watchdog(tmp_path, BOT, start_fn=lambda _: pytest.fail("revived"))
    watch.next_attempt = 2000
    watch.tick(1000)
    watch.tick(1020)
    assert sup.main(["stop", "--state-root", str(tmp_path)]) == 0
    watch.tick(2020)
    assert wd.count_falls(tmp_path, BOT) == 1


def test_backoff_sequence_next_attempt_set_before_try_and_stable_reset(
        tmp_path, monkeypatch):
    started(tmp_path)
    _defaults(tmp_path)
    assert wd.BACKOFF_S == (20.0, 60.0, 120.0, 300.0, 600.0)
    assert wd.STABLE_RESET_S == 300.0
    lock_state = {"value": "free"}
    monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda *a: lock_state["value"])
    calls = []

    def start(args):
        calls.append((watch.next_attempt, time.monotonic()))
        return 1

    watch = wd.Watchdog(tmp_path, BOT, start_fn=start)
    watch.tick(1000.0)
    assert calls == []
    watch.tick(1020.0)
    assert len(calls) == 1 and calls[0][0] == 1040.0
    watch.tick(1021.0)
    watch.tick(1039.0)
    assert len(calls) == 1
    watch.tick(1040.0)
    assert len(calls) == 2 and calls[1][0] == 1100.0
    watch.tick(1099.0)
    assert len(calls) == 2
    watch.tick(1100.0)
    assert len(calls) == 3 and calls[2][0] == 1220.0
    watch.tick(1220.0)
    assert len(calls) == 4 and calls[3][0] == 1520.0
    watch.tick(1520.0)
    assert len(calls) == 5 and calls[4][0] == 2120.0
    watch.tick(2120.0)
    assert len(calls) == 6 and calls[5][0] == 2720.0
    rows = [json.loads(x) for x in wd._falls_path(tmp_path, BOT).read_text(
        encoding="utf-8").splitlines()]
    assert len({r["fall_id"] for r in rows}) == 1
    assert [r["attempt"] for r in rows if r["event"] == "outcome"] == [1, 2, 3, 4, 5, 6]
    assert all("processes_created_before_heartbeat" not in r
               for r in rows if r["event"] == "outcome")

    lock_state["value"] = "held"
    watch.tick(3000.0)
    watch.tick(3299.0)
    assert watch.backoff_index != 0
    watch.tick(3300.0)
    assert watch.backoff_index == 0
    lock_state["value"] = "free"
    watch.tick(4000.0)
    watch.tick(4020.0)
    assert len(calls) == 7 and calls[6][0] == 4040.0


def test_fall_log_has_evidence_relative_script_and_no_command_lines(
        tmp_path, monkeypatch):
    started(tmp_path)
    _defaults(tmp_path)
    inside = REPO / "scripts" / "run_model_paper.py"
    secret = "SUPERSECRET123"
    outside = tmp_path / "outside.py"
    outside.write_text("pass\n", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-B", "-c", "import time; time.sleep(60)",
         str(inside), str(outside), "--api-token", secret],
        stdin=subprocess.DEVNULL,
    )
    time.sleep(0.2)
    now = time.time()
    sup._atomic_json(sup._supervisor_state_path(tmp_path, BOT), {
        "pid": 7777, "heartbeat_ts": int(now * 1000),
        "accounts": {"A": {"pid": 111, "status": "running"},
                     "B": {"pid": 222, "status": "running"}},
    })
    try:
        monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda *a: "free")
        monkeypatch.setattr(sup, "_identify_worker", lambda *a, **k: ("stale", "gone"))
        monkeypatch.setattr(wd, "_recent_processes",
                            wd.__dict__["_recent_processes"])
        w = wd.Watchdog(tmp_path, BOT, start_fn=lambda args: 0)
        w.tick(now)
        w.tick(now + 1)
        rows = [json.loads(line) for line in
                wd._falls_path(tmp_path, BOT).read_text(encoding="utf-8").splitlines()]
        row, outcome = rows
        assert row["event"] == "fall" and outcome["event"] == "outcome"
        assert row["fall_id"] == outcome["fall_id"]
        for key in ("detected_ts_ms", "last_heartbeat_ts_ms", "supervisor_pid",
                    "worker_pids", "gone", "processes_created_before_heartbeat"):
            assert key in row
        assert row["gone"] == ["supervisor", "A", "B"]
        assert outcome["result"] == "revived"
        probes = row["processes_created_before_heartbeat"]
        match = [p for p in probes if p["script"] == "scripts/run_model_paper.py"]
        assert match
        assert all(set(p) == {"pid", "ppid", "name", "create_time", "script"}
                   for p in probes)
        assert all(p["script"] is None or not Path(p["script"]).is_absolute()
                   for p in probes)
        raw = wd._falls_path(tmp_path, BOT).read_text(encoding="utf-8")
        assert secret not in raw and "--api-token" not in raw
        assert str(inside) not in raw and str(outside) not in raw
    finally:
        _kill_tree(proc)


def test_script_metadata_only_relative_existing_file_in_repo():
    inside = REPO / "scripts" / "run_model_paper.py"
    assert wd._script_name(["python.exe", "-B", str(inside)]) == "scripts/run_model_paper.py"
    assert wd._script_name(["python.exe", "-c", "secret='PRIVATE_CANARY'"]) is None
    assert wd._script_name(["python.exe", "-Bc", "secret='PRIVATE_CANARY'"]) is None
    assert wd._script_name(["python.exe", str(REPO / "missing.py")]) is None
    assert wd._script_name(["python.exe", "scripts/run_model_paper.py"]) is None
    assert wd._script_name(["python.exe", "/tmp/outside.py"]) is None


def test_logs_rotate_to_single_backup_at_one_mb(tmp_path):
    log = wd._watchdog_log_path(tmp_path, BOT)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_bytes(b"a" * wd.LOG_MAX_BYTES)
    wd._safe_log("hello", path=log, level="INFO")
    assert log.is_file() and log.with_name("watchdog.log.1").is_file()
    assert not log.with_name("watchdog.log.2").exists()
    falls = wd._falls_path(tmp_path, BOT)
    falls.write_bytes(b"x" * wd.LOG_MAX_BYTES)
    wd._safe_append(falls, {"fall_id": "one", "event": "fall"})
    assert falls.with_name("falls.jsonl.1").is_file()
    assert not falls.with_name("falls.jsonl.2").exists()
    assert wd.count_falls(tmp_path, BOT) == 1
    with falls.open("a", encoding="utf-8") as fh:
        fh.write("not json\n")
    assert wd.count_falls(tmp_path, BOT) == 1


def test_public_start_survives_unopenable_diagnostic_log(tmp_path):
    wd._watchdog_log_path(tmp_path, BOT).mkdir(parents=True)
    try:
        assert wd.main(["start", "--state-root", str(tmp_path), "--interval", "0.2"]) == 0
        deadline = time.time() + 10
        while time.time() < deadline and not wd.watchdog_liveness(tmp_path, BOT)["running"]:
            time.sleep(0.05)
        assert wd.watchdog_liveness(tmp_path, BOT)["running"]
    finally:
        wd.main(["stop", "--state-root", str(tmp_path)])


def test_watchdog_stop_cannot_kill_unrelated_and_leftover_request_does_not_stop_later_start(
        tmp_path, monkeypatch):
    root = tmp_path / "paper"
    lock_path = wd._watchdog_lock_path(root, BOT)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [sys.executable, "-B", "-c",
         "import sys,time; from backend_nautilus.model_bot.state import FileLock; "
         "from pathlib import Path; l=FileLock(Path(sys.argv[1])); assert l.acquire(); "
         "print('ok',flush=True); time.sleep(60)", str(lock_path)],
        cwd=str(REPO), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "ok"
        monkeypatch.setattr(wd, "WATCHDOG_STOP_TIMEOUT_S", 0.3)
        assert wd.main(["stop", "--state-root", str(root)]) != 0
        assert holder.poll() is None
        request = wd._watchdog_stop_request_path(root, BOT)
        assert request.is_file()
    finally:
        _kill_tree(holder)
    # A later public start clears the leftover request before spawning.
    assert wd.main(["start", "--state-root", str(root), "--interval", "0.2"]) == 0
    assert not request.exists()
    deadline = time.time() + 10
    while time.time() < deadline and not wd.watchdog_liveness(root, BOT)["running"]:
        time.sleep(0.05)
    assert wd.watchdog_liveness(root, BOT)["running"]
    assert wd.main(["stop", "--state-root", str(root)]) == 0
    assert not wd.watchdog_liveness(root, BOT)["running"]


# ── status truthfulness ─────────────────────────────────────────────────────

def test_status_dead_supervisor_reports_real_workers_watchdog_and_meta(
        tmp_path, monkeypatch, capsys):
    root = tmp_path / "paper"
    sup_dir = sup._supervisor_dir(root, BOT)
    sup_dir.mkdir(parents=True, exist_ok=True)
    sup._atomic_json(sup._supervisor_state_path(root, BOT), {
        "pid": 999999, "dry_run": False,
        "accounts": {
            "A": {"status": "running", "pid": 12345, "restarts": 0,
                  "last_exit_reason": None},
            "B": {"status": "running", "pid": 67890, "restarts": 1,
                  "last_exit_reason": "crashed_exit_3"},
        },
    })
    (sup_dir / "intent.json").write_text(json.dumps({
        "want": "stop", "id": "id1", "ts_ms": 123}), encoding="utf-8")
    (sup_dir / "falls.jsonl").write_text(
        json.dumps({"fall_id": "one", "result": "revived"}) + "\n" +
        json.dumps({"fall_id": "two", "result": "revived"}) + "\n",
        encoding="utf-8")
    monkeypatch.setattr(sup, "_supervisor_liveness", lambda r, b: {
        "state": "dead", "alive": False, "locked": False, "pid": None,
        "detail": "dead: supervisor lock is free"})
    monkeypatch.setattr(wd, "watchdog_liveness", lambda r, b: {
        "running": True, "locked": True, "pid": None, "detail": "alive"})
    assert sup.main(["status", "--state-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "supervisor_running=False" in out and "dead" in out.lower()
    assert "status=running pid=12345" not in out
    assert "status=running pid=67890" not in out
    assert "worker A: status=dead" in out and "worker B: status=dead" in out
    assert "watchdog: running=True" in out and "falls=2" in out
    assert "intent: want=stop id=id1" in out
    assert "last_start" in out and "missing" in out

    assert wd.main(["status", "--state-root", str(root)]) == 0
    wd_out = capsys.readouterr().out
    assert "supervisor" in wd_out and "dead" in wd_out.lower()
    assert "intent: want=stop" in wd_out and "falls=2" in wd_out
    assert "last_start" in wd_out and "missing" in wd_out
    assert "worker A: status=dead" in wd_out


def test_status_tolerates_malformed_files_and_shows_live_worker(
        tmp_path, monkeypatch, capsys):
    root = tmp_path / "paper"
    folder = sup._account_dir(root, BOT, "A")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "state.json").write_text("{broken", encoding="utf-8")
    (folder / "worker.pid").write_text("{broken", encoding="utf-8")
    sup_dir = sup._supervisor_dir(root, BOT)
    sup_dir.mkdir(parents=True, exist_ok=True)
    (sup_dir / "supervisor_state.json").write_text("[1,2", encoding="utf-8")
    (sup_dir / "intent.json").write_text("not-json", encoding="utf-8")
    (sup_dir / "falls.jsonl").write_bytes(b"\xff\nnot-json\n")
    monkeypatch.setattr(sup, "_supervisor_liveness", lambda r, b: {
        "state": "dead", "alive": False, "locked": False, "pid": None,
        "detail": "dead"})
    assert sup.main(["status", "--state-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "worker A: status=dead" in out and "Traceback" not in out
    assert wd.main(["status", "--state-root", str(root)]) == 0
    out2 = capsys.readouterr().out
    assert "Traceback" not in out2

    # Real live worker while supervisor is dead is reported running with real pid.
    worker = subprocess.Popen(
        [sys.executable, "-B", "-c",
         "import sys,time; from backend_nautilus.model_bot.state import FileLock; "
         "from pathlib import Path; l=FileLock(Path(sys.argv[1])); assert l.acquire(); "
         "print('ok',flush=True); time.sleep(60)",
         str(folder / "worker.lock"), "run_model_paper.py",
         "--account", "A", "--bot-id", BOT, "--state-root", str(root)],
        cwd=str(REPO), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert worker.stdout.readline().strip() == "ok"
        born = psutil.Process(worker.pid).create_time()
        sup._atomic_json(folder / "worker.pid", {"pid": worker.pid, "create_time": born})
        sup._atomic_json(folder / "state.json", {"status": "running",
                                                 "last_heartbeat_ts": int(time.time() * 1000)})
        assert sup.main(["status", "--state-root", str(root)]) == 0
        out3 = capsys.readouterr().out
        assert f"worker A: status=running pid={worker.pid}" in out3
    finally:
        worker.kill()
        worker.wait(10)


def test_status_healthy_keeps_existing_worker_line_format(tmp_path, monkeypatch, capsys):
    root = tmp_path / "paper"
    sup_dir = sup._supervisor_dir(root, BOT)
    sup_dir.mkdir(parents=True, exist_ok=True)
    sup._atomic_json(sup._supervisor_state_path(root, BOT), {
        "dry_run": False,
        "accounts": {
            "A": {"status": "running", "pid": 10, "restarts": 0,
                  "last_exit_reason": None},
            "B": {"status": "paused", "pid": 20, "restarts": 2,
                  "last_exit_reason": "crashed_exit_1"},
        },
    })
    (sup_dir / "falls.jsonl").write_text("", encoding="utf-8")
    from types import SimpleNamespace
    monkeypatch.setattr(sup, "_supervisor_liveness", lambda r, b: {
        "state": "alive", "alive": True, "locked": True, "pid": 777,
        "detail": "alive: supervisor lock is held"})
    monkeypatch.setattr(
        sup, "_identify_worker",
        lambda r, b, account, **k: ("ours", SimpleNamespace(pid=10 if account == "A" else 20)))
    monkeypatch.setattr(wd, "watchdog_liveness", lambda r, b: {
        "running": False, "locked": False, "pid": None, "detail": "down"})
    assert sup.main(["status", "--state-root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "supervisor_running=True" in out
    assert "  worker A: status=running pid=10 restarts=0 last_exit=None" in out
    assert "  worker B: status=running pid=20 restarts=2 last_exit=crashed_exit_1" in out
    assert "falls=0" in out


def test_never_started_root_is_left_alone(tmp_path, monkeypatch):
    root = tmp_path / "empty" / "paper"
    monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda *a: "free")
    calls = []
    w = wd.Watchdog(root, BOT, start_fn=lambda args: calls.append(args) or 0)
    w.tick(1000.0)
    w.tick(1020.0)
    assert calls == []
    assert not wd._falls_path(root, BOT).exists()


def test_run_diagnostic_error_never_prevents_monitoring(tmp_path, monkeypatch):
    wd._watchdog_log_path(tmp_path, BOT).mkdir(parents=True)

    def reached_tick(*a):
        raise SystemExit(45)

    monkeypatch.setattr(wd.Watchdog, "tick", reached_tick)
    with pytest.raises(SystemExit) as exc:
        wd.main(["run", "--state-root", str(tmp_path)])
    assert exc.value.code == 45
