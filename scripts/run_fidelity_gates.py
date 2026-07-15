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
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SUMMARY_PATH = PROJECT_ROOT / "fidelity_gates_summary.json"
CHARACTERIZATION_GATE = "nightly_characterization"
BASE_GATE_ARGS = [
    "backend_nautilus/tests/test_no_wall_clock_backtest_paths.py",
    "backend_nautilus/tests/test_actor_planner_parity.py",
    "backend_nautilus/tests/test_determinism_nautilus_fill.py",
    "backend_nautilus/tests/test_parity_ci_gate.py",
    "backend_nautilus/tests/test_native_bracket_exits.py",
    "backend_nautilus/tests/test_native_bracket_production_path.py",
    "backend_nautilus/tests/test_native_parity.py",
    "backend_nautilus/tests/test_exit_lifecycle.py",
    "backend_nautilus/tests/test_native_exit_rejection.py",
    "backend_nautilus/tests/test_execution_quality_metrics.py",
    "backend_nautilus/tests/test_latency_model.py",
    "backend_nautilus/tests/test_ohlcv_calculator_edge_cases.py",
    "backend_nautilus/tests/test_level_rejection_parity.py",
    # Cribado batch-parallel bit-exactness (Capa 3 / B3 PR4): nautilus_batch_worker.py
    # defaults to batch_evaluate_parallel (no opt-in) for any batch >= ~16 strategies,
    # so the parallel lane is production-default and needs an EXECUTED gate, not just
    # a test file that only runs if invoked by hand. ~11s wall — cheap enough for the
    # fast PR gate, no nightly-only deferral needed.
    "backend_nautilus/tests/test_cribado_batch_parallel_equivalence.py",
    # Fail-loud sim-time guard: pure unit tests (no data/replay), ~1.2s wall. Was a
    # DEAD GATE — the file existed and passed locally forever but was never in this
    # list, so it never ran in CI.
    "backend_nautilus/tests/test_missing_sim_time_fail_loud.py",
    # G2 signal-parity cache regression guard (compare_entry_times / cache_verify.py
    # "THE REAL GUARD for evaluator-lane/parity bugs (like G1)"). The module's primary
    # test (test_g1_stale_none_would_diverge_cache_signal_from_fresh_replay) is fully
    # data-free — it drives _build_strategy_context/_feed_snapshot with two synthetic
    # in-memory snapshots, no aggTrades/fixture data required, ~1.6s wall. Was a DEAD
    # GATE for the same reason as above. The file's second test class
    # (TestRealDataSignalParity) is a best-effort REAL-data companion check that skips
    # when the (currently machine-local, non-portable) canary strategy path is absent
    # — deselected from PR scope below via PR_EXTRA_DESELECT so it cannot skip-poison
    # this gate (same failure class documented for the depth-activation cell). It still
    # runs in nightly scope (no deselect applied there) wherever real/fixture data is
    # available.
    "backend_nautilus/tests/test_cache_signal_parity.py",
    # Meta-guard against this exact "dead gate" regression class recurring: asserts
    # every fidelity-critical test file is wired into BASE_GATE_ARGS/NIGHTLY_EXTRA_ARGS.
    "backend_nautilus/tests/test_fidelity_gate_wiring.py",
]
# Task 2.1 slice: nightly widens only to the existing import-safe characterization skeleton.
NIGHTLY_EXTRA_ARGS = [
    "backend_nautilus/tests/test_native_parity_multiday.py",
]
# Parity/replay gate files whose @slow tests are nightly-only: each does full-day
# replay(s) and/or depends on local-only data (no committed fixtures), so on CI they
# @pytest.mark.skipif-skip. A skip in a gate's file poisons that whole gate (the
# conservative "any skip => untested => fail" rule in _per_gate_status), reddening
# the fast PR gate for a test that was never meant to run there — that is exactly how
# signal_parity went red when a new depth-activation @slow test landed here without a
# matching deselect. Rather than hand-maintain a node-id deselect list (which drifts
# every time a @slow test is added), the PR scope DISCOVERS these tests dynamically and
# deselects them. @slow tests in OTHER gate files (e.g. the wall-clock gate) are
# intentionally left running in PR scope — this is why we scope by file, not `-m "not
# slow"`.
NIGHTLY_ONLY_REPLAY_FILES = (
    "backend_nautilus/tests/test_actor_planner_parity.py",
    "backend_nautilus/tests/test_native_parity.py",
)
# Heavy PR-time tests that are NOT @slow (so dynamic @slow discovery won't catch them)
# but still run a full-day replay we don't want in the fast PR gate. These pass on CI
# (their data is a committed fixture) — deselecting them is a PR-time optimization, not
# a correctness fix. Kept explicit because they can't be discovered by marker.
PR_EXTRA_DESELECT = [
    "--deselect",
    "backend_nautilus/tests/test_native_parity.py::test_compat_vs_native_parity_full_day",
    # test_cache_signal_parity.py's TestRealDataSignalParity companion depends on a
    # hardcoded, machine-local strategies_dir (not portable across checkouts) and
    # falls back to pytest.skip when it's absent — a skip here would poison the
    # data-free signal_parity_cache gate under the conservative "any skip => untested"
    # rule in _per_gate_status. The module's primary (non-vacuous) G2 guard test is
    # unaffected by this deselect and always runs in PR scope.
    "--deselect",
    "backend_nautilus/tests/test_cache_signal_parity.py::TestRealDataSignalParity::"
    "test_cache_vs_fresh_replay_entry_times_match_for_a_real_canary_strategy",
]
# Static safety net: used only if dynamic collection fails (e.g. a collect-only import
# error). Dynamic discovery below is the source of truth on the happy path, so a newly
# added @slow test in the replay files is auto-deselected without editing this list.
PR_DESELECT_FALLBACK = [
    "--deselect",
    "backend_nautilus/tests/test_actor_planner_parity.py::test_planner_parity_matrix",
    "--deselect",
    "backend_nautilus/tests/test_actor_planner_parity.py::test_engine_path_dependency_vs_full_parity",
    "--deselect",
    "backend_nautilus/tests/test_actor_planner_parity.py::test_momentum_long_depth_activation_runs_deterministically",
    *PR_EXTRA_DESELECT,
]
PYTEST_OUTPUT_ARGS = ["-v", "--tb=short"]
GATE_BY_PATTERN = {
    "test_no_wall_clock_backtest_paths.py": "wall_clock",
    "test_actor_planner_parity.py": "signal_parity",
    "test_determinism_nautilus_fill.py": "determinism",
    "test_parity_ci_gate.py": "trade_parity",
    "test_testnet_smoke.py": "testnet_smoke",
    "test_native_bracket_exits.py": "bracket_regression",
    "test_native_bracket_production_path.py": "bracket_regression",
    "test_native_parity.py": "bracket_regression",
    "test_exit_lifecycle.py": "bracket_regression",
    "test_native_exit_rejection.py": "bracket_regression",
    "test_execution_quality_metrics.py": "bracket_regression",
    "test_latency_model.py": "bracket_regression",
    "test_cribado_batch_parallel_equivalence.py": "cribado_parallel_fidelity",
    "test_missing_sim_time_fail_loud.py": "sim_time_fail_loud",
    "test_cache_signal_parity.py": "signal_parity_cache",
    "test_fidelity_gate_wiring.py": "gate_wiring_meta",
}


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run RTB-Flow Nautilus fidelity gates")
    parser.add_argument(
        "--gate-scope",
        choices=("pr", "nightly"),
        default="pr",
        help="Run the fast PR gate suite or the nightly characterization suite.",
    )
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
    parser.add_argument(
        "--include-testnet-smoke",
        action="store_true",
        help="Include nautilus-testnet-smoke-gate (test_testnet_smoke.py). Per R03: skipped (no keys) counts as green/passed for this gate only.",
    )
    return parser.parse_args()


def _discover_pr_deselect_args() -> list[str]:
    """Return ``--deselect`` args for every @slow test in the nightly-only replay
    files, discovered dynamically so the PR gate self-maintains.

    Uses ``pytest --collect-only -m slow`` so the tests are listed regardless of
    whether their (often local-only) data is present — collection ignores skipif,
    which means the deselect fires on CI too, where the data is absent and the test
    would otherwise skip-and-poison its gate. Falls back to the static list if
    collection fails for any reason, so the gate never silently regresses to running
    a heavy nightly test in PR scope.
    """
    files = [f for f in NIGHTLY_ONLY_REPLAY_FILES if (PROJECT_ROOT / f).exists()]
    if not files:
        return list(PR_DESELECT_FALLBACK)
    collect = subprocess.run(
        [
            sys.executable, "-m", "pytest", *files,
            "-m", "slow", "--collect-only", "-q", "-p", "no:cacheprovider",
        ],
        cwd=str(PROJECT_ROOT),
        text=True,
        capture_output=True,
    )
    if collect.returncode != 0:
        return list(PR_DESELECT_FALLBACK)
    deselect: list[str] = []
    for raw in collect.stdout.splitlines():
        node = raw.strip()
        if "::" in node and node.split("::", 1)[0] in NIGHTLY_ONLY_REPLAY_FILES:
            deselect.extend(["--deselect", node])
    # If collection produced no node ids (parsing drift), prefer the safety net over
    # silently running everything.
    if not deselect:
        return list(PR_DESELECT_FALLBACK)
    return deselect + PR_EXTRA_DESELECT


def _pytest_args_for_scope(gate_scope: str) -> list[str]:
    pytest_args = list(BASE_GATE_ARGS)
    if gate_scope == "nightly":
        pytest_args.extend(NIGHTLY_EXTRA_ARGS)
    else:
        pytest_args.extend(_discover_pr_deselect_args())
    pytest_args.extend(PYTEST_OUTPUT_ARGS)
    return pytest_args


def _summarize_characterization(report: dict[str, Any] | None) -> dict[str, object]:
    cells = list((report or {}).get("cells") or [])
    untested_reasons: dict[str, int] = {}
    for cell in cells:
        if cell.get("status") == "untested":
            reason = str(cell.get("reason") or "unknown")
            untested_reasons[reason] = untested_reasons.get(reason, 0) + 1
    return {
        "passed_cells": sum(1 for cell in cells if cell.get("status") == "passed"),
        "failed_cells": sum(1 for cell in cells if cell.get("status") == "failed"),
        "untested_cells": sum(1 for cell in cells if cell.get("status") == "untested"),
        "untested_reasons": untested_reasons,
    }


def _apply_characterization_gate(
    exit_code: int,
    summary: dict[str, Any],
    report: dict[str, Any] | None,
) -> tuple[int, dict[str, Any]]:
    characterization = _summarize_characterization(report)
    next_summary = {**summary, "characterization": characterization}
    if exit_code != 0:
        return exit_code, next_summary
    if characterization["failed_cells"]:
        return 1, {
            **next_summary,
            "gate_status": "failed",
            "failed_gates": sorted(
                {*next_summary.get("failed_gates", []), CHARACTERIZATION_GATE}
            ),
        }
    return exit_code, next_summary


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

    xfail-blindness fix: XPASS (an ``@xfail`` test that unexpectedly passed) and
    XFAIL lines are treated the SAME as SKIPPED — never as a clean PASSED. An
    XPASS can mask a regression that silently made a "known-broken" assertion
    start passing for the wrong reason, and neither XFAIL nor XPASS should be
    able to promote a gate to VALIDATED on their own. Checked BEFORE the PASSED
    branch so a gate with genuine passes alongside an XFAIL/XPASS line still
    gets flagged, matching how SKIPPED is already handled.
    """
    result: dict[str, str] = {}
    for pattern, gate in GATE_BY_PATTERN.items():
        if gate not in gates:
            continue
        lines = [line for line in output.splitlines() if pattern in line]
        if any(" FAILED" in line or " ERROR" in line for line in lines):
            result[gate] = "failed"
        elif any(
            " SKIPPED" in line or " XFAIL" in line or " XPASS" in line
            for line in lines
        ):
            # Any skip/xfail/xpass present (even alongside passes) → gate
            # partially untested/flagged, never silently promoted to passed.
            result[gate] = "skipped"
        elif any(" PASSED" in line for line in lines):
            result[gate] = "passed"
        else:
            # No output lines for this gate — not collected, treat as untested
            result[gate] = "skipped"
    return result


def _ensure_project_root_on_sys_path() -> None:
    project_root = str(PROJECT_ROOT)
    sys.path[:] = [entry for entry in sys.path if entry != project_root]
    sys.path.insert(0, project_root)


def _environment_metadata() -> dict:
    """Return reporting metadata for the Python environment running gates."""
    metadata = {
        "python_executable": sys.executable,
        "python_version": sys.version,
        "nautilus_trader_available": False,
        "generated_at_utc": datetime.now(timezone.utc)
        .isoformat()
        .replace("+00:00", "Z"),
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


def _has_pytest_skips(output: str) -> bool:
    """Return True if pytest output summary indicates any tests were skipped.

    Coarse, whole-output complement to the per-line detection in
    ``_per_gate_status``. Used as a safety net in ``_gate_result`` for skips
    that per-line parsing can't attribute to a mapped gate (e.g. a file that
    landed in ``pytest_args`` without a matching ``GATE_BY_PATTERN`` entry, or
    output emitted outside a per-test result line). It intentionally does NOT
    distinguish which gate produced the skip, so callers must only use it once
    every mapped-gate skip has already been explained by ``_per_gate_status``
    (see ``_gate_result``'s ``explained_skip`` guard) — otherwise it would
    double-report already-handled cases like the testnet_smoke R03 override.
    """
    return "skipped" in output.lower()


def _gate_result(returncode: int, output: str, gates: list[str]) -> tuple[int, dict]:
    """Classify gate run as passed / failed.

    Exit-code contract:
      - 0  when all gates passed (no failures, no skips).
      - 1+ when any gate failed OR any mandatory gate was skipped.
           Skipped mandatory gates are blocking — they prevent a green run.

    Skipped-gate contract:
      - Skipped gates are listed in ``untested_gates``, NEVER in passed gates.
      - ``gate_status`` is set to ``"failed"`` when gates are skipped, so that
        ``get_gate_status()`` in run_backtest_nautilus.py blocks VALIDATED
        classification.
    """
    per_gate = _per_gate_status(output, gates)
    # Whether any MAPPED gate already surfaced a skip (SKIPPED/XFAIL/XPASS) via
    # per-line detection, before the testnet_smoke R03 override below rewrites
    # it to "passed". Used to gate the coarse _has_pytest_skips fallback so it
    # only fires for skips that per-line detection could NOT attribute to a
    # mapped gate — it must never re-flag a case _per_gate_status already
    # explained (e.g. testnet_smoke's accepted skip-is-green contract).
    explained_skip = any(status == "skipped" for status in per_gate.values())

    # R03 + spec: for the testnet_smoke gate, "skipped" (keys absent in this CI run) is
    # explicitly green/passed per contract ("green means either skipped or passed").
    # Real failure (bad observables) will have set "failed" in _per_gate_status and is blocking.
    if per_gate.get("testnet_smoke") == "skipped":
        per_gate["testnet_smoke"] = "passed"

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
        # Skipped mandatory gates are blocking — exit non-zero, status failed.
        return 1, {
            "gate_status": "failed",
            "failed_gates": [],
            "untested_gates": untested_gates,
        }
    if not explained_skip and _has_pytest_skips(output):
        # Coarse whole-output safety net: the pytest run reported a skip
        # somewhere but no mapped gate's per-line output attributed it (e.g. a
        # file included in pytest_args without a GATE_BY_PATTERN entry).
        # Conservative: never silently promote to passed when a skip occurred
        # anywhere in the run and per-line detection couldn't explain it.
        return 1, {
            "gate_status": "failed",
            "failed_gates": [],
            "untested_gates": list(gates) or ["unmapped_skip"],
        }
    return 0, {
        "gate_status": "passed",
        "failed_gates": [],
        "untested_gates": [],
    }


def _run_nightly_characterization(
    *,
    run_date: str,
) -> tuple[Path, dict[str, Any]]:
    _ensure_project_root_on_sys_path()
    from backend_nautilus.tests.test_native_parity_multiday import (
        run_nightly_characterization_report,
    )

    return run_nightly_characterization_report(run_date=run_date)


def main() -> int:
    args = _parse_args()
    pytest_args = (
        shlex.split(args.pytest_args)
        if args.pytest_args
        else _pytest_args_for_scope(args.gate_scope)
    )
    if getattr(args, "include_testnet_smoke", False):
        smoke = "backend_nautilus/tests/test_testnet_smoke.py"
        if not any(smoke in a for a in pytest_args):
            # Pass -m explicitly so the command matches the documented contract in
            # .github/workflows/fidelity-gates.yml and tasks ("-m nautilus_testnet_smoke").
            # The runner still adds the filename for direct collection; -m ensures marker filtering.
            pytest_args = ["-m", "nautilus_testnet_smoke", smoke] + list(pytest_args)
    gates = _selected_gates(pytest_args)
    if getattr(args, "include_testnet_smoke", False):
        # The injected `-m nautilus_testnet_smoke` marker restricts execution to the
        # testnet smoke gate alone — all other gate files are collected but fully
        # deselected by the marker. Evaluate ONLY that gate so the deselected base
        # gates are not falsely reported as untested → GATE_FAIL. The base gates run
        # in the separate "Run fidelity gates" step (without this flag).
        gates = ["testnet_smoke"]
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
        "gate_scope": args.gate_scope,
    }

    if args.gate_scope == "nightly" and exit_code == 0:
        run_date = datetime.now(timezone.utc).date().isoformat()
        report_path, report = _run_nightly_characterization(run_date=run_date)
        exit_code, summary = _apply_characterization_gate(exit_code, summary, report)
        summary["characterization_report"] = str(report_path)

    Path(args.summary).write_text(json.dumps(summary, indent=2), encoding="utf-8")

    if exit_code == 0:
        print("GATE_PASS: all")
    else:
        failed = summary["failed_gates"] or summary["untested_gates"]
        print(f"GATE_FAIL: {','.join(failed)}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
