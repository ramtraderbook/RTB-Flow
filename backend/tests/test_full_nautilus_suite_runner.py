"""Unit tests for the local full Nautilus suite runner."""
from __future__ import annotations

from pathlib import Path
import scripts.run_full_nautilus_suite as runner


def test_classifies_only_real_cache_builder_python_processes() -> None:
    assert runner.is_cache_build_process(
        {"ProcessId": 101, "Name": "python.exe", "CommandLine": "python scripts/build_cache_nautilus.py --from 2026-01-01"},
        current_pid=999,
    )
    assert runner.is_cache_build_process(
        {"ProcessId": 102, "Name": "pythonw.exe", "CommandLine": r"C:\repo\scripts\build_cache_nautilus.py"},
        current_pid=999,
    )
    assert not runner.is_cache_build_process(
        {"ProcessId": 103, "Name": "powershell.exe", "CommandLine": "Get-CimInstance Win32_Process build_cache_nautilus.py"},
        current_pid=999,
    )
    assert not runner.is_cache_build_process(
        {"ProcessId": 104, "Name": "python.exe", "CommandLine": "python -c \"inspect build_cache_nautilus.py\""},
        current_pid=999,
    )
    assert not runner.is_cache_build_process(
        {"ProcessId": 999, "Name": "python.exe", "CommandLine": "python scripts/build_cache_nautilus.py"},
        current_pid=999,
    )


def test_parses_pass_and_mixed_failure_pytest_summaries() -> None:
    assert runner.parse_pytest_summary("================== 12 passed in 1h 2m 3.45s ==================") == {
        "passed": 12,
        "failed": 0,
        "duration_s": 3723.45,
    }
    assert runner.parse_pytest_summary("====== 2 failed, 7 passed, 1 skipped in 2m 0.50s ======") == {
        "passed": 7,
        "failed": 2,
        "duration_s": 120.5,
    }
    assert runner.parse_pytest_summary("====== 3 errors, 4 passed in 0.75s ======") == {
        "passed": 4,
        "failed": 0,
        "errors": 3,
        "duration_s": 0.75,
    }


def test_running_cache_build_skips_without_launching_pytest(tmp_path: Path) -> None:
    launched = False

    def no_launch(*args, **kwargs):
        nonlocal launched
        launched = True
        raise AssertionError("pytest must not launch while cache build runs")

    status_path = tmp_path / "full_suite_status.txt"
    result = runner.run_full_suite(
        repo_root=tmp_path,
        logs_dir=tmp_path,
        status_path=status_path,
        process_query=lambda: [{"ProcessId": 11, "Name": "python.exe", "CommandLine": "python scripts/build_cache_nautilus.py"}],
        popen_factory=no_launch,
        current_pid=999,
    )

    assert result == 0
    assert not launched
    assert "result=SKIPPED reason=cache_build_running" in status_path.read_text(encoding="utf-8")


def test_indeterminate_process_check_skips_without_launching_pytest(tmp_path: Path) -> None:
    status_path = tmp_path / "full_suite_status.txt"
    result = runner.run_full_suite(
        repo_root=tmp_path,
        logs_dir=tmp_path,
        status_path=status_path,
        process_query=lambda: (_ for _ in ()).throw(RuntimeError("query unavailable")),
        popen_factory=lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not launch")),
        current_pid=999,
    )

    assert result == 0
    assert "result=SKIPPED reason=process_check_indeterminate" in status_path.read_text(encoding="utf-8")


def test_status_and_rotation_after_successful_run(tmp_path: Path) -> None:
    for index in range(8):
        (tmp_path / f"full_suite_20260101_00000{index}.log").write_text("old", encoding="utf-8")

    class SuccessfulProcess:
        def wait(self) -> int:
            return 0

    calls = []

    def launch(*args, **kwargs):
        kwargs["stdout"].write("================ 3 passed in 1.25s ================\n")
        kwargs["stdout"].flush()
        calls.append((args, kwargs))
        return SuccessfulProcess()

    status_path = tmp_path / "full_suite_status.txt"
    result = runner.run_full_suite(
        repo_root=tmp_path,
        logs_dir=tmp_path,
        status_path=status_path,
        process_query=lambda: [],
        popen_factory=launch,
        current_pid=999,
        utc_now=lambda: runner.datetime(2026, 1, 2, 3, 4, 5, tzinfo=runner.timezone.utc),
    )

    assert result == 0
    assert "result=PASS passed=3 failed=0 duration_s=1.25" in status_path.read_text(encoding="utf-8")
    # Pins the exact command, including the `-m "not slow"` deselect. The 39
    # @slow cells each replay a full day of aggTrades and sort early in
    # collection, so including them starves the run into a guaranteed nightly
    # TIMEOUT (measured: ~2% reached under 50m/90m/6h budgets). They belong to
    # the nightly gate scope, not to this broad-coverage lane.
    assert calls[0][0][0] == [
        str(tmp_path / ".venv-nautilus" / "Scripts" / "python.exe"),
        "-u",
        "-m",
        "pytest",
        "backend_nautilus/tests",
        "-m",
        "not slow",
    ]
    assert len(list(tmp_path.glob("full_suite_*.log"))) == 7
