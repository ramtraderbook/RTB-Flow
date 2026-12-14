import json
import os
import subprocess
import sys
import time

import pytest

from backend_nautilus.api import fresh_run_artifacts as artifacts


def _attempt(tmp_path, pid, started_at_ns):
    run_dir = artifacts.prepare_fresh_artifacts(
        result_root=tmp_path, nautilus_run_id="naut_liveness",
        expected_binding={}, yaml_content="name: test\n", argv=["python"],
        process_identity={"pid": pid, "started_at_ns": started_at_ns},
    )
    binding = json.loads((run_dir / "request.json").read_text())["expected_binding"]
    return run_dir, binding


def test_current_process_and_nonexistent_pid():
    assert artifacts._pid_is_alive(os.getpid()) is artifacts.ProcessLiveness.ALIVE
    assert artifacts._pid_is_alive(2_000_000_000) is artifacts.ProcessLiveness.DEAD


def test_exited_child_is_dead():
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=30)
    assert artifacts._pid_is_alive(child.pid) is artifacts.ProcessLiveness.DEAD


def test_live_child_recovery_without_completion(tmp_path, monkeypatch):
    started = time.time_ns()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        run_dir, binding = _attempt(tmp_path, child.pid, started)
        if os.name == "nt":
            monkeypatch.setattr(os, "kill", lambda *_: pytest.fail("Windows must not call os.kill"))
        result = artifacts.recover_fresh_dispatch(tmp_path, run_dir.name, binding)
        assert result == {"nautilus_run_id": run_dir.name, "artifact_dir": str(run_dir), "recovered": True}
    finally:
        child.terminate()
        child.wait(timeout=30)


@pytest.mark.skipif(os.name != "nt", reason="Windows process API")
def test_access_denied_is_unknown_and_recovers(tmp_path, monkeypatch):
    run_dir, binding = _attempt(tmp_path, os.getpid(), time.time_ns())
    monkeypatch.setattr(artifacts, "_open_windows_process", lambda pid: (None, 5))
    monkeypatch.setattr(os, "kill", lambda *_: pytest.fail("Windows must not call os.kill"))
    assert artifacts._pid_is_alive(os.getpid()) is artifacts.ProcessLiveness.UNKNOWN
    assert artifacts.recover_fresh_dispatch(tmp_path, run_dir.name, binding)["recovered"] is True


@pytest.mark.skipif(os.name != "nt", reason="Windows process API")
def test_reused_pid_is_dead(tmp_path, monkeypatch):
    started = time.time_ns() - 10_000_000_000
    run_dir, binding = _attempt(tmp_path, os.getpid(), started)
    monkeypatch.setattr(os, "kill", lambda *_: pytest.fail("Windows must not call os.kill"))
    monkeypatch.setattr(artifacts, "_windows_creation_ns", lambda *_: started + 6_000_000_000)
    assert artifacts._pid_is_alive(os.getpid(), started) is artifacts.ProcessLiveness.UNKNOWN
    assert artifacts.recover_fresh_dispatch(tmp_path, run_dir.name, binding)['recovered'] is True


@pytest.mark.skipif(os.name != "nt", reason="Windows process API")
def test_self_binding_uses_child_creation_after_slow_artifact_writes(tmp_path, monkeypatch):
    started = time.time_ns() - 60_000_000_000
    run_dir, binding = _attempt(tmp_path, 0, started)
    creation = started + 30_000_000_000
    monkeypatch.setattr(artifacts, "_process_creation_ns", lambda pid: creation)
    monkeypatch.setattr(artifacts, "_windows_creation_ns", lambda *_: creation)
    artifacts.self_bind_fresh_process_identity(environ={"RTB_FRESH_ARTIFACT_DIR": str(run_dir), "RTB_FRESH_STARTED_AT_NS": str(started)}, pid=os.getpid())
    assert artifacts.recover_fresh_dispatch(tmp_path, run_dir.name, binding)["recovered"] is True
    monkeypatch.setattr(artifacts, "_windows_creation_ns", lambda *_: creation + 100)
    with pytest.raises(artifacts.FreshDispatchOrphaned):
        artifacts.recover_fresh_dispatch(tmp_path, run_dir.name, binding)


@pytest.mark.parametrize("tamper,message", [
    ("argv", "Fresh dispatch argv or run identity mismatch"),
    ("binding", "Fresh dispatch binding mismatch"),
    ("strategy", "Fresh dispatch strategy artifact mismatch"),
])
def test_tampering_is_rejected_before_probe(tmp_path, monkeypatch, tamper, message):
    run_dir, binding = _attempt(tmp_path, os.getpid(), time.time_ns())
    if tamper == "strategy":
        (run_dir / "strategy.yaml").write_text("name: tampered\n")
    else:
        path = run_dir / ("run-manifest.json" if tamper == "argv" else "request.json")
        data = json.loads(path.read_text())
        if tamper == "argv":
            data["argv"] = ["tampered"]
        else:
            data["expected_binding"]["extra"] = True
        path.write_text(json.dumps(data))
    before = {p.name: p.read_bytes() for p in run_dir.iterdir()}
    monkeypatch.setattr(artifacts, "_pid_is_alive", lambda *_: pytest.fail("probe called"))
    with pytest.raises(artifacts.ArtifactVerificationError) as error:
        artifacts.recover_fresh_dispatch(tmp_path, run_dir.name, binding)
    assert str(error.value) == message
    assert {p.name: p.read_bytes() for p in run_dir.iterdir()} == before


@pytest.mark.skipif(os.name != "nt", reason="Windows process API")
@pytest.mark.parametrize("offset,dead", [(-1, False), (5_000_000_000, False), (5_000_000_001, True)])
def test_pid_reuse_boundary(tmp_path, monkeypatch, offset, dead):
    started = time.time_ns()
    run_dir, binding = _attempt(tmp_path, os.getpid(), started)
    monkeypatch.setattr(artifacts, "_windows_creation_ns", lambda *_: started + offset)
    monkeypatch.setattr(os, "kill", lambda *_: pytest.fail("Windows must not call os.kill"))
    before = {p.name: p.read_bytes() for p in run_dir.iterdir()}
    assert artifacts._pid_is_alive(os.getpid(), started) is (artifacts.ProcessLiveness.UNKNOWN if dead else artifacts.ProcessLiveness.ALIVE)
    assert artifacts.recover_fresh_dispatch(tmp_path, run_dir.name, binding) == {
        "nautilus_run_id": run_dir.name, "artifact_dir": str(run_dir), "recovered": True,
    }
    assert {p.name: p.read_bytes() for p in run_dir.iterdir()} == before
