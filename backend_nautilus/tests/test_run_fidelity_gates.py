from scripts.run_fidelity_gates import _environment_metadata, _gate_result, _has_pytest_skips


def test_environment_metadata_records_python_and_nautilus_availability():
    metadata = _environment_metadata()

    assert metadata["python_executable"]
    assert metadata["python_version"]
    assert isinstance(metadata["nautilus_trader_available"], bool)
    assert metadata["generated_at_utc"].endswith("Z")
    assert metadata["cwd"]
    if metadata["nautilus_trader_available"]:
        assert metadata.get("nautilus_trader_version")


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
