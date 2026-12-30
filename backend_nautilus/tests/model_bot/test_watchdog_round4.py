"""Round 4: one atomic owner record carries order + launch options."""
from __future__ import annotations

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

from backend_nautilus.tests.model_bot.test_watchdog_races import (
    BOT, Scratch, _cleanup as cleanup, counts, wait_for,
)
from scripts import keep_marea_alive as wd
from scripts import model_paper_supervisor as sup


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


def test_order_and_options_share_one_atomic_write_and_denied_start_leaves_stop(
        tmp_path):
    sc = Scratch(tmp_path)
    root = tmp_path / "state"
    try:
        assert sc.start(root, timeout=60).returncode == 0
        ip = sup._intent_path(root, BOT)
        run = json.loads(ip.read_text(encoding="utf-8"))
        assert run["want"] == "run" and isinstance(run["options"], dict)
        assert run["options"]["dry_run"] is False
        assert not hasattr(sup, "_last_start_path")
        assert not (ip.parent / "last_start.json").exists()

        assert sc.stop(root, timeout=60).returncode == 0
        stopped = json.loads(ip.read_text(encoding="utf-8"))
        assert stopped["want"] == "stop" and "options" not in stopped
        stopped_id = stopped["id"]

        # The verifier's blocker: share-deny the single record during a whole start.
        sealed = seal(ip)
        try:
            result = sc.run_script(
                "model_paper_supervisor.py",
                ["start", "--dry-run", "--decision-source", str(tmp_path / "x"),
                 "--state-root", str(root)], timeout=30)
        finally:
            close_seal(sealed)
        assert result.returncode != 0
        assert "nothing launched" in result.stdout.lower()
        assert "Traceback" not in result.stdout
        assert counts(root) == (0, 0, 0)
        after = json.loads(ip.read_text(encoding="utf-8"))
        assert after["want"] == "stop" and after["id"] == stopped_id

        # After release, the watchdog sees the whole previous stop order and does nothing.
        assert sc.watchdog_start(root, interval=0.3).returncode == 0
        time.sleep(2.0)
        assert counts(root) == (0, 0, 0)
        assert sup.intent_result(root, BOT)["state"] == "stop"
    finally:
        cleanup(sc, root)


def test_revival_options_come_from_the_same_run_record(tmp_path):
    sc = Scratch(tmp_path)
    root = tmp_path / "state"
    try:
        assert sc.start(root, timeout=60).returncode == 0
        ip = sup._intent_path(root, BOT)
        rec = json.loads(ip.read_text(encoding="utf-8"))
        assert rec["options"]["dry_run"] is False
        # Replace the record with a complete new run record; no last_start exists.
        sup._write_intent(root, BOT, "run", {
            "decision_source": str(tmp_path / "custom source"),
            "config": None, "dry_run": True, "synthetic_decisions": False,
            "synthetic_stage_seconds": 45.0, "poll_interval": None,
            "log_level": "info"})
        assert not (ip.parent / "last_start.json").exists()
        old_pid = int((root / BOT / "_supervisor" / "supervisor.pid").read_text())
        # Kill everything; watchdog revival must use the record's options.
        for path in (root / BOT / "_supervisor" / "supervisor.pid",
                     root / BOT / "A" / "worker.pid", root / BOT / "B" / "worker.pid"):
            raw = path.read_bytes()
            pid = int(raw) if raw.strip().isdigit() else int(json.loads(raw)["pid"])
            try: psutil.Process(pid).kill()
            except psutil.Error: pass
        assert sc.watchdog_start(root, interval=0.35).returncode == 0
        live = wait_for(lambda: counts(root) == (1, 1, 1) and
                        int((root / BOT / "_supervisor" / "supervisor.pid").read_text()) != old_pid,
                        timeout=45)
        assert live
        cmd = psutil.Process(int((root / BOT / "_supervisor" / "supervisor.pid").read_text())).cmdline()
        assert "--dry-run" in cmd
        assert str(tmp_path / "custom source") in cmd
    finally:
        cleanup(sc, root)


def test_start_ignores_stale_supervisor_state_for_partial(tmp_path, monkeypatch, capsys):
    root = tmp_path / "paper"
    sup._atomic_json(sup._supervisor_state_path(root, BOT), {
        "pid": 111111,
        "accounts": {"A": {"status": "blocked"}, "B": {"status": "blocked"}}})

    def fake_spawn(cmd, log_path, cwd):
        return 222222

    monkeypatch.setattr(sup, "_spawn_detached", fake_spawn)
    monkeypatch.setattr(sup, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(sup, "_supervisor_liveness", lambda *a: {
        "state": "alive", "alive": True, "locked": True, "pid": 222222, "detail": "alive"})
    monkeypatch.setattr(sup, "_identify_worker", lambda *a, **k: ("stale", "gone"))
    monkeypatch.setattr(sup, "START_TIMEOUT_S", 0.8)
    rc = sup.main(["start", "--dry-run", "--state-root", str(root)])
    out = capsys.readouterr()
    assert rc == 1
    assert "partial" not in (out.out + out.err).lower()
    assert wd.Watchdog(root, BOT)._outcome_result(1) == "failed_rc_1"


def test_waiting_start_overtaken_by_newer_stop_says_cancelled_not_partial(
        tmp_path, monkeypatch, capsys):
    root = tmp_path / "paper"
    sup._atomic_json(sup._supervisor_state_path(root, BOT), {
        "pid": 999997,
        "accounts": {"A": {"status": "blocked"}, "B": {"status": "blocked"}}})

    def fake_spawn(cmd, log_path, cwd):
        sup._write_intent(root, BOT, "stop")
        return 999997

    monkeypatch.setattr(sup, "_spawn_detached", fake_spawn)
    monkeypatch.setattr(sup, "_pid_alive", lambda pid: pid == 999997)
    monkeypatch.setattr(sup, "_supervisor_liveness", lambda *a: {
        "state": "alive", "alive": True, "locked": True, "pid": 999997, "detail": "alive"})
    monkeypatch.setattr(sup, "_identify_worker", lambda *a, **k: ("stale", "gone"))
    monkeypatch.setattr(sup, "START_TIMEOUT_S", 0.8)
    rc = sup.main(["start", "--dry-run", "--state-root", str(root)])
    out = capsys.readouterr()
    text = (out.out + out.err).lower()
    assert rc == 1
    assert "cancelled by a newer stop" in text
    assert "partial" not in text


def test_watchdog_logs_once_when_order_is_missing(tmp_path, monkeypatch):
    root = tmp_path / "paper"
    sup._started_marker_path(root, BOT).parent.mkdir(parents=True, exist_ok=True)
    sup._started_marker_path(root, BOT).touch()
    calls = []
    monkeypatch.setattr(sup, "_probe_supervisor_lock", lambda *a: "free")
    w = wd.Watchdog(root, BOT, start_fn=lambda a: calls.append(a) or 0)
    for now in (1000.0, 1020.0, 1040.0):
        w.tick(now)
    assert calls == []
    log = wd._watchdog_log_path(root, BOT).read_text(encoding="utf-8")
    assert sum("order is missing" in line for line in log.splitlines()) == 1
