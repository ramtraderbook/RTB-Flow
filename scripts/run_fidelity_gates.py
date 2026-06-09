#!/usr/bin/env python3
"""Run Nautilus fidelity gates and write a machine-readable summary."""
from __future__ import annotations

import argparse
import importlib.metadata
import json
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


def _per_gate_status(output: str, gates: list[str]) -> dict[str, str]:
    """Classify each selected gate as 'passed', 'skipped', or 'failed'.

    Parses per-file test result lines from ``pytest -v`` output (lines containing
    the gate's filename pattern).  The conservative rule: if *any* test in a
    gate's file was SKIPPED, the gate is 'skipped' (untested), not 'passed'.
    This ensures a partially-run gate is never promoted to VALIDATED.
    """
    result: dict[str, str] = {}
    for pattern, gate in GATE_BY_PATTERN.items():
        if gate not in gates:
            continue
        lines = [line for line in output.splitlines() if pattern in line]
        if any(" FAILED" in line or " ERROR" in line for line in lines):
            result[gate] = "failed"
        elif any(" PASSED" in line for line in lines) and not any(
            " SKIPPED" in line for line in lines
        ):
            result[gate] = "passed"
        elif any(" SKIPPED" in line for line in lines):
            # Any skip present (even alongside passes) → gate partially untested
            result[gate] = "skipped"
        else:
            # No output lines for this gate — not collected, treat as untested
            result[gate] = "skipped"
    return result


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
    """Classify gate run as passed / skipped / failed.

    Exit-code contract:
      - 0  when all gates passed OR some gates were skipped but none failed.
           Skipped gates are NOT treated as failures — CI stays green on a
           data-free runner.
      - 1+ when any gate actually failed (pytest returned non-zero).

    Skipped-gate contract:
      - Skipped gates are listed in ``untested_gates``, NEVER in passed gates.
      - ``gate_status`` is set to ``"skipped"`` (not ``"passed"``) so that
        ``get_gate_status()`` in run_backtest_nautilus.py maps it to
        ``"untested"``, preventing a VALIDATED classification.
    """
    per_gate = _per_gate_status(output, gates)

    failed_gates = sorted(g for g in gates if per_gate.get(g) == "failed")
    untested_gates = sorted(g for g in gates if per_gate.get(g) == "skipped")

    # Honour the actual pytest exit code: non-zero means real failures.
    if returncode != 0:
        return returncode, {
            "gate_status": "failed",
            # Fallback to all gates if parsing couldn't identify which ones failed.
            "failed_gates": failed_gates or list(gates),
            "untested_gates": untested_gates,
        }
    if failed_gates:
        # Parsed failures even though returncode==0 (shouldn't happen with stock pytest).
        return 1, {
            "gate_status": "failed",
            "failed_gates": failed_gates,
            "untested_gates": untested_gates,
        }
    if untested_gates:
        # Data-absent skip: gates are untested, NOT passed — do NOT claim VALIDATED.
        return 0, {
            "gate_status": "skipped",
            "failed_gates": [],
            "untested_gates": untested_gates,
        }
    return 0, {
        "gate_status": "passed",
        "failed_gates": [],
        "untested_gates": [],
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
        if summary.get("untested_gates"):
            skipped = ",".join(summary["untested_gates"])
            print(f"GATE_SKIP: {skipped}  (data-free runner; wall_clock AST scan still ran)")
        else:
            print("GATE_PASS: all")
    else:
        failed = summary["failed_gates"] or summary["untested_gates"]
        print(f"GATE_FAIL: {','.join(failed)}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
