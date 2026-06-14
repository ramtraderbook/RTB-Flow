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
    # PR scope deselects the @slow full-day planner-parity matrix (nightly-only) by
    # node id, without a blanket `-m "not slow"` that would drop other @slow gates.
    assert "--deselect" in args
    assert (
        "backend_nautilus/tests/test_actor_planner_parity.py::test_planner_parity_matrix"
        in args
    )
    assert (
        "backend_nautilus/tests/test_actor_planner_parity.py::test_engine_path_dependency_vs_full_parity"
        in args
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
