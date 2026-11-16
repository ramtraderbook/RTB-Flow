"""Native proof uses only owned synthetic Python processes and temporary files."""
import asyncio
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from backend_nautilus.approval import windows_process as target

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows primitive")
ROOT = Path(__file__).resolve().parents[2]


def command(code):
    return [sys.executable, "-I", "-S", "-B", "-c", code]


def launch(tmp_path, code, **kwargs):
    return target.WindowsJobProcess(
        command(code), cwd=tmp_path, run_timeout_s=kwargs.pop("run_timeout_s", 5),
        cleanup_timeout_s=3, **kwargs,
    )


def ready(path):
    deadline = time.monotonic() + 4
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert path.exists(), "synthetic process did not publish readiness"
    return json.loads(path.read_text())


def descendant_code(marker, *, parent_wait=False):
    return (
        "import json,subprocess,sys,time\nfrom pathlib import Path\n"
        "child=subprocess.Popen([sys.executable,'-I','-S','-B','-c',"
        "'import time; time.sleep(60)'])\n"
        f"Path({str(marker)!r}).write_text(json.dumps(child.pid))\n"
        + ("time.sleep(60)\n" if parent_wait else "")
    )


def child_handle(pid):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.OpenProcess(0x00100000, False, pid)
    assert handle, "known synthetic descendant must be alive before cleanup"
    return kernel, handle


def assert_dead(binding):
    kernel, handle = binding
    try:
        assert kernel.WaitForSingleObject(handle, 1000) == 0
    finally:
        assert kernel.CloseHandle(handle)


@pytest.mark.parametrize("field", ["run_timeout_s", "cleanup_timeout_s"])
@pytest.mark.parametrize("value", [False, 0, -1, float("inf"), float("nan"), "1", 10**400])
def test_invalid_budget_has_no_launch_or_files(tmp_path, monkeypatch, field, value):
    calls = []
    monkeypatch.setattr(target.subprocess, "Popen", lambda *a, **k: calls.append(a))
    budgets = {"run_timeout_s": 1, "cleanup_timeout_s": 1, field: value}
    with pytest.raises(ValueError, match=field):
        target.WindowsJobProcess(command("pass"), cwd=tmp_path, **budgets)
    assert calls == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("args", [[], "python", ["python", None], ["bad\x00path"]])
def test_invalid_command_has_no_effects(tmp_path, args):
    with pytest.raises(ValueError, match="args"):
        target.WindowsJobProcess(args, cwd=tmp_path, run_timeout_s=1, cleanup_timeout_s=1)
    assert list(tmp_path.iterdir()) == []


def test_pipe_and_unsupported_platform_refuse_before_launch(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(target.subprocess, "Popen", lambda *a, **k: calls.append(a))
    with pytest.raises(ValueError, match="PIPE"):
        launch(tmp_path, "pass", stdout=subprocess.PIPE)
    monkeypatch.setattr(target, "_WINDOWS", False)
    with pytest.raises(OSError, match="requires Windows"):
        launch(tmp_path, "pass")
    assert calls == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("code", [0, 7])
def test_exit_and_streams_are_exact(tmp_path, code):
    out, err = tmp_path / "stdout", tmp_path / "stderr"
    with out.open("wb") as stdout, err.open("wb") as stderr:
        with launch(tmp_path, f"import sys; print('out'); print('err',file=sys.stderr); sys.exit({code})",
                    stdout=stdout, stderr=stderr) as process:
            assert process.pid > 0
            assert process.wait() == code
            assert process.poll() == process.returncode == code
            process.terminate()  # terminal cleanup is idempotent
    assert out.read_bytes() == ("out" + os.linesep).encode()
    assert err.read_bytes() == ("err" + os.linesep).encode()


def test_deadline_cleans_descendant_after_direct_child_exits(tmp_path):
    marker = tmp_path / "descendant.json"
    with (tmp_path / "stdout").open("wb") as stdout:
        with launch(tmp_path, descendant_code(marker), stdout=stdout) as process:
            binding = child_handle(ready(marker))
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait()
            assert_dead(binding)


def test_explicit_termination_cleans_live_tree(tmp_path):
    marker = tmp_path / "descendant.json"
    with launch(tmp_path, descendant_code(marker, parent_wait=True)) as process:
        binding = child_handle(ready(marker))
        process.terminate()
        assert process.wait() != 0
        assert_dead(binding)


def test_assignment_failure_never_releases_payload(tmp_path, monkeypatch):
    marker, launched = tmp_path / "forbidden", []
    original = target.subprocess.Popen

    def record(*args, **kwargs):
        process = original(*args, **kwargs)
        launched.append(process)
        return process

    def reject(self, pid):
        raise OSError("assignment rejected")

    monkeypatch.setattr(target.subprocess, "Popen", record)
    monkeypatch.setattr(target._WindowsJob, "assign", reject)
    with pytest.raises(OSError, match="assignment rejected"):
        launch(tmp_path, f"from pathlib import Path; Path({str(marker)!r}).touch()")
    assert not marker.exists()
    assert len(launched) == 1 and launched[0].poll() is not None


def test_cleanup_timeout_message_never_repeats_the_command(tmp_path, monkeypatch):
    # str(TimeoutExpired) carries the full command line, which may hold a reserved window.
    process = launch(tmp_path, "import time; time.sleep(30)")
    try:
        def expire(self):
            raise subprocess.TimeoutExpired(["replay", "--from", "2026-02-01", "--to", "2026-02-28"], 3)
        monkeypatch.setattr(target._WindowsJob, "terminate", expire)
        with pytest.raises(target.ProcessCleanupError) as raised:
            process.terminate()
        assert str(raised.value) == (
            "owned process cleanup unconfirmed: process did not exit within the cleanup budget")
    finally:
        monkeypatch.undo()
        try:
            process.close()
        except target.ProcessCleanupError:
            pass  # Safety only; never suppress an assertion failure above.


def test_expired_cleanup_wait_redacts_command():
    # The real path: Popen.wait expires during cleanup (not an injected terminate failure).
    import threading

    class Job:
        def terminate(self): pass
        def active(self): return 0
        def close(self): pass

    class Process:
        stdin = None

        def wait(self, **kwargs):
            raise subprocess.TimeoutExpired(["replay", "--from", "2026-02-01", "--to", "2026-02-28"], 3)

    process = object.__new__(target.WindowsJobProcess)
    process._lock = threading.RLock()
    process._broken = None
    process._job = Job()
    process._proc = Process()
    process._assigned = True
    process.cleanup_timeout_s = 3
    with pytest.raises(target.ProcessCleanupError) as raised:
        process.terminate()
    assert str(raised.value) == (
        "owned process cleanup unconfirmed: process did not exit within the cleanup budget")


@pytest.mark.parametrize("method", ["terminate", "close"])
def test_cleanup_uncertainty_is_not_success(tmp_path, monkeypatch, method):
    marker = tmp_path / "descendant.json"
    calls = []
    process = launch(tmp_path, descendant_code(marker, parent_wait=True))
    try:
        binding = child_handle(ready(marker))

        def reject(self):
            calls.append("terminate")
            raise OSError("injected termination failure")

        monkeypatch.setattr(target._WindowsJob, "terminate", reject)
        with pytest.raises(target.ProcessCleanupError, match="cleanup") as first:
            process.terminate()
        assert_dead(binding)  # closing the owned handle still requests kill-on-close
        assert str(first.value) == (
            "owned process cleanup unconfirmed: injected termination failure"
        )
        for operation in (getattr(process, method), process.poll, process.wait):
            with pytest.raises(target.ProcessCleanupError) as repeated:
                operation()
            assert repeated.value is first.value
        with pytest.raises(target.ProcessCleanupError) as context:
            with process:
                pass
        assert context.value is first.value
        assert calls == ["terminate"]
    finally:
        monkeypatch.undo()
        try:
            process.close()
        except target.ProcessCleanupError:
            pass  # Safety only; never suppress an assertion failure above.


def test_controller_exit_closes_noninherited_job_handle(tmp_path):
    marker, go = tmp_path / "descendant.json", tmp_path / "go"
    controller = (
        "import os,sys,time\nfrom pathlib import Path\n"
        f"sys.path.insert(0,{str(ROOT)!r})\n"
        "from backend_nautilus.approval.windows_process import WindowsJobProcess\n"
        f"p=WindowsJobProcess({command(descendant_code(marker, parent_wait=True))!r},"
        f"cwd={str(tmp_path)!r},run_timeout_s=20,cleanup_timeout_s=3)\n"
        "deadline=time.monotonic()+6\n"
        f"while not Path({str(go)!r}).exists() and time.monotonic()<deadline: time.sleep(.01)\n"
        "os._exit(17)\n"
    )
    with launch(tmp_path, controller, run_timeout_s=10) as process:
        binding = child_handle(ready(marker))
        go.touch()
        assert_dead(binding)  # checked before outer wait/cleanup, not masked by it
        assert process.wait() == 17


@pytest.mark.parametrize("cancel", [False, True])
def test_wait_can_use_existing_async_thread_pattern(tmp_path, cancel):
    async def exercise(process):
        waiter = asyncio.create_task(asyncio.to_thread(process.wait))
        await asyncio.sleep(.05)
        if cancel:
            process.terminate()
        return await waiter

    with launch(tmp_path, "import time; time.sleep(.1)") as process:
        assert (asyncio.run(exercise(process)) == 0) is not cancel


def test_wrapper_ready_before_assignment_still_contains_descendant(tmp_path, monkeypatch):
    wrapper_ready, leaf_ready = tmp_path / "wrapper.json", tmp_path / "leaf.json"
    original_assign = target._WindowsJob.assign
    monkeypatch.setattr(target, "_WRAPPER", (
        "import os,json\nfrom pathlib import Path\n"
        f"Path({str(wrapper_ready)!r}).write_text(json.dumps(os.getpid()))\n"
        + target._WRAPPER
    ))

    def assign_after_wrapper_starts(self, pid):
        ready(wrapper_ready)
        original_assign(self, pid)

    monkeypatch.setattr(target._WindowsJob, "assign", assign_after_wrapper_starts)
    leaf = (
        "import os,json,time\nfrom pathlib import Path\n"
        f"Path({str(leaf_ready)!r}).write_text(json.dumps(os.getpid()))\n"
        "time.sleep(6)\n"
    )
    parent = f"import subprocess\nsubprocess.Popen({command(leaf)!r})\n"
    with launch(tmp_path, parent, run_timeout_s=1) as process:
        kernel, handle = child_handle(ready(leaf_ready))
        try:
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait()
            assert kernel.WaitForSingleObject(handle, 1000) == 0
        finally:
            # Fixture self-expiry AFTER assertions is safety, never product proof.
            try:
                assert kernel.WaitForSingleObject(handle, 7000) == 0
            finally:
                assert kernel.CloseHandle(handle)
