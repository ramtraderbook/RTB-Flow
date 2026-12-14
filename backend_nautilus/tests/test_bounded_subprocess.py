"""Contract tests use owned temporary files and synthetic processes only."""
import importlib
import json
import subprocess
import sys

import pytest

from backend_nautilus.approval.windows_process import ProcessCleanupError
from backend_nautilus.tests.test_campaign_semantic_inputs import YAML, store


def target():
    return importlib.import_module("backend_nautilus.approval.bounded_subprocess")


def runner(module, **budgets):
    return module.BoundedSubprocessRunner(
        **{"run_timeout_s": 5, "cleanup_timeout_s": 2, **budgets},
    )


def capture_files(module, monkeypatch):
    opened = []
    original = module.TemporaryFile

    def capture():
        file = original()
        opened.append(file)
        return file

    monkeypatch.setattr(module, "TemporaryFile", capture)
    return opened


@pytest.mark.parametrize("field", ["run_timeout_s", "cleanup_timeout_s"])
@pytest.mark.parametrize("value", [True, 0, -1, float("inf"), float("nan"), "1", 10**400])
def test_explicit_finite_budgets_reject_before_effects(monkeypatch, field, value):
    module = target()
    monkeypatch.setattr(module, "TemporaryFile", lambda: pytest.fail("capture created"))
    monkeypatch.setattr(module, "WindowsJobProcess", lambda *a, **k: pytest.fail("launched"))
    with pytest.raises(ValueError, match=field):
        runner(module, **{field: value})


def test_optional_spawn_callback_receives_child_before_wait(tmp_path, monkeypatch):
    module = target()
    events = []
    class Process:
        pid = 123
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): events.append('closed')
        def wait(self): events.append('wait'); return 0
    monkeypatch.setattr(module, 'WindowsJobProcess', Process)
    result = runner(module)(['fixture'], cwd=tmp_path, text=True, capture_output=True,
                            check=False, on_spawn=lambda pid: events.append(pid))
    assert result.returncode == 0
    assert events == [123, 'wait', 'closed']


def test_both_budgets_are_required():
    with pytest.raises(TypeError):
        target().BoundedSubprocessRunner()


@pytest.mark.parametrize("field,value", [
    ("text", False), ("text", 1), ("capture_output", False),
    ("capture_output", 1), ("check", True), ("check", 0),
])
def test_other_run_contracts_refuse_before_capture(tmp_path, monkeypatch, field, value):
    module = target()
    execute = runner(module)
    monkeypatch.setattr(module, "TemporaryFile", lambda: pytest.fail("capture created"))
    monkeypatch.setattr(module, "WindowsJobProcess", lambda *a, **k: pytest.fail("launched"))
    options = {"text": True, "capture_output": True, "check": False, field: value}
    with pytest.raises(ValueError, match="requires text=True, capture_output=True, check=False"):
        execute(["fixture"], cwd=tmp_path, **options)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("exit_code", [0, 7])
def test_capture_forwarding_nonzero_and_file_lifetime(tmp_path, monkeypatch, exit_code):
    module = target()
    opened = capture_files(module, monkeypatch)
    events = []
    argv = ["fixture", "unchanged arg"]

    class Process:
        def __init__(self, args, **kwargs):
            assert args is argv
            assert kwargs == {"cwd": tmp_path, "run_timeout_s": 5.0,
                              "cleanup_timeout_s": 2.0,
                              "stdout": opened[0], "stderr": opened[1]}
            self.out, self.err = kwargs["stdout"], kwargs["stderr"]
            events.append("launch")

        def __enter__(self):
            return self

        def wait(self):
            self.out.write(b"first\r\nsecond\rlast\n")
            self.err.write(b"warning\r\n")
            events.append("wait")
            return exit_code

        def __exit__(self, *exc):
            assert all(not file.closed for file in opened)
            events.append("close")

    monkeypatch.setattr(module, "WindowsJobProcess", Process)
    result = runner(module)(argv, cwd=tmp_path, text=True, capture_output=True, check=False)
    assert isinstance(result, subprocess.CompletedProcess)
    assert result.args is argv
    assert (result.returncode, result.stdout, result.stderr) == (
        exit_code, "first\nsecond\nlast\n", "warning\n",
    )
    assert events == ["launch", "wait", "close"]
    assert len(opened) == 2 and all(file.closed for file in opened)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("phase", ["wait_timeout", "wait_cleanup", "close_cleanup"])
def test_failure_identity_and_capture_cleanup(tmp_path, monkeypatch, phase):
    module = target()
    opened = capture_files(module, monkeypatch)
    events = []
    failure = (subprocess.TimeoutExpired(["fixture"], 5) if phase == "wait_timeout"
               else ProcessCleanupError("owned cleanup remains uncertain"))

    class Process:
        def __init__(self, *args, **kwargs):
            events.append("launch")

        def __enter__(self):
            return self

        def wait(self):
            events.append("wait")
            if phase.startswith("wait_"):
                raise failure
            return 0

        def __exit__(self, *exc):
            events.append("close")
            if phase == "close_cleanup":
                raise failure

    monkeypatch.setattr(module, "WindowsJobProcess", Process)
    with pytest.raises(type(failure)) as caught:
        runner(module)(["fixture"], cwd=tmp_path, text=True, capture_output=True, check=False)
    assert caught.value is failure
    assert events == ["launch", "wait", "close"]
    assert len(opened) == 2 and all(file.closed for file in opened)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows containment")
def test_real_process_capture_exceeds_pipe_buffer_and_keeps_nonzero(tmp_path):
    argv = [sys.executable, "-I", "-S", "-B", "-c",
            "import sys; sys.stdout.buffer.write(b'x'*131072+b'\\r\\n'); "
            "sys.stderr.buffer.write(b'warning\\r\\n'); sys.exit(7)"]
    result = runner(target())(argv, cwd=tmp_path, text=True, capture_output=True, check=False)
    assert result.args == argv and result.returncode == 7
    assert result.stdout == "x" * 131072 + "\n"
    assert result.stderr == "warning\n"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows containment")
def test_real_timeout_propagates_after_owned_cleanup(tmp_path, monkeypatch):
    module = target()
    opened = capture_files(module, monkeypatch)
    argv = [sys.executable, "-I", "-S", "-B", "-c", "import time; time.sleep(10)"]
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        runner(module, run_timeout_s=0.3)(
            argv, cwd=tmp_path, text=True, capture_output=True, check=False,
        )
    assert caught.value.cmd == tuple(argv)
    assert caught.value.timeout == 0.3
    assert len(opened) == 2 and all(file.closed for file in opened)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows containment")
def test_semantic_runner_uses_bounded_callback_with_synthetic_cli(tmp_path, store):
    module = target()
    from backend_nautilus.approval.semantic_reproducer import NautilusReproductionRunner
    from backend_nautilus.tests.test_semantic_reproducer import plan_for

    plan = plan_for(store)
    staged = tmp_path / "staged.yaml"
    staged.write_bytes(YAML)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "run_backtest_nautilus.py").write_text(
        "import hashlib,json,sys\nfrom pathlib import Path\n"
        "def value(flag): return sys.argv[sys.argv.index(flag)+1]\n"
        "source=Path(value('--strategies-dir'))/(value('--strategy')+'.yaml')\n"
        "output=Path(value('--output')); output.mkdir(parents=True,exist_ok=True)\n"
        "receipt={'date_from':value('--from'),'date_to':value('--to'),"
        "'entry_signal_observations':{'strategy_yaml_sha256':"
        "hashlib.sha256(source.read_bytes()).hexdigest(),'observations':[],'count':0}}\n"
        "(output/'metrics.json').write_text(json.dumps(receipt))\n",
        encoding="utf-8",
    )
    reproduce = NautilusReproductionRunner(
        project_root=tmp_path, staged_yaml=staged, strategy_name="staged",
        output_root=tmp_path / "outputs", semantic_inputs=plan,
        run_process=runner(module),
    )
    for _ in range(2):
        result = reproduce(plan.examples_file.examples[0])
        assert (result.example_id, result.actual, result.side, result.count) == (
            "authored", "no_signal", None, 0,
        )
    outputs = list((tmp_path / "outputs").iterdir())
    assert len(outputs) == 2 and outputs[0] != outputs[1]
    for output in outputs:
        receipt = json.loads((output / "metrics.json").read_text())
        assert (receipt["date_from"], receipt["date_to"]) == ("2024-02-28", "2024-03-01")
        assert receipt["entry_signal_observations"]["strategy_yaml_sha256"] == plan.examples_file.strategy_yaml_sha256
    assert staged.read_bytes() == YAML
