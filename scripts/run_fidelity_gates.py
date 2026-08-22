#!/usr/bin/env python3
"""Run Nautilus fidelity gates and write a machine-readable summary.

RECOVERY PROCEDURE (self-perpetuating stale-verdict trap, discovered
2026-08-06): `fidelity_gates_summary.json` is written ONLY at the very end
of a run (`main()`, `Path(args.summary).write_text(...)`) -- never reset at
the START. `get_gate_status()` (`scripts/run_backtest_nautilus.py`) reads
that SAME file and BLOCKS `nautilus_trade_fill` (native execution) when it
reads `gate_status == "failed"`. Several of THIS script's own gate tests
(the determinism/parity gates in `BASE_GATE_ARGS`) spawn native backtests
mid-test -- so a stale `"failed"` verdict from a PRIOR run (transient
contention, a Ctrl-C, a disk-full write, or any other one-off crash) used
to LATCH the repo: the blocked native backtests fail THIS run's gates too,
which then re-writes `"failed"` at the end -- often with MORE failed gates
than before (observed: 1 became 3), because every gate whose test happens
to spawn a native backtest gets dragged down by the block, not just the
one that failed originally. Re-running the gates could not self-heal; it
made the summary worse. The only known escape used to be knowing this file
existed and manually deleting it.

THE FIX: `main()` now calls `_reset_stale_summary(args.summary)` BEFORE
invoking pytest -- it removes the summary file (if present) so THIS run's
own gate tests are never blocked by a verdict this SAME run is about to
overwrite anyway. This is the sanctioned in-design recovery, not a hack:
`get_gate_status()` already treats a MISSING summary as `"untested"`
(permissive -- native runs may proceed, they simply cannot claim
promotion), so removing the stale file before the run produces exactly
that state. If this script is interrupted or crashes ANYWHERE between the
reset and the final `write_text(...)` at the end, the summary file simply
stays ABSENT -- `get_gate_status()` reads that as `"untested"`, NEVER as a
stale `"passed"` that would falsely authorise promotion. The reset and the
single end-of-run write are the ONLY two places this file is ever touched.

MANUAL RECOVERY (if you ever need to unblock native runs WITHOUT paying
the ~14 minute full gate suite): delete `fidelity_gates_summary.json` (or
pass `--summary <path>` to point elsewhere and delete that path) yourself
-- a missing file is read as `"untested"` by `get_gate_status()`, which is
permissive for native execution (it just cannot claim VALIDATED). This is
now also what `main()` does automatically at the start of every run, so a
manual delete should rarely be necessary going forward.
"""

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
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SUMMARY_PATH = PROJECT_ROOT / "fidelity_gates_summary.json"
CHARACTERIZATION_GATE = "nightly_characterization"
_DIAGNOSTIC_TAIL_CHARS = 12_000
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
    # Fail-loud sim-time guard: unit tests (raise-when-absent) PLUS a fixture-backed
    # E2E seam test (real replay proving sim-time IS injected on the production path,
    # ~30s, skipif-guarded on the committed fixture). Was a DEAD GATE — the file
    # existed and passed locally forever but was never in this list, so it never ran
    # in CI.
    "backend_nautilus/tests/test_missing_sim_time_fail_loud.py",
    # G2 signal-parity cache regression guard (compare_entry_times / cache_verify.py
    # "THE REAL GUARD for evaluator-lane/parity bugs (like G1)"). Wired as the
    # SPECIFIC node id (not the whole file) — this test is fully data-free — it
    # drives _build_strategy_context/_feed_snapshot with two synthetic in-memory
    # snapshots, no aggTrades/fixture data required, ~1.6s wall. Was a DEAD GATE
    # for the same reason as above. The file's second test class
    # (TestRealDataSignalParity) hardcodes a machine-local, non-portable
    # strategies_dir path and pytest.skips everywhere else — wiring the whole
    # file (rather than this node id) would skip-poison the gate in NIGHTLY
    # scope too (that class was only deselected in PR scope, not nightly), so
    # it is intentionally NOT collected from this list in any scope.
    "backend_nautilus/tests/test_cache_signal_parity.py::"
    "test_g1_stale_none_would_diverge_cache_signal_from_fresh_replay",
    # Meta-guard against this exact "dead gate" regression class recurring: asserts
    # every fidelity-critical test file is wired into BASE_GATE_ARGS/NIGHTLY_EXTRA_ARGS.
    "backend_nautilus/tests/test_fidelity_gate_wiring.py",
    # Bit-exact determinism smoke gate (FIX-6, JD Ronda 2): same config + same
    # data must produce bit-exact same trades/metrics on EVERY PR, not just
    # nightly. This bounded node id (single day, max_ticks=50000, fixture
    # 2026-03-10) runs 3 real backtests in ~44s wall, fully fixture-backed —
    # verified locally with 0 skipped before wiring (class-level skipif in
    # test_backtest_determinism.py only fires when NEITHER local data/ NOR
    # the committed fixture is present; the fixture ships in the repo). The
    # bit-exact determinism gate was previously nightly-ONLY, and nothing
    # triggered nightly (no schedule anywhere) — it never ran in CI. Wired as
    # the SPECIFIC node id, not the whole file: the file's other tests
    # (test_full_day_determinism_x3, test_native_smoke_determinism_x3, etc.)
    # are @slow and either too slow for PR (~30min full-day x3) or exercise
    # native-fill paths already covered by other gates — wiring the whole
    # file would drag those into the fast PR gate. Distinct gate name
    # "determinism_bitexact" (see GATE_BY_PATTERN) avoids a dict-key
    # collision with "determinism" (owned by test_determinism_nautilus_fill.py).
    "backend_nautilus/tests/test_backtest_determinism.py::"
    "TestBacktestDeterminism::test_smoke_determinism_x3",
    # Coverage-honesty gate (FIX-7, JD Ronda 2): pure unit tests (no data/
    # replay dependency), 18 tests in ~1s wall — locks in that funding_*/
    # oi_*/liq_* stay 'partial' (never silently promoted to 'ready') and that
    # actor_planner.py routing stays consistent with coverage_matrix.py. Was
    # a DEAD GATE for the same reason as the others above: it existed,
    # passed locally, but was never wired into BASE_GATE_ARGS/
    # NIGHTLY_EXTRA_ARGS, so it never ran in CI. Verified locally: 18
    # passed, 0 skipped, 1.08s before wiring.
    "backend_nautilus/tests/test_coverage_matrix.py",
    # SILENT-DEAD-KEY liveness gate (Phase 3b, direct-apply fix, 2026-07-14):
    # closes the structural blind spot confirmed by 4 independent audits + an
    # empirical mutation — no existing gate (validation_status/coverage_pct,
    # the determinism gates, or spot_check_day_against_fresh) catches an
    # indicator actor that regresses to publishing None deterministically for
    # a key a strategy uses. Fixture-backed (committed 2026-03-10 aggTrades,
    # same fixture as the determinism smoke gate), ~29s wall, 5 tests (1 real
    # fixture replay + 4 fast data-free mutation self-tests proving the gate
    # is not vacuous) — verified locally with 0 skipped before wiring.
    "backend_nautilus/tests/test_indicator_liveness.py",
    # Campaign Governance Layer / Robustness UI drift guard (judgment day
    # round 1 de fix, Finding B): `test_campaign_sensitivity_dsr_threshold.py`
    # parses `frontend/src/utils/robustnessVerdict.ts::DSR_MIN` and compares
    # it byte-for-byte against `analysis_gates.py::DSR_MIN` — a silent split
    # between the Robustness UI verdict and the campaign SENSITIVITY_PASSED
    # gate is exactly the class of regression this file's own comments
    # already call a DEAD GATE: it lives under `backend_nautilus/tests/`,
    # which `pytest.ini`'s default `testpaths = backend/tests` never
    # collects (see `test_fidelity_gate_wiring.py`'s docstring), and no other
    # CI job ever invoked bare `pytest`. Pure stdlib (`re` + file read), no
    # `nautilus_trader` import, <1s wall.
    "backend_nautilus/tests/test_campaign_sensitivity_dsr_threshold.py",
    # Campaign Governance Layer / live-publisher drift guard (judgment day
    # round 2 de fix, Finding C): `test_campaign_live_trade_history_cap_
    # drift.py` parses `scripts/run_live_nautilus.py::_PublisherThread.
    # _MAX_TRADE_HISTORY` and compares it byte-for-byte against
    # `live_gates.py::_LIVE_TRADE_HISTORY_CAP` -- `campaign/`'s import rule
    # forbids importing the live runner directly, so the two are hand-copied
    # literals with no other cross-check (the only other test touching the
    # constant imports it FROM the module under test to size its own
    # fixture, which can never catch a change on the live side). Same class
    # of dead-gate risk as the DSR guard above: lives under
    # `backend_nautilus/tests/`, outside `pytest.ini`'s default scope. Pure
    # stdlib (`re` + file read), no `nautilus_trader` import, <1s wall.
    "backend_nautilus/tests/test_campaign_live_trade_history_cap_drift.py",
]
# Task 2.1 slice: nightly widens only to the existing import-safe characterization skeleton.
NIGHTLY_EXTRA_ARGS = [
    "backend_nautilus/tests/test_native_parity_multiday.py",
    # Bit-exact determinism suite (fixture-runnable): same config + same data
    # must produce bit-exact same trades/metrics. test_smoke_determinism_x3 is
    # now wired directly into BASE_GATE_ARGS above (FIX-6) — nightly scope is
    # BASE_GATE_ARGS + NIGHTLY_EXTRA_ARGS, so it is NOT duplicated here (that
    # would run the same bounded backtest twice in the nightly job for no
    # benefit). Only the node id NOT already covered by BASE_GATE_ARGS runs
    # here: test_multi_day_cross_day_determinism_x3 (spans the two committed
    # fixture days, ~single-digit-seconds extra over the smoke test). The
    # full-day node id (test_full_day_determinism_x3) is intentionally NOT
    # wired: it can take ~30min x3 (3x full-day native replays), too slow
    # even for nightly.
    "backend_nautilus/tests/test_backtest_determinism.py::"
    "TestBacktestDeterminism::test_multi_day_cross_day_determinism_x3",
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
# FIX-5 (JD Ronda 2 — nightly trigger): nightly scope runs the FULL content of
# NIGHTLY_ONLY_REPLAY_FILES (BASE_GATE_ARGS wires the whole file with no
# deselect for gate_scope=="nightly" — see _pytest_args_for_scope below). Most
# of those @slow cells are fixture-backed (committed 2026-03-04/2026-03-10
# aggTrades) and genuinely run on a data-free CI runner. Exactly ONE cell is
# NOT: test_momentum_long_depth_activation_runs_deterministically requires
# btcusdt/aggTrades/2026-03-19.parquet, which is NOT committed (only its
# depth_snapshots sibling is — see backend_nautilus/tests/fixtures/data/).
# On a data-free CI runner this SKIPs via its own skipif, and because it is
# mapped to the "signal_parity" gate (GATE_BY_PATTERN), the conservative
# any-skip-in-a-gate's-file => untested => fail rule in _per_gate_status would
# permanently red the nightly job — the exact "false-red gate" failure mode
# this whole exercise is guarding against, just relocated from PR to nightly.
#
# CHOSEN MITIGATION (deliberately the lower-risk option): deselect this ONE
# explicit, by-name node id from nightly's CI invocation, rather than teach
# _per_gate_status/_gate_result a new per-node-id "skip is green" exception
# for the signal_parity gate. A per-node-id skip-allow inside that shared
# classifier would also apply to PR scope (same function, same gate name) and
# risks quietly widening what counts as "passed" for signal_parity everywhere
# — exactly the failure class Ronda 1 already caused once. A static
# --deselect changes nothing about gate semantics: the cell is simply not
# claimed as "run" by the automated data-free nightly job. It is genuine,
# disclosed technical debt (see docs/BACKTEST_INDICATOR_TIERS.md-style
# honesty) — this specific depth-activation determinism cell is NOT covered
# by ANY currently-automated CI job (PR: dynamically deselected as @slow;
# nightly: deselected here for missing data) until someone runs it manually
# or a future data-provisioned runner adds 2026-03-19 aggTrades and removes
# this entry. See .github/workflows/fidelity-gates-nightly.yml for the
# CI-vs-deferred breakdown.
NIGHTLY_CI_DESELECT = [
    "--deselect",
    "backend_nautilus/tests/test_actor_planner_parity.py::"
    "test_momentum_long_depth_activation_runs_deterministically",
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
    # Distinct gate name (not reusing "determinism", already owned by
    # test_determinism_nautilus_fill.py in BASE_GATE_ARGS): both files' node
    # ids can be simultaneously selected in nightly scope, and
    # _per_gate_status keys its result dict by gate name, so two patterns
    # sharing one gate name would let the later-processed pattern's per-line
    # status silently overwrite the earlier one's.
    "test_backtest_determinism.py": "determinism_bitexact",
    # Coverage-honesty gate (FIX-7): distinct name, own file, no collision risk.
    "test_coverage_matrix.py": "coverage_honesty",
    # SILENT-DEAD-KEY liveness gate (Phase 3b): distinct name, own file, no
    # collision risk with any existing gate name above.
    "test_indicator_liveness.py": "indicator_liveness",
    # Campaign Governance Layer / Robustness UI drift guard (judgment day
    # round 2 de fix, Finding B): registered in BASE_GATE_ARGS above but was
    # missing from GATE_BY_PATTERN -- a failure here matched no known gate
    # pattern, so `_per_gate_status` returned it empty and the `failed_gates
    # or list(gates)` fallback in `_gate_result` misattributed the failure to
    # EVERY OTHER gate in the summary. Distinct name, own file, no collision
    # risk with any existing gate name above.
    "test_campaign_sensitivity_dsr_threshold.py": "campaign_sensitivity_drift",
    # Campaign Governance Layer / live-publisher drift guard (judgment day
    # round 2 de fix, Finding C): distinct name, own file, no collision risk
    # with any existing gate name above -- same wiring discipline the DSR
    # guard's own entry above establishes (a gate missing from this mapping
    # misattributes its failures to every other gate in the summary).
    "test_campaign_live_trade_history_cap_drift.py": "campaign_live_cap_drift",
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
        # See NIGHTLY_CI_DESELECT: one specific node id needs non-committed
        # 2026-03-19 aggTrades data and would otherwise skip-poison the
        # signal_parity gate on a data-free CI runner.
        pytest_args.extend(NIGHTLY_CI_DESELECT)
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


def _reset_stale_summary(summary_path: str) -> None:
    """Neutralise a PREVIOUS run's verdict before THIS run's own gate tests
    execute -- breaks the self-perpetuating "stale failed blocks native
    backtests, which re-fails the gates, which re-writes failed" loop (see
    module docstring's "RECOVERY PROCEDURE"). Removing the file is
    sufficient: `get_gate_status()` (`scripts/run_backtest_nautilus.py`)
    already treats a MISSING summary as `"untested"` (permissive for native
    execution, never a claim of promotion) -- that IS the sanctioned
    fail-open state this function produces, not a workaround.

    Best-effort: a locked/permission-denied file is left in place rather
    than crashing the gate runner over housekeeping (the tests below still
    consult `get_gate_status()` against that same path, so a genuine
    filesystem problem surfaces there anyway, not silently)."""
    try:
        Path(summary_path).unlink(missing_ok=True)
    except OSError:
        pass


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
    return 0, {
        "gate_status": "passed",
        "failed_gates": [],
        "untested_gates": [],
    }


def _pytest_diagnostics(stdout: str, stderr: str) -> dict[str, Any]:
    """Extract actionable bounded diagnostics without inflating the summary."""
    combined = stdout + stderr
    first_failed_node_id = None
    for line in combined.splitlines():
        match = re.match(r"^(\S.*?::\S.*?)\s+(?:FAILED|ERROR)(?:\s|$)", line)
        if match:
            first_failed_node_id = match.group(1)
            break

    counts: dict[str, int] = {}
    summary_lines = [line for line in combined.splitlines() if " in " in line]
    if summary_lines:
        for value, label in re.findall(
            r"(\d+)\s+(passed|failed|errors?|skipped|deselected|xfailed|xpassed)",
            summary_lines[-1],
        ):
            counts["error" if label in {"error", "errors"} else label] = int(value)
    return {
        "test_counts": counts,
        "first_failed_node_id": first_failed_node_id,
        "stdout_tail": stdout[-_DIAGNOSTIC_TAIL_CHARS:],
        "stderr_tail": stderr[-_DIAGNOSTIC_TAIL_CHARS:],
    }


def _persist_pytest_logs(summary_path: str, stdout: str, stderr: str) -> dict[str, str]:
    path = Path(summary_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    stdout_path = path.with_suffix(path.suffix + ".stdout.log")
    stderr_path = path.with_suffix(path.suffix + ".stderr.log")
    stdout_path.write_text(stdout, encoding="utf-8")
    stderr_path.write_text(stderr, encoding="utf-8")
    return {
        "stdout_log_path": str(stdout_path.resolve()),
        "stderr_log_path": str(stderr_path.resolve()),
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
    # Break the stale-verdict loop (see module docstring, "RECOVERY
    # PROCEDURE") BEFORE running any gate test -- a PREVIOUS run's "failed"
    # verdict must never block/poison the native backtests THIS run's own
    # gate tests are about to spawn.
    _reset_stale_summary(args.summary)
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
    diagnostics = _pytest_diagnostics(result.stdout, result.stderr)
    durable_logs = _persist_pytest_logs(args.summary, result.stdout, result.stderr)
    summary = {
        **gate_result,
        **_environment_metadata(),
        **diagnostics,
        **durable_logs,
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
