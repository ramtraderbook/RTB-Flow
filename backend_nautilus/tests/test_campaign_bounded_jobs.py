"""JobManager opt-in containment contracts, using synthetic workers only."""
import asyncio
import importlib
import json
import subprocess
import sys
import threading

import pytest
from fastapi import HTTPException

from backend_nautilus.api._subprocess_job import JobManager
from backend_nautilus.approval.windows_process import ProcessCleanupError


def manager(tmp_path, **kwargs):
    return JobManager(job_id_prefix="test", results_root=tmp_path,
                      logs_dir=tmp_path / "logs", scratch_dirname="jobs", **kwargs)


def run(coro):
    return asyncio.run(coro)


async def finish(m, job):
    while job.status == "running":
        await asyncio.sleep(.01)
    await asyncio.gather(*tuple(m._background_tasks))
    return m.get_status(job.job_id)


def factory(**kwargs):
    return importlib.import_module("backend_nautilus.approval.bounded_job_process").BoundedJobProcessFactory(**kwargs)


@pytest.mark.parametrize("key", ["run_timeout_s", "cleanup_timeout_s"])
@pytest.mark.parametrize("value", [0, -1, True, float("nan"), float("inf"), "1"])
def test_budgets_required_and_finite(key, value):
    with pytest.raises(ValueError, match=key):
        factory(**{"run_timeout_s": 2, "cleanup_timeout_s": 1, key: value})


def test_budgets_required():
    with pytest.raises(TypeError):
        factory()


def test_injected_success_and_nonzero_report(tmp_path):
    class Process:
        pid = 123
        def __init__(self, cmd, **kwargs):
            self.cmd = cmd
        def wait(self):
            path = self.cmd[self.cmd.index("--output") + 1]
            with open(path, "w") as f:
                json.dump({"verdict": "rejected"}, f)
            return 4
    async def scenario():
        m = manager(tmp_path, process_factory=Process)
        job = await m.spawn(cli_script=tmp_path / "fixture.py", cmd_args=[], output_filename_prefix="out", log_label="test")
        assert (await finish(m, job))["status"] == "done"
        assert m.get_result(job.job_id) == {"verdict": "rejected"}
        assert m.cancel(job.job_id)["status"] == "done"
    run(scenario())


@pytest.mark.parametrize("failure", [subprocess.TimeoutExpired(["fixture"], 1), ProcessCleanupError("uncertain")])
def test_wait_failure_never_promotes_existing_output(tmp_path, failure):
    class Process:
        pid = 123
        def __init__(self, cmd, **kwargs):
            with open(cmd[cmd.index("--output") + 1], "w") as f:
                f.write('{}')
        def wait(self):
            raise failure
    async def scenario():
        m = manager(tmp_path, process_factory=Process)
        job = await m.spawn(cli_script=tmp_path / "fixture.py", cmd_args=[], output_filename_prefix="out", log_label="test")
        status = await finish(m, job)
        assert status["status"] == "error"
        if isinstance(failure, subprocess.TimeoutExpired):
            assert status["error"] == "Subprocess timed out after 1 seconds"
        else:
            assert str(failure) in status["error"]
        with pytest.raises(HTTPException) as exc:
            m.get_result(job.job_id)
        assert exc.value.status_code == 404
    run(scenario())


@pytest.mark.parametrize("injected", [False, True])
@pytest.mark.parametrize("mode,expected", [
    ("zero", {"status": "done", "returncode": 0}),
    ("nonzero", {"status": "error", "returncode": 7, "error": "Exit code 7. Last log:\n"}),
    ("report", {"status": "done", "returncode": 7}),
    ("cancelled", {"status": "cancelled", "returncode": 9}),
    ("exception", {"status": "error", "error": "wait failed"}),
])
def test_shared_terminal_contract(tmp_path, monkeypatch, injected, mode, expected):
    # Pins what every JobManager user sees; only timeout text was changed on purpose.
    from backend_nautilus.api import _subprocess_job as module

    release = threading.Event()

    class Process:
        pid = 123

        def __init__(self, cmd, **kwargs):
            if mode == "report":
                with open(cmd[cmd.index("--output") + 1], "w") as stream:
                    stream.write("{}")

        def terminate(self):
            release.set()

        def wait(self):
            if mode == "cancelled":
                assert release.wait(2)
                return 9
            if mode == "exception":
                raise RuntimeError("wait failed")
            return 0 if mode == "zero" else 7

    monkeypatch.setattr(module.subprocess, "Popen", Process)

    async def scenario():
        m = manager(tmp_path, process_factory=Process if injected else None)
        job = await m.spawn(cli_script=tmp_path / "never-run.py", cmd_args=[],
                            output_filename_prefix="out", log_label="test")
        if mode == "cancelled":
            m.cancel(job.job_id)
        status = await finish(m, job)
        assert {k: v for k, v in status.items() if k != "job_id"} == expected

    run(scenario())


def test_timeout_error_never_echoes_command_arguments(tmp_path):
    # A reserved OOS window travels as --from/--to; the stored error must not repeat it.
    class Process:
        pid = 123
        def __init__(self, cmd, **kwargs):
            self.cmd = cmd
        def wait(self):
            raise subprocess.TimeoutExpired(self.cmd, 1)
    async def scenario():
        m = manager(tmp_path, process_factory=Process)
        job = await m.spawn(cli_script=tmp_path / "fixture.py",
            cmd_args=["--from", "2026-02-01", "--to", "2026-02-28"],
            output_filename_prefix="out", log_label="test")
        status = await finish(m, job)
        assert status["status"] == "error"
        assert status["error"] == "Subprocess timed out after 1 seconds"
        assert "2026-02" not in json.dumps(status)
    run(scenario())


def test_cancel_uncertainty_is_error_and_single_flight(tmp_path):
    release = threading.Event()
    class Process:
        pid = 123
        def __init__(self, cmd, **kwargs): pass
        def wait(self):
            release.wait(2)
            raise ProcessCleanupError("uncertain")
        def terminate(self):
            release.set()
            raise ProcessCleanupError("uncertain")
    async def scenario():
        m = manager(tmp_path, process_factory=Process)
        job = await m.spawn(cli_script=tmp_path / "fixture.py", cmd_args=[], output_filename_prefix="out", log_label="test")
        status = m.cancel(job.job_id)
        assert status["status"] == "error" and "uncertain" in status["error"]
        assert (await finish(m, job))["status"] == "error"
        assert m.cancel(job.job_id) == m.get_status(job.job_id)
        with pytest.raises(HTTPException): m.get_result(job.job_id)
        with pytest.raises(HTTPException) as exc:
            await m.spawn(cli_script=tmp_path / "fixture.py", cmd_args=[], output_filename_prefix="out", log_label="test")
        assert exc.value.status_code == 409
    run(scenario())


def test_default_process_success(tmp_path, monkeypatch):
    from backend_nautilus.api import _subprocess_job as module
    monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(module, "resolve_nautilus_python", lambda: sys.executable)
    script = tmp_path / "worker.py"
    script.write_text("import json,sys; open(sys.argv[sys.argv.index('--output')+1], 'w').write(json.dumps({'ok': True}))")
    async def scenario():
        m = manager(tmp_path)
        job = await m.spawn(cli_script=script, cmd_args=[], output_filename_prefix="out", log_label="test")
        assert (await finish(m, job))["status"] == "done"
        assert m.get_result(job.job_id) == {"ok": True}
        assert m.cancel(job.job_id)["status"] == "done"
    run(scenario())


def test_falsey_factory_never_falls_back(tmp_path, monkeypatch):
    from backend_nautilus.api import _subprocess_job as module
    class Factory:
        def __bool__(self): return False
        def __call__(self, *args, **kwargs): raise ProcessCleanupError("refused")
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **kw: pytest.fail("uncontained fallback"))
    async def scenario():
        m = manager(tmp_path, process_factory=Factory())
        with pytest.raises(HTTPException):
            await m.spawn(cli_script=tmp_path / "fixture.py", cmd_args=[], output_filename_prefix="out", log_label="test")
        assert m.get_status(next(iter(m.jobs)))["status"] == "error"
    run(scenario())


def test_injected_launch_failure_fails_closed(tmp_path):
    def broken(*args, **kwargs):
        raise ProcessCleanupError("launch cleanup uncertain")
    async def scenario():
        m = manager(tmp_path, process_factory=broken)
        with pytest.raises(HTTPException) as exc:
            await m.spawn(cli_script=tmp_path / "fixture.py", cmd_args=[], output_filename_prefix="out", log_label="test")
        assert exc.value.status_code == 500
        job_id = next(iter(m.jobs))
        assert m.get_status(job_id)["status"] == "error"
        with pytest.raises(HTTPException) as exc:
            await m.spawn(cli_script=tmp_path / "fixture.py", cmd_args=[], output_filename_prefix="out", log_label="test")
        assert exc.value.status_code == 409
    run(scenario())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows containment")
def test_real_bounded_success_and_nonzero(tmp_path, monkeypatch):
    from backend_nautilus.api import _subprocess_job as module
    monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(module, "resolve_nautilus_python", lambda: sys.executable)
    script = tmp_path / "worker.py"
    script.write_text("import json,sys; open(sys.argv[sys.argv.index('--output')+1], 'w').write(json.dumps({'ok': True})); sys.exit(int(sys.argv[1]))")
    async def scenario():
        m = manager(tmp_path, process_factory=factory(run_timeout_s=5, cleanup_timeout_s=2))
        for code in (0, 4):
            job = await m.spawn(cli_script=script, cmd_args=[str(code)], output_filename_prefix="out", log_label="test")
            assert (await finish(m, job))["status"] == "done"
            assert m.get_result(job.job_id) == {"ok": True}
            assert m.get_status(job.job_id)["returncode"] == code
    run(scenario())


@pytest.mark.skipif(sys.platform != "win32", reason="Windows containment")
def test_real_bounded_timeout_and_cancel(tmp_path, monkeypatch):
    from backend_nautilus.api import _subprocess_job as module
    monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(module, "resolve_nautilus_python", lambda: sys.executable)
    script = tmp_path / "worker.py"
    script.write_text("import time; time.sleep(10)")
    async def scenario():
        m = manager(tmp_path, process_factory=factory(run_timeout_s=.3, cleanup_timeout_s=2))
        job = await m.spawn(cli_script=script, cmd_args=[], output_filename_prefix="out", log_label="test")
        assert (await finish(m, job))["status"] == "error"
        job = await m.spawn(cli_script=script, cmd_args=[], output_filename_prefix="out", log_label="test")
        assert m.cancel(job.job_id)["status"] == "cancelled"
        assert (await finish(m, job))["status"] == "cancelled"
        assert m.cancel(job.job_id)["status"] == "cancelled"
    run(scenario())
