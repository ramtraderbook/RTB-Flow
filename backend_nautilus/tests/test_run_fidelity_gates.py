import builtins
import json
import sys
import types
from pathlib import Path

import scripts.run_fidelity_gates as run_fidelity_gates
from scripts.run_fidelity_gates import (
    BASE_GATE_ARGS,
    GATE_BY_PATTERN,
    NIGHTLY_CI_DESELECT,
    NIGHTLY_EXTRA_ARGS,
    PROJECT_ROOT,
    _apply_characterization_gate,
    _ensure_project_root_on_sys_path,
    _environment_metadata,
    _gate_result,
    _pytest_args_for_scope,
    _reset_stale_summary,
    _run_nightly_characterization,
    _selected_gates,
    _summarize_characterization,
)


def test_environment_metadata_records_python_and_nautilus_availability():
    metadata = _environment_metadata()

    assert metadata["python_executable"]
    assert metadata["python_version"]
    assert isinstance(metadata["nautilus_trader_available"], bool)
    assert metadata["generated_at_utc"].endswith("Z")
    assert metadata["cwd"]
    if metadata["nautilus_trader_available"]:
        assert metadata.get("nautilus_trader_version")


def test_pytest_args_for_scope_defaults_to_pr_without_incomplete_b2_tests():
    args = _pytest_args_for_scope("pr")

    assert "backend_nautilus/tests/test_parity_ci_gate.py" in args
    assert "backend_nautilus/tests/test_native_parity_second_strategy.py" not in args
    assert "backend_nautilus/tests/test_native_parity_multiday.py" not in args
    # PR scope deselects the @slow full-day planner-parity replays (nightly-only),
    # discovered dynamically by marker so newly added @slow tests are auto-excluded,
    # without a blanket `-m "not slow"` that would drop other @slow gates (e.g. the
    # wall-clock gate). Node ids may be parametrized, so match by substring.
    assert "--deselect" in args
    assert any("::test_planner_parity_matrix" in a for a in args)
    assert any("::test_engine_path_dependency_vs_full_parity" in a for a in args)
    # Regression guard: the depth-activation cell is @slow + local-only data (no
    # committed fixture), so on CI it skip-poisons the signal_parity gate unless it is
    # deselected from PR scope. This is the exact failure that turned master red.
    assert any(
        "::test_momentum_long_depth_activation_runs_deterministically" in a for a in args
    )
    # The non-@slow full-day compat/native replay is deselected for PR time.
    assert (
        "backend_nautilus/tests/test_native_parity.py::test_compat_vs_native_parity_full_day"
        in args
    )
    # Over-deselection guard: fast signal_parity tests MUST still run in PR scope.
    assert not any(
        "::test_dependency_plan_vs_full_plan_signal_equality" in a for a in args
    )
    assert "not slow" not in args


def test_pytest_args_for_scope_adds_nightly_characterization_skeleton_only():
    args = _pytest_args_for_scope("nightly")

    assert "backend_nautilus/tests/test_parity_ci_gate.py" in args
    assert "backend_nautilus/tests/test_native_parity_multiday.py" in args
    assert "backend_nautilus/tests/test_native_parity_second_strategy.py" not in args
    # Nightly still runs the (fixture-backed) planner-parity matrix and
    # engine-path-dependency cells — those must NOT be deselected.
    assert not any("::test_planner_parity_matrix" in a for a in args)
    assert not any("::test_engine_path_dependency_vs_full_parity" in a for a in args)


def test_nightly_scope_deselects_only_the_missing_2026_03_19_data_cell():
    # FIX-5 (JD Ronda 2 — nightly trigger mitigation): nightly wires the FULL
    # test_actor_planner_parity.py file (BASE_GATE_ARGS, no dynamic deselect
    # outside "pr" scope) — every cell except this one has committed fixture
    # data (2026-03-04/2026-03-10) and genuinely runs on a data-free CI
    # runner. Only the depth-activation determinism cell (needs non-committed
    # 2026-03-19 aggTrades) is excluded, and ONLY that one — a broader
    # deselect would silently widen untested surface.
    args = _pytest_args_for_scope("nightly")

    assert (
        "backend_nautilus/tests/test_actor_planner_parity.py::"
        "test_momentum_long_depth_activation_runs_deterministically"
        in NIGHTLY_CI_DESELECT
    )
    deselected = {
        args[i + 1] for i, a in enumerate(args) if a == "--deselect" and i + 1 < len(args)
    }
    assert (
        "backend_nautilus/tests/test_actor_planner_parity.py::"
        "test_momentum_long_depth_activation_runs_deterministically"
        in deselected
    )
    # Exactly one deselect in nightly scope — no broader exclusion crept in.
    assert len(deselected) == 1


def test_pr_scope_wires_bounded_bitexact_determinism_smoke_gate():
    # FIX-6 (JD Ronda 2): the fixture-backed, bounded bit-exact determinism
    # node id must run on every PR, not just nightly — it was previously
    # nightly-only and nothing ever triggered nightly, so it never ran in CI.
    args = _pytest_args_for_scope("pr")

    assert any(
        "test_backtest_determinism.py::"
        "TestBacktestDeterminism::test_smoke_determinism_x3" in a
        for a in args
    )
    # The slower/unbounded node ids in the same file must stay out of PR scope.
    assert not any("test_full_day_determinism_x3" in a for a in args)
    assert not any("test_multi_day_cross_day_determinism_x3" in a for a in args)


def test_nightly_scope_does_not_duplicate_the_pr_bitexact_smoke_node_id():
    # test_smoke_determinism_x3 now lives in BASE_GATE_ARGS (included in both
    # scopes) — NIGHTLY_EXTRA_ARGS must not re-list it, or nightly would run
    # the same bounded backtest twice for no benefit.
    smoke_node_id = (
        "backend_nautilus/tests/test_backtest_determinism.py::"
        "TestBacktestDeterminism::test_smoke_determinism_x3"
    )
    assert smoke_node_id in BASE_GATE_ARGS
    assert smoke_node_id not in NIGHTLY_EXTRA_ARGS
    # The cross-day node id stays nightly-only (not fast enough to duplicate
    # into every PR run, and not required for the PR-time bit-exact guarantee).
    cross_day_node_id = (
        "backend_nautilus/tests/test_backtest_determinism.py::"
        "TestBacktestDeterminism::test_multi_day_cross_day_determinism_x3"
    )
    assert cross_day_node_id in NIGHTLY_EXTRA_ARGS
    assert cross_day_node_id not in BASE_GATE_ARGS


def test_pr_scope_wires_coverage_matrix_gate():
    # FIX-7 (JD Ronda 2): coverage_matrix.py is pure-unit/data-free (~1s, 18
    # tests) and was a dead gate — present on disk, never wired into either
    # scope, so it never ran in CI and the funding_*/oi_*/liq_* partial
    # lock-in it guards was never actually enforced.
    args = _pytest_args_for_scope("pr")

    assert "backend_nautilus/tests/test_coverage_matrix.py" in args


def test_determinism_bitexact_and_coverage_honesty_gate_names_are_distinct():
    # Guards the exact dict-key-collision failure mode called out in the
    # GATE_BY_PATTERN comments: two DIFFERENT test files must never map to
    # the SAME gate name, or _per_gate_status would let one file's per-line
    # status silently overwrite the other's in the result dict.
    assert GATE_BY_PATTERN["test_backtest_determinism.py"] == "determinism_bitexact"
    assert GATE_BY_PATTERN["test_coverage_matrix.py"] == "coverage_honesty"
    assert GATE_BY_PATTERN["test_determinism_nautilus_fill.py"] == "determinism"
    # All three gate names distinct from each other.
    names = {
        GATE_BY_PATTERN["test_backtest_determinism.py"],
        GATE_BY_PATTERN["test_coverage_matrix.py"],
        GATE_BY_PATTERN["test_determinism_nautilus_fill.py"],
    }
    assert len(names) == 3


def test_selected_gates_for_pr_scope_include_new_gate_names():
    args = _pytest_args_for_scope("pr")
    gates = _selected_gates(args)

    assert "determinism_bitexact" in gates
    assert "coverage_honesty" in gates
    # Existing "determinism" gate (test_determinism_nautilus_fill.py) still
    # selected too — the two coexist without collapsing into one key.
    assert "determinism" in gates


def test_summarize_characterization_keeps_untested_non_blocking():
    summary = _summarize_characterization(
        {
            "cells": [
                {"status": "passed"},
                {"status": "untested", "reason": "missing_data"},
            ]
        }
    )

    assert summary == {
        "passed_cells": 1,
        "failed_cells": 0,
        "untested_cells": 1,
        "untested_reasons": {"missing_data": 1},
    }


def test_gate_result_passes_without_skips():
    output = (
        "backend_nautilus/tests/test_no_wall_clock_backtest_paths.py::test_no_wall_clock PASSED [ 33%]\n"
        "backend_nautilus/tests/test_actor_planner_parity.py::test_signal_parity PASSED [ 66%]\n"
        "backend_nautilus/tests/test_determinism_nautilus_fill.py::test_determinism PASSED [100%]\n"
        "\n"
        "====== 3 passed in 59.4s ======\n"
    )
    exit_code, summary = _gate_result(
        0,
        output,
        ["determinism", "signal_parity", "wall_clock"],
    )

    assert exit_code == 0
    assert summary == {
        "gate_status": "passed",
        "failed_gates": [],
        "untested_gates": [],
    }


def test_gate_result_fails_on_skipped_gate():
    output = (
        "backend_nautilus/tests/test_determinism_nautilus_fill.py::test_determinism SKIPPED [100%]\n"
        "\n"
        "====== 1 skipped in 10.0s ======\n"
    )
    exit_code, summary = _gate_result(
        0,
        output,
        ["determinism"],
    )

    assert exit_code == 1
    assert summary["gate_status"] == "failed"
    assert summary["failed_gates"] == []
    assert summary["untested_gates"] == ["determinism"]


def test_gate_result_fails_on_pytest_error():
    output = (
        "backend_nautilus/tests/test_no_wall_clock_backtest_paths.py::test_no_wall_clock FAILED [ 50%]\n"
        "backend_nautilus/tests/test_determinism_nautilus_fill.py::test_determinism FAILED [100%]\n"
        "\n"
        "====== 2 failed in 10.0s ======\n"
    )
    exit_code, summary = _gate_result(
        1,
        output,
        ["wall_clock", "determinism"],
    )

    assert exit_code == 1
    assert summary["gate_status"] == "failed"
    # Per-gate parsed failures are sorted alphabetically
    assert summary["failed_gates"] == ["determinism", "wall_clock"]
    assert summary["untested_gates"] == []


def test_gate_result_flags_xpass_as_untested_not_passed():
    # xfail-blindness regression guard: an XPASS line (an @xfail test that
    # unexpectedly passed) must never silently promote a gate to "passed",
    # even alongside genuine PASSED lines in the same file.
    output = (
        "backend_nautilus/tests/test_no_wall_clock_backtest_paths.py::test_a PASSED [ 50%]\n"
        "backend_nautilus/tests/test_no_wall_clock_backtest_paths.py::test_b XPASS [100%]\n"
        "\n"
        "====== 1 passed, 1 xpassed in 5.0s ======\n"
    )
    exit_code, summary = _gate_result(0, output, ["wall_clock"])

    assert exit_code == 1
    assert summary["gate_status"] == "failed"
    assert summary["failed_gates"] == []
    assert summary["untested_gates"] == ["wall_clock"]


def test_gate_result_flags_xfail_as_untested_not_passed():
    # A lingering XFAIL on a gate file is also flagged, not treated as a clean
    # pass — same conservative rule as SKIPPED.
    output = (
        "backend_nautilus/tests/test_determinism_nautilus_fill.py::test_a PASSED [ 50%]\n"
        "backend_nautilus/tests/test_determinism_nautilus_fill.py::test_b XFAIL [100%]\n"
        "\n"
        "====== 1 passed, 1 xfailed in 5.0s ======\n"
    )
    exit_code, summary = _gate_result(0, output, ["determinism"])

    assert exit_code == 1
    assert summary["gate_status"] == "failed"
    assert summary["failed_gates"] == []
    assert summary["untested_gates"] == ["determinism"]


def test_gate_result_still_fails_a_real_failure_alongside_xpass():
    # FAILED/ERROR must still take priority over XFAIL/XPASS classification.
    output = (
        "backend_nautilus/tests/test_no_wall_clock_backtest_paths.py::test_a FAILED [ 50%]\n"
        "backend_nautilus/tests/test_no_wall_clock_backtest_paths.py::test_b XPASS [100%]\n"
        "\n"
        "====== 1 failed, 1 xpassed in 5.0s ======\n"
    )
    exit_code, summary = _gate_result(1, output, ["wall_clock"])

    assert exit_code == 1
    assert summary["gate_status"] == "failed"
    assert summary["failed_gates"] == ["wall_clock"]


def test_gate_result_ignores_unmapped_file_skip():
    # An UNMAPPED file (in pytest_args but with no GATE_BY_PATTERN entry, e.g.
    # test_level_rejection_parity.py) that pytest.skips must NOT fail the
    # gate — its skip line doesn't match any selected gate's pattern, so
    # _per_gate_status never sees it, and there is no coarse whole-output
    # fallback anymore. A PASSED mapped gate alongside it must still be
    # reported clean (exit 0 / gate_status=passed). This is the exact CI
    # false-red this test guards against (JD fix round 1, FIX-1).
    output = (
        "backend_nautilus/tests/test_no_wall_clock_backtest_paths.py::test_a PASSED [ 50%]\n"
        "backend_nautilus/tests/test_some_unmapped_file.py::test_z SKIPPED [100%]\n"
        "\n"
        "====== 1 passed, 1 skipped in 5.0s ======\n"
    )
    exit_code, summary = _gate_result(0, output, ["wall_clock"])

    assert exit_code == 0
    assert summary == {
        "gate_status": "passed",
        "failed_gates": [],
        "untested_gates": [],
    }


def test_gate_result_testnet_smoke_skip_is_green():
    # R03 contract: for the testnet_smoke gate, "skipped" (keys absent in
    # this CI run) is explicitly green/passed.
    output = (
        "backend_nautilus/tests/test_testnet_smoke.py::test_a SKIPPED [100%]\n"
        "\n"
        "====== 1 skipped in 1.0s ======\n"
    )
    exit_code, summary = _gate_result(0, output, ["testnet_smoke"])

    assert exit_code == 0
    assert summary == {
        "gate_status": "passed",
        "failed_gates": [],
        "untested_gates": [],
    }


def test_apply_characterization_gate_fails_when_structural_cell_fails():
    exit_code, summary = _apply_characterization_gate(
        0,
        {
            "gate_status": "passed",
            "failed_gates": [],
            "untested_gates": [],
        },
        {
            "cells": [
                {
                    "status": "failed",
                    "structural_parity": {"verdict": "failed"},
                    "pnl_divergence": {
                        "median_pct": 300.0,
                        "p95_pct": 300.0,
                        "max_pct": 300.0,
                        "sign_flip_rate": 1.0,
                    },
                }
            ]
        },
    )

    assert exit_code == 1
    assert summary["gate_status"] == "failed"
    assert summary["failed_gates"] == ["nightly_characterization"]
    assert summary["characterization"]["failed_cells"] == 1


def test_apply_characterization_gate_keeps_pnl_diagnostics_non_blocking():
    exit_code, summary = _apply_characterization_gate(
        0,
        {
            "gate_status": "passed",
            "failed_gates": [],
            "untested_gates": [],
        },
        {
            "cells": [
                {
                    "status": "passed",
                    "structural_parity": {"verdict": "passed"},
                    "pnl_divergence": {
                        "median_pct": 300.0,
                        "p95_pct": 300.0,
                        "max_pct": 300.0,
                        "sign_flip_rate": 1.0,
                    },
                }
            ]
        },
    )

    assert exit_code == 0
    assert summary["gate_status"] == "passed"
    assert summary["failed_gates"] == []
    assert summary["characterization"]["failed_cells"] == 0


def test_ensure_project_root_on_sys_path_is_idempotent(monkeypatch):
    original_path = [str(PROJECT_ROOT), *sys.path]
    monkeypatch.setattr(sys, "path", original_path.copy())

    _ensure_project_root_on_sys_path()

    assert sys.path[0] == str(PROJECT_ROOT)
    assert sys.path.count(str(PROJECT_ROOT)) == 1


def test_run_nightly_characterization_adds_project_root_before_import(monkeypatch):
    fake_module = types.SimpleNamespace(
        run_nightly_characterization_report=lambda *, run_date: (
            PROJECT_ROOT / "results/parity_characterization" / f"{run_date}.json",
            {"cells": []},
        )
    )

    real_import = builtins.__import__

    def checking_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "backend_nautilus.tests.test_native_parity_multiday":
            assert str(PROJECT_ROOT) in sys.path
            return fake_module
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", checking_import)
    monkeypatch.setattr(
        sys,
        "path",
        [entry for entry in sys.path if entry != str(PROJECT_ROOT)],
    )

    report_path, report = _run_nightly_characterization(run_date="2026-06-12")

    assert report_path == PROJECT_ROOT / "results/parity_characterization/2026-06-12.json"
    assert report == {"cells": []}


# ---------------------------------------------------------------------
# Stale-verdict loop fix (2026-08-06): a summary left over from a PREVIOUS
# run must never block/poison THIS run's own gate tests. `main()` never
# executes here (the real gate suite takes ~14min and writes shared repo
# state, per the launch prompt's hard rule) -- `subprocess.run` is faked at
# the module level so no real pytest/backtest subprocess ever spawns.
# ---------------------------------------------------------------------


def test_reset_stale_summary_removes_an_existing_file(tmp_path):
    summary = tmp_path / "fidelity_gates_summary.json"
    summary.write_text(json.dumps({"gate_status": "failed"}), encoding="utf-8")

    _reset_stale_summary(str(summary))

    assert not summary.exists()


def test_reset_stale_summary_is_a_noop_when_no_file_exists(tmp_path):
    summary = tmp_path / "fidelity_gates_summary.json"
    assert not summary.exists()

    _reset_stale_summary(str(summary))  # must not raise

    assert not summary.exists()


class _FakeCompletedProcess:
    def __init__(self, returncode: int, stdout: str, stderr: str = ""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_main_neutralises_a_pre_seeded_failed_summary_before_gates_run(tmp_path, monkeypatch):
    """Proves the loop is broken: a summary PRE-SEEDED as `"failed"` (the
    exact state a prior crashed/interrupted run could leave behind) must
    NOT survive into this run's own gate execution, and this run's fresh
    verdict is NOT influenced by the stale one.

    `--pytest-args` bypasses `_pytest_args_for_scope`'s own dynamic-deselect
    `subprocess.run` call (an unrelated collection step), so exactly ONE
    faked `subprocess.run` call represents the actual gate command --
    inside it, `seen_summary_exists_at_run_time` records whether the
    pre-seeded stale file was still on disk at that point. It must not be:
    that is precisely the condition (a native backtest spawned mid-test
    consulting `get_gate_status()` against this same path) that used to
    latch the repo."""
    summary_path = tmp_path / "fidelity_gates_summary.json"
    summary_path.write_text(
        json.dumps({"gate_status": "failed", "failed_gates": ["wall_clock"]}),
        encoding="utf-8",
    )

    seen_summary_exists_at_run_time = []

    def _fake_run(cmd, **kwargs):
        seen_summary_exists_at_run_time.append(Path(summary_path).exists())
        return _FakeCompletedProcess(
            returncode=0,
            stdout=(
                "backend_nautilus/tests/test_no_wall_clock_backtest_paths.py::"
                "test_x PASSED [100%]\n"
            ),
        )

    monkeypatch.setattr(run_fidelity_gates.subprocess, "run", _fake_run)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_fidelity_gates.py",
            "--pytest-args",
            "backend_nautilus/tests/test_no_wall_clock_backtest_paths.py",
            "--summary",
            str(summary_path),
        ],
    )

    exit_code = run_fidelity_gates.main()

    # Exactly one gate command was executed, and by the time it "ran" the
    # stale file was already gone -- the reset happened before, not after.
    assert seen_summary_exists_at_run_time == [False]
    assert exit_code == 0
    written = json.loads(summary_path.read_text(encoding="utf-8"))
    assert written["gate_status"] == "passed"
    assert written["failed_gates"] == []


def test_main_still_produces_untested_summary_if_no_prior_file_existed(tmp_path, monkeypatch):
    """A crashed/interrupted run must leave the repo in the PERMISSIVE
    `untested` state, never a stale `passed` -- `_reset_stale_summary` is a
    plain delete-if-present, never a "write a green placeholder" shortcut.
    Simulated here by a subprocess that never completes the write (mirrors
    `get_gate_status()`'s own missing-file contract, `run_backtest_
    nautilus.py`) -- this test only proves `main()` never fabricates a
    summary file when none existed and the run is interrupted before its
    own final `write_text`."""
    summary_path = tmp_path / "fidelity_gates_summary.json"
    assert not summary_path.exists()

    def _fake_run_raises(cmd, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(run_fidelity_gates.subprocess, "run", _fake_run_raises)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_fidelity_gates.py",
            "--pytest-args",
            "backend_nautilus/tests/test_no_wall_clock_backtest_paths.py",
            "--summary",
            str(summary_path),
        ],
    )

    try:
        run_fidelity_gates.main()
    except KeyboardInterrupt:
        pass

    # No summary was ever written -- get_gate_status() reads a missing file
    # as "untested" (permissive), never fabricates a stale "passed".
    assert not summary_path.exists()
