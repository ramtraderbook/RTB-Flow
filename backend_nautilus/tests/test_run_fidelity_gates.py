import builtins
import sys
import types

from scripts.run_fidelity_gates import (
    PROJECT_ROOT,
    _apply_characterization_gate,
    _ensure_project_root_on_sys_path,
    _environment_metadata,
    _gate_result,
    _has_pytest_skips,
    _pytest_args_for_scope,
    _run_nightly_characterization,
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
    # Nightly runs the planner-parity matrix — it must NOT be deselected.
    assert "--deselect" not in args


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


def test_has_pytest_skips_detects_summary_only():
    assert _has_pytest_skips("7 passed in 10s") is False
    assert _has_pytest_skips("6 passed, 1 skipped in 10s") is True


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


def test_gate_result_flags_unmapped_skip_via_coarse_fallback():
    # Coarse _has_pytest_skips safety net: a skip appears in the overall
    # pytest output but the skipped line's file isn't in GATE_BY_PATTERN (or
    # isn't part of the currently selected gates), so per-line detection can't
    # attribute it to any mapped gate. Must still fail closed, not pass.
    output = (
        "backend_nautilus/tests/test_no_wall_clock_backtest_paths.py::test_a PASSED [ 50%]\n"
        "backend_nautilus/tests/test_some_unmapped_file.py::test_z SKIPPED [100%]\n"
        "\n"
        "====== 1 passed, 1 skipped in 5.0s ======\n"
    )
    exit_code, summary = _gate_result(0, output, ["wall_clock"])

    assert exit_code == 1
    assert summary["gate_status"] == "failed"
    assert summary["failed_gates"] == []
    assert summary["untested_gates"] == ["wall_clock"]


def test_gate_result_testnet_smoke_skip_override_not_double_flagged():
    # R03 non-regression: testnet_smoke's own accepted "skip is green" override
    # must still short-circuit cleanly through explained_skip, without the new
    # coarse _has_pytest_skips fallback re-flagging the same skip as unmapped.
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
