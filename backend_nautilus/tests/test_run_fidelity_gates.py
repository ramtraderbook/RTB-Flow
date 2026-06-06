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
    exit_code, summary = _gate_result(
        0,
        "7 passed in 59.4s",
        ["determinism", "signal_parity", "wall_clock"],
    )

    assert exit_code == 0
    assert summary == {
        "gate_status": "passed",
        "failed_gates": [],
        "untested_gates": [],
    }


def test_gate_result_fails_on_skipped_gate():
    exit_code, summary = _gate_result(
        0,
        "6 passed, 1 skipped in 10.0s",
        ["determinism"],
    )

    assert exit_code == 1
    assert summary["gate_status"] == "failed"
    assert summary["failed_gates"] == []
    assert summary["untested_gates"] == ["determinism"]


def test_gate_result_fails_on_pytest_error():
    exit_code, summary = _gate_result(
        1,
        "1 failed, 6 passed in 10.0s",
        ["wall_clock", "determinism"],
    )

    assert exit_code == 1
    assert summary["gate_status"] == "failed"
    assert summary["failed_gates"] == ["wall_clock", "determinism"]
    assert summary["untested_gates"] == []


def test_has_pytest_skips_detects_summary_only():
    assert _has_pytest_skips("7 passed in 10s") is False
    assert _has_pytest_skips("6 passed, 1 skipped in 10s") is True
