import time

import psutil
import pytest

from backend_nautilus.model_bot.state import FileLock
from scripts import keep_marea_alive as wd
from scripts import model_paper_supervisor as sup

BOT = "btc_multi_signal_v1"


def started(root):
    p = sup._started_marker_path(root, BOT)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.touch()


def test_s14_legacy_dry_run_does_not_restart_live(tmp_path):
    p = sup._supervisor_state_path(tmp_path, BOT)
    sup._atomic_json(p, {"dry_run": True})
    assert wd._build_start_args(tmp_path, BOT).dry_run


def test_s14_stop_persists_intent_on_lock_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(sup, "_acquire_operation_lock", lambda *a: None)
    assert sup.main(["stop", "--state-root", str(tmp_path)]) == 1
    assert sup._stop_intent_path(tmp_path, BOT).is_file()


def test_s14_access_denied_is_not_death(tmp_path, monkeypatch):
    lock = FileLock(sup._lock_path(tmp_path, BOT))
    assert lock.acquire()
    try:
        sup._write_supervisor_identity(tmp_path, BOT)

        def denied(pid):
            raise psutil.AccessDenied(pid)

        monkeypatch.setattr(psutil, "Process", denied)
        live = sup._supervisor_liveness(tmp_path, BOT)
        assert live["locked"] and "dead" not in live["detail"].lower()
    finally:
        lock.release()


def test_s14_status_does_not_reuse_dead_worker_snapshot(tmp_path, monkeypatch, capsys):
    sup._atomic_json(sup._supervisor_state_path(tmp_path, BOT), {
        "accounts": {"A": {"status": "running", "pid": 12345}},
    })
    monkeypatch.setattr(sup, "_supervisor_liveness", lambda *a: {"alive": True})
    assert sup.main(["status", "--state-root", str(tmp_path)]) == 0
    assert "worker A: status=running" not in capsys.readouterr().out


def test_s14_failed_fall_append_cannot_skip_backoff(tmp_path, monkeypatch):
    started(tmp_path)
    calls = []

    def fail_write(*a):
        raise PermissionError("test log unavailable")

    monkeypatch.setattr(wd, "append_jsonl", fail_write)
    watch = wd.Watchdog(tmp_path, BOT, start_fn=lambda a: calls.append(a) or 1)
    for now in (1000.0, 1020.0, 1020.1, 1020.2):
        try:
            watch.tick(now)
        except PermissionError:
            pass
    assert len(calls) == 1


def test_s14_fall_is_logged_even_if_stop_prevents_retry(tmp_path):
    started(tmp_path)
    watch = wd.Watchdog(tmp_path, BOT, start_fn=lambda _: pytest.fail("revived"))
    watch.next_attempt = 2000
    watch.tick(1000)
    watch.tick(1020)
    assert sup.main(["stop", "--state-root", str(tmp_path)]) == 0
    watch.tick(2020)
    assert wd.count_falls(tmp_path, BOT) == 1


def test_s14_unopenable_diagnostic_log_does_not_prevent_monitoring(tmp_path, monkeypatch):
    started(tmp_path)
    wd._watchdog_log_path(tmp_path, BOT).mkdir()

    def reached_tick(*a):
        raise SystemExit(45)

    monkeypatch.setattr(wd.Watchdog, "tick", reached_tick)
    with pytest.raises(SystemExit) as exc:
        wd.main(["run", "--state-root", str(tmp_path)])
    assert exc.value.code == 45


def test_s14_fall_metadata_does_not_echo_secret_argument():
    assert wd._script_name(
        ["python.exe", "-c", "pass", "--password", "PRIVATE_CANARY.py"]
    ) != "PRIVATE_CANARY.py"


def test_s14_watchdog_stop_cannot_target_unrelated_identity(tmp_path, monkeypatch):
    started(tmp_path)
    lock = FileLock(wd._watchdog_lock_path(tmp_path, BOT))
    assert lock.acquire()
    terminations = []

    class Unrelated:
        def is_running(self):
            return not terminations

        def status(self):
            return psutil.STATUS_RUNNING

        def create_time(self):
            return 100.0

        def cmdline(self):
            return ["python.exe", "-c", "pass"]

        def terminate(self):
            terminations.append(True)

        def wait(self, timeout):
            return 0

    try:
        sup._atomic_json(wd._watchdog_identity_path(tmp_path, BOT), {
            "pid": 12345, "create_time": 100.0, "bot_id": BOT,
            "state_root": str(tmp_path.resolve()),
        })
        monkeypatch.setattr(psutil, "Process", lambda pid: Unrelated())
        assert wd.main(["stop", "--state-root", str(tmp_path)]) != 0
        assert not terminations
    finally:
        lock.release()
