#!/usr/bin/env python3
"""Run the full local Nautilus suite without competing with a cache build."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence

CACHE_BUILD_TOKEN = "build_cache_nautilus.py"
# A previous run of THIS lane. The suite can outlast its 24h scheduling
# interval (measured: 12% after 6.2h => ~52h projected), so without this
# token every 03:00 firing would stack another full suite on top of the
# one still running, compounding daily until the box is saturated.
SELF_SUITE_TOKEN = "run_full_nautilus_suite.py"
LOG_RETENTION_COUNT = 7


class ProcessCheckIndeterminate(RuntimeError):
    """The Windows process query did not produce trustworthy process data."""


def is_self_suite_process(process: Mapping[str, object], *, current_pid: int) -> bool:
    """Return whether a WMI record is ANOTHER run of this same lane."""
    if process.get("ProcessId") == current_pid:
        return False
    command_line = str(process.get("CommandLine") or "")
    return SELF_SUITE_TOKEN.casefold() in command_line.casefold()


def is_cache_build_process(process: Mapping[str, object], *, current_pid: int) -> bool:
    """Return whether a WMI process record is a real cache-builder Python process."""
    if process.get("ProcessId") == current_pid:
        return False
    name = str(process.get("Name") or "").casefold()
    command_line = str(process.get("CommandLine") or "")
    normalized = command_line.casefold()
    if name not in {"python.exe", "pythonw.exe"}:
        return False
    if not any(token in normalized for token in (CACHE_BUILD_TOKEN, "profile_cache_build.py")):
        return False
    # Exclude Python snippets used to inspect process command lines rather than run it.
    if re.search(r"(?:^|\s)-c(?:\s|$)", normalized):
        return False
    return "get-ciminstance" not in normalized and "win32_process" not in normalized


def query_python_processes() -> list[dict[str, object]]:
    """Read Python process records through PowerShell/WMI or fail closed."""
    command = (
        "$ErrorActionPreference = 'Stop'; "
        "Get-CimInstance Win32_Process -Filter \"Name = 'python.exe' OR Name = 'pythonw.exe'\" | "
        "Select-Object ProcessId,Name,CommandLine | ConvertTo-Json -Compress"
    )
    try:
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProcessCheckIndeterminate(str(exc)) from exc
    if completed.returncode != 0:
        raise ProcessCheckIndeterminate(f"PowerShell exited {completed.returncode}")
    if not completed.stdout.strip():
        return []
    try:
        decoded = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise ProcessCheckIndeterminate("PowerShell returned invalid JSON") from exc
    records = decoded if isinstance(decoded, list) else [decoded]
    if not all(isinstance(record, dict) for record in records):
        raise ProcessCheckIndeterminate("PowerShell returned malformed process records")
    return records


def parse_pytest_summary(output: str) -> dict[str, int | float]:
    """Extract counts from the last pytest summary line, not surrounding diagnostics."""
    result: dict[str, int | float] = {"passed": 0, "failed": 0}
    count = r"\d+\s+(?:passed|failed|errors?|skipped|deselected|warnings?|xfailed|xpassed)"
    summary_line = re.compile(
        rf"(?:{count}(?:,\s*{count})*|no tests ran)"
        r"(?:\s+in\s+(?P<duration>(?:\d+h\s*)?(?:\d+m\s*)?\d+(?:\.\d+)?s)"
        r"(?:\s+\([^()]*\))?)?"
    )
    for line in reversed(output.splitlines()):
        summary = line.strip("= \t")
        parsed = summary_line.fullmatch(summary)
        if parsed is not None:
            break
    else:
        return result

    for key in ("passed", "failed", "errors?"):
        match = re.search(rf"\b(\d+)\s+{key}\b", summary)
        if match:
            result["errors" if key == "errors?" else key] = int(match.group(1))
    duration = parsed.group("duration")
    if duration is not None:
        result["duration_s"] = sum(
            float(value) * {"h": 3600, "m": 60, "s": 1}[unit]
            for value, unit in re.findall(r"(\d+(?:\.\d+)?)([hms])", duration)
        )
    return result


def _write_status(status_path: Path, result: str, **fields: object) -> None:
    status_path.parent.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    details = " ".join(f"{key}={value}" for key, value in fields.items())
    status_path.write_text(f"utc={timestamp} result={result}" + (f" {details}" if details else "") + "\n", encoding="utf-8")


def rotate_logs(logs_dir: Path) -> None:
    """Keep the newest full-suite logs, including the just-created current log."""
    logs = sorted(
        logs_dir.glob("full_suite_*.log"),
        key=lambda path: (path.stat().st_mtime, path.name),
        reverse=True,
    )
    for stale_log in logs[LOG_RETENTION_COUNT:]:
        stale_log.unlink()


def run_full_suite(
    *,
    repo_root: Path,
    logs_dir: Path,
    status_path: Path,
    process_query: Callable[[], Sequence[Mapping[str, object]]] = query_python_processes,
    popen_factory: Callable[..., subprocess.Popen] = subprocess.Popen,
    current_pid: int | None = None,
    utc_now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> int:
    """Guard, run pytest, and leave an operator-readable one-line status."""
    current_pid = os.getpid() if current_pid is None else current_pid
    try:
        processes = process_query()
        cache_build_running = any(
            is_cache_build_process(process, current_pid=current_pid) for process in processes
        )
        self_suite_running = any(
            is_self_suite_process(process, current_pid=current_pid) for process in processes
        )
    except Exception:
        _write_status(status_path, "SKIPPED", reason="process_check_indeterminate")
        return 0
    if cache_build_running:
        _write_status(status_path, "SKIPPED", reason="cache_build_running")
        return 0
    if self_suite_running:
        _write_status(status_path, "SKIPPED", reason="previous_run_still_active")
        return 0

    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / f"full_suite_{utc_now().astimezone(timezone.utc):%Y%m%d_%H%M%S}.log"
    command = [
        str(repo_root / ".venv-nautilus" / "Scripts" / "python.exe"),
        "-u",
        "-m",
        "pytest",
        "backend_nautilus/tests",
        # Exclude the 39 @slow cells (test_actor_planner_parity /
        # test_native_parity). Each replays a FULL day of aggTrades, and
        # because they sort early in collection they starve the run: three
        # separate attempts reached only ~2% (210 of 5991) before hitting 50m,
        # 90m and 6h budgets respectively. They are also the exact cells the
        # PR gate deselects and the nightly gate scope owns, so running them
        # here would duplicate that lane while guaranteeing a nightly TIMEOUT.
        # This lane exists for the ~465 test files NO gate scope covers; the
        # 5952 non-slow tests are that coverage.
        "-m",
        "not slow",
    ]
    _write_status(status_path, "RUNNING")
    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
    try:
        with log_path.open("w", encoding="utf-8") as log_file:
            process = popen_factory(
                command,
                cwd=repo_root,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
            )
            returncode = process.wait()
    except Exception as exc:
        _write_status(status_path, "FAIL", reason="launch_or_internal_error", error=type(exc).__name__)
        try:
            rotate_logs(logs_dir)
        except OSError:
            pass
        return 1

    try:
        summary = parse_pytest_summary(log_path.read_text(encoding="utf-8", errors="replace"))
        rotate_logs(logs_dir)
    except Exception as exc:
        _write_status(status_path, "FAIL", reason="launch_or_internal_error", error=type(exc).__name__)
        return 1
    result = "PASS" if returncode == 0 else "FAIL"
    _write_status(status_path, result, **summary)
    return returncode


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    return run_full_suite(
        repo_root=repo_root,
        logs_dir=repo_root / "logs",
        status_path=repo_root / "logs" / "full_suite_status.txt",
    )


if __name__ == "__main__":
    sys.exit(main())
