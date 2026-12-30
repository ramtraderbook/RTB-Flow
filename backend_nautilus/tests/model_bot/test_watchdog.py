"""Watchdog (S14): revive MAREA, respect owner intent, log every fall."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from backend_nautilus.model_bot.state import FileLock
from scripts import keep_marea_alive as wd
from scripts import model_paper_supervisor as sup

BOT = "btc_multi_signal_v1"
REPO = Path(__file__).resolve().parents[3]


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
    sup._atomic_json(sup._last_start_path(root, BOT), {
        "bot_id": BOT, "state_root": str(root),
        "decision_source": None, "config": None, "dry_run": False,
        "synthetic_decisions": False, "synthetic_stage_seconds": 45.0,
        "poll_interval": None, "log_level": "info",
    })
    sup._write_intent(root, BOT, "run")
    return root


def _spawn_hold(lock_path: Path, extra: list[str] | None = None):
    code = (
        "import sys,time; from backend_nautilus.model_bot.state import FileLock; "
        "from pathlib import Path; l=FileLock(Path(sys.argv[1])); assert l.acquire(); "
        "print('ok',flush=True); time.sleep(60)"
    )
    args = [sys.executable, "-B", "-c", code, str(lock_path)] + (extra or [])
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


def test_fall_revives_with_same_state_root_after_two_dead_checks(tmp_path, monkeypatch):
    root = _make_started_root(tmp_path)
    monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda r, b: "free")
    calls = []

    def start(args):
        calls.append(args)
        return 0

    w = wd.Watchdog(root, BOT, interval=20.0, start_fn=start)
    w.tick(1000.0)
    assert calls == []
    w.tick(1020.0)
    assert len(calls) == 1
    assert Path(calls[0].state_root) == root and calls[0].bot_id == BOT


def test_watchdog_start_path_never_writes_intent(tmp_path, monkeypatch):
    root = _make_started_root(tmp_path)
    sup._write_intent(root, BOT, "run")
    before = sup.read_intent(root, BOT)
    seen = {}

    def fake_start(args, **kwargs):
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda r, b: "free")
    monkeypatch.setattr(sup, "cmd_start", fake_start)
    w = wd.Watchdog(root, BOT)
    w.tick(1000.0)
    w.tick(1020.0)
    assert seen.get("write_intent") is False
    assert seen.get("_operation_lock_held") is True
    assert sup.read_intent(root, BOT)["id"] == before["id"]


def test_quick_crash_after_revival_waits_backoff_until_stable(tmp_path, monkeypatch):
    root = _make_started_root(tmp_path)
    monkeypatch.setattr(wd, "BACKOFF_S", (20.0, 60.0))
    monkeypatch.setattr(wd, "STABLE_RESET_S", 100.0)
    state = {"alive": False}
    monkeypatch.setattr(sup, "_probe_supervisor_lock",
                        lambda r, b: "held" if state["alive"] else "free")
    calls = []

    def start(args):
        calls.append(args)
        state["alive"] = True
        return 0

    w = wd.Watchdog(root, BOT, start_fn=start)
    w.tick(1000.0)
    w.tick(1020.0)
    assert len(calls) == 1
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
    monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda r, b: "free")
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


def test_surviving_orphan_worker_is_handled_by_supervisor_path(tmp_path, monkeypatch):
    root = _make_started_root(tmp_path)
    folder = sup._account_dir(root, BOT, "B")
    extra = ["run_model_paper.py", "--account", "B", "--bot-id", BOT,
             "--state-root", str(root)]
    worker = _spawn_hold(folder / "worker.lock", extra)
    try:
        import psutil

        proc = psutil.Process(worker.pid)
        (folder / "worker.pid").write_text(
            json.dumps({"pid": proc.pid, "create_time": proc.create_time()}),
            encoding="utf-8")
        monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda r, b: "free")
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
            wd._falls_path(root, BOT).read_text(encoding="utf-8").splitlines()[-1])
        assert record["result"] == "revived"
    finally:
        _kill(worker)


def test_blocked_orphan_is_logged_and_watchdog_waits(tmp_path, monkeypatch):
    root = _make_started_root(tmp_path)
    monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda r, b: "free")
    calls = []

    def start(args):
        calls.append(args)
        sup._atomic_json(sup._supervisor_state_path(root, BOT), {
            "accounts": {"B": {"status": "blocked"}}})
        return 1

    w = wd.Watchdog(root, BOT, start_fn=start)
    w.tick(1000.0)
    w.tick(1020.0)
    assert len(calls) == 1
    rows = [json.loads(line) for line in
            wd._falls_path(root, BOT).read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["result"] == "partial"
    w.tick(1030.0)
    assert len(calls) == 1
    w.tick(1040.0)
    assert len(calls) == 2


def test_second_watchdog_refuses_and_stop_does_not_stop_marea(tmp_path):
    root = _make_started_root(tmp_path)
    lock_path = sup._lock_path(root, BOT)
    marea = _spawn_hold(lock_path)
    try:
        assert wd.main(["start", "--state-root", str(root), "--interval", "0.2"]) == 0
        deadline = time.time() + 10
        while time.time() < deadline and not wd.watchdog_liveness(root, BOT)["running"]:
            time.sleep(0.05)
        assert wd.watchdog_liveness(root, BOT)["running"]
        assert wd.main(["start", "--state-root", str(root), "--interval", "0.2"]) == 1
        assert wd.main(["stop", "--state-root", str(root)]) == 0
        assert not wd.watchdog_liveness(root, BOT)["running"]
        assert marea.poll() is None
        assert sup._supervisor_liveness(root, BOT)["state"] == "alive"
    finally:
        try:
            wd.main(["stop", "--state-root", str(root)])
        except Exception:
            pass
        _kill(marea)


def test_watchdog_status_json_is_tolerant(tmp_path, capsys):
    root = tmp_path / "paper"
    sup_dir = sup._supervisor_dir(root, BOT)
    sup_dir.mkdir(parents=True, exist_ok=True)
    (sup_dir / "intent.json").write_text("{broken", encoding="utf-8")
    assert wd.main(["status", "--state-root", str(root), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    for key in ("running", "falls", "supervisor", "intent", "last_start_missing"):
        assert key in payload
    assert payload["last_start_missing"] is True
