import argparse
import json
from pathlib import Path

import pytest

from scripts.verify_p0_5_screening_milestone import classify_evidence


def test_harness_classifies_only_configured_provider_with_real_data_as_productive(tmp_path):
    (tmp_path / "BTCUSDT-aggTrades-2026-01-01.zip").write_bytes(b"data")
    assert classify_evidence("configured", tmp_path) == "productive-real-data"
    assert classify_evidence("injected", tmp_path) == "injected-not-productive"


def test_harness_fails_closed_when_real_data_root_is_absent(tmp_path):
    with pytest.raises(ValueError, match="aggTrades"):
        classify_evidence("configured", tmp_path)


def test_harness_builds_workspace_local_isolated_runtime_environment(tmp_path):
    from scripts.verify_p0_5_screening_milestone import isolated_runtime_environment

    real_data = tmp_path / "real-data"
    (real_data / "btcusdt" / "aggTrades").mkdir(parents=True)
    (real_data / "btcusdt" / "aggTrades" / "2026-01-01.parquet").write_bytes(b"real")
    isolation_root = tmp_path / "isolated"

    environment = isolated_runtime_environment(isolation_root, real_data)

    assert environment["RTB_DB_PATH"] == str(isolation_root / "state" / "rtbflow.db")
    assert environment["RTB_NAUTILUS_DATA_ROOT"] == str(real_data.resolve())
    assert environment["RTB_NAUTILUS_RESULTS_ROOT"].startswith(str(isolation_root))
    assert environment["TMP"] == environment["TEMP"] == str(isolation_root / "tmp")


def test_harness_rejects_terminal_run_without_durable_screening(monkeypatch, tmp_path):
    import scripts.verify_p0_5_screening_milestone as harness

    real_data = tmp_path / "real-data"
    (real_data / "btcusdt" / "aggTrades").mkdir(parents=True)
    (real_data / "btcusdt" / "aggTrades" / "2026-01-01.parquet").write_bytes(b"real")
    request_json = tmp_path / "request.json"
    request_json.write_text(json.dumps({"strategy_brief": "real vertical"}), encoding="utf-8")
    replies = iter(({"run_id": "vertical-1"}, {"state": "COMPLETED_NO_VALIDATED_CANDIDATE", "shortlist": [], "downstream_calls": 0}))
    monkeypatch.setattr(harness, "_json_request", lambda *args, **kwargs: next(replies))
    args = argparse.Namespace(
        provider="configured", data_root=real_data, request_json=request_json,
        api_url="http://127.0.0.1:8765", timeout_seconds=1, poll_seconds=0,
    )

    with pytest.raises(AssertionError, match="durable SCREENING"):
        harness.run(args)


def test_isolated_server_exposes_only_the_generator_api():
    from scripts.p0_5_isolated_server import create_app

    paths = set(create_app().openapi()["paths"])

    assert "/api/generator/llm/milestones" in paths
    assert not any("campaign" in path.lower() or "paper" in path.lower() for path in paths)


def test_nautilus_runtime_paths_accept_isolated_data_and_output_roots(tmp_path):
    from backend_nautilus.api.backtest_routes import resolve_runtime_paths

    data_root = tmp_path / "real-data"
    results_root = tmp_path / "isolated-results"
    logs_root = tmp_path / "isolated-logs"
    paths = resolve_runtime_paths(
        data_root=str(data_root), results_root=str(results_root), logs_root=str(logs_root)
    )

    assert paths == (data_root, results_root, logs_root)


def test_harness_rejects_an_unbound_isolation_root(tmp_path):
    import scripts.verify_p0_5_screening_milestone as harness

    real_data = tmp_path / "real-data"
    (real_data / "btcusdt" / "aggTrades").mkdir(parents=True)
    (real_data / "btcusdt" / "aggTrades" / "2026-01-01.parquet").write_bytes(b"real")
    request_json = tmp_path / "request.json"
    request_json.write_text("{}", encoding="utf-8")
    args = argparse.Namespace(
        provider="configured", data_root=real_data, request_json=request_json,
        api_url="http://127.0.0.1:8765", timeout_seconds=1, poll_seconds=0,
        isolation_root=tmp_path / "isolation",
    )

    with pytest.raises(RuntimeError, match="isolated runtime environment"):
        harness.run(args)


def test_llm_worker_logs_honor_isolated_runtime_root(monkeypatch, tmp_path):
    from backend.api.generator_routes import _resolve_llm_logs_root

    isolated_logs = tmp_path / "isolated" / "logs"
    monkeypatch.setenv("RTB_LLM_LOGS_ROOT", str(isolated_logs))

    assert _resolve_llm_logs_root() == str(isolated_logs)


def test_harness_failure_diagnostic_is_redacted_and_preserves_phase(monkeypatch, tmp_path):
    from scripts.verify_p0_5_screening_milestone import build_failure_diagnostic

    monkeypatch.setenv("BINANCE_API_KEY", "secret-value")
    args = argparse.Namespace(
        provider="configured", data_root=tmp_path / "data", request_json=tmp_path / "request.json",
        api_url="http://127.0.0.1:8765", isolation_root=tmp_path / "isolated",
    )

    diagnostic = build_failure_diagnostic(args, phase="milestone_post", error=RuntimeError("connection failed"))

    assert diagnostic["phase"] == "milestone_post"
    assert diagnostic["error"] == {"type": "RuntimeError", "message": "connection failed"}
    assert diagnostic["environment"]["BINANCE_API_KEY"] == "set"
    assert "secret-value" not in json.dumps(diagnostic)


def test_real_vertical_payload_uses_an_api_accepted_web_source():
    from backend.api.generator_routes import MilestoneRunBody
    from scripts.verify_p0_5_screening_milestone import build_real_vertical_payload

    payload = build_real_vertical_payload(provider="anthropic")
    admitted = MilestoneRunBody.model_validate(payload)

    assert admitted.run_config.source == "web"
    assert admitted.run_config.date_from == "2026-01-01"
    assert admitted.run_config.date_to == "2026-01-07"


def test_provider_free_vertical_accepts_nonvacuous_validated_bundle_result():
    from scripts.verify_p0_5_screening_milestone import validate_provider_free_terminal

    result = validate_provider_free_terminal(
        bundle_result={"evidence_class": "productive", "downstream_calls": 0},
        milestone={"state": "VALIDATED", "shortlist": [{"rank": 1, "yaml_sha256": "a" * 64}], "candidate": {"receipt_sha256": "b" * 64}, "downstream_calls": 0},
    )

    assert result == {"provider_calls": 0, "downstream_calls": 0, "terminal_state": "VALIDATED"}


def test_provider_free_vertical_rejects_exhausted_or_vacuous_terminal():
    from scripts.verify_p0_5_screening_milestone import validate_provider_free_terminal

    with pytest.raises(AssertionError, match="VALIDATED"):
        validate_provider_free_terminal(
            bundle_result={"evidence_class": "productive", "downstream_calls": 0},
            milestone={"state": "COMPLETED_NO_VALIDATED_CANDIDATE", "shortlist": [], "candidate": None, "downstream_calls": 0},
        )
