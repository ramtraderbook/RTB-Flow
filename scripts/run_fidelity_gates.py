#!/usr/bin/env python3
"""Run Nautilus fidelity gates and write a machine-readable summary."""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SUMMARY_PATH = PROJECT_ROOT / "fidelity_gates_summary.json"
DEFAULT_ARGS = [
    "backend_nautilus/tests/test_no_wall_clock_backtest_paths.py",
    "backend_nautilus/tests/test_actor_planner_parity.py",
    "backend_nautilus/tests/test_determinism_nautilus_fill.py",
    "backend_nautilus/tests/test_native_parity.py",
    "-v",
    "--tb=short",
]
GATE_BY_PATTERN = {
    "test_no_wall_clock_backtest_paths.py": "wall_clock",
    "test_actor_planner_parity.py": "signal_parity",
    "test_determinism_nautilus_fill.py": "determinism",
    "test_native_parity.py": "trade_parity",
}


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run RTB-Flow Nautilus fidelity gates")
    parser.add_argument(
        "--pytest-args",
        default="",
        help="Override pytest args, e.g. 'backend_nautilus/tests/test_actor_planner_parity.py -v'",
    )
    parser.add_argument(
        "--summary",
        default=str(SUMMARY_PATH),
        help="Path for fidelity_gates_summary.json output.",
    )
    return parser.parse_args()


def _selected_gates(pytest_args: list[str]) -> list[str]:
    gates = {
        gate
        for arg in pytest_args
        for pattern, gate in GATE_BY_PATTERN.items()
        if pattern in arg
    }
    return sorted(gates or set(GATE_BY_PATTERN.values()))


def _has_pytest_skips(output: str) -> bool:
    """Return True when pytest reports skipped tests in its terminal summary."""
    return bool(re.search(r"\b\d+\s+skipped\b", output, flags=re.IGNORECASE))


def _environment_metadata() -> dict:
    """Return reporting metadata for the Python environment running gates."""
    metadata = {
        "python_executable": sys.executable,
        "python_version": sys.version,
        "nautilus_trader_available": False,
        "generated_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "cwd": str(PROJECT_ROOT),
    }
    try:
        import nautilus_trader  # type: ignore
    except Exception:
        return metadata

    metadata["nautilus_trader_available"] = True
    version = getattr(nautilus_trader, "__version__", None)
    if not version:
        try:
            version = importlib.metadata.version("nautilus_trader")
        except importlib.metadata.PackageNotFoundError:
            version = None
    if version:
        metadata["nautilus_trader_version"] = str(version)
    return metadata


def _gate_result(returncode: int, output: str, gates: list[str]) -> tuple[int, dict]:
    skipped = _has_pytest_skips(output)
    if returncode == 0 and not skipped:
        exit_code = 0
        status = "passed"
        failed_gates: list[str] = []
        untested_gates: list[str] = []
    else:
        exit_code = returncode or 1
        status = "failed"
        failed_gates = [] if skipped and returncode == 0 else gates
        untested_gates = gates if skipped else []
    return exit_code, {
        "gate_status": status,
        "failed_gates": failed_gates,
        "untested_gates": untested_gates,
    }


def main() -> int:
    args = _parse_args()
    pytest_args = shlex.split(args.pytest_args) if args.pytest_args else DEFAULT_ARGS
    gates = _selected_gates(pytest_args)
    cmd = [sys.executable, "-m", "pytest", *pytest_args]
    result = subprocess.run(
        cmd,
        cwd=str(PROJECT_ROOT),
        text=True,
        capture_output=True,
    )
    if result.stdout:
        print(result.stdout, end="")
    if result.stderr:
        print(result.stderr, end="", file=sys.stderr)

    exit_code, gate_result = _gate_result(
        result.returncode,
        result.stdout + result.stderr,
        gates,
    )
    summary = {
        **gate_result,
        **_environment_metadata(),
        "command": cmd,
        "returncode": result.returncode,
    }
    Path(args.summary).write_text(json.dumps(summary, indent=2), encoding="utf-8")

    if exit_code == 0:
        print("GATE_PASS: all")
    else:
        failed = summary["failed_gates"] or summary["untested_gates"]
        print(f"GATE_FAIL: {','.join(failed)}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
