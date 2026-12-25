"""Read-only model results file and API endpoint (display only)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

NOW_MS = int(datetime(2026, 12, 25, 15, 30, tzinfo=timezone.utc).timestamp() * 1000)


def _payload(**overrides):
    base = {
        "schema_version": 1,
        "generated_at": "2026-12-25T15:00:00Z",
        "source": "results/multi_signal/report/{metrics.json,ui_data.json}",
        "approved_for_trading": True,  # endpoint must force false
        "warning": "research candidate, display only",
        "backtesting": {
            "source": "results/multi_signal/report/{metrics.json,ui_data.json}",
            "generated_at": "2026-12-25T14:00:00Z",
            "periods": [
                {"id": "spot_2018_2019", "label": "2018–19 spot · sin DOM", "metrics": {"trades": 192}},
                {"id": "nodom_2021_2023", "label": "2021–23 sin DOM", "metrics": {"trades": 171}},
                {"id": "dom_2024_2026", "label": "2024–26 con DOM", "metrics": {"trades": 221}},
            ],
            "equity": {"source": "ui_data.json#equity_weekly", "generated_at": "2026-12-25T14:00:00Z", "series": [["2024-01-01", 0.15, 0.0]]},
            "drawdown": {"source": "ui_data.json#equity_weekly", "generated_at": "2026-12-25T14:00:00Z", "series": [["2024-01-01", 0.0]]},
            "monthly": {"source": "ui_data.json#monthly", "generated_at": "2026-12-25T14:00:00Z", "series": [["2024-01", -0.21]]},
            "trades": {"source": "ui_data.json#trades_last", "generated_at": "2026-12-25T14:00:00Z", "items": [], "total": 221},
        },
        "full_replay": None,
    }
    base.update(overrides)
    return base


def _make_service(tmp_path: Path):
    from backend_nautilus.hourly_flow.service import HourlyFlowService, create_app

    data_root = tmp_path / "data_root"
    state_root = tmp_path / "state"
    svc = HourlyFlowService(
        data_root, state_root, clock=lambda: NOW_MS, rebuild_hours=0,
        positioning_enabled=False, background_rebuild=False,
    )
    return svc, create_app(svc), data_root / "results" / "multi_signal" / "live"


def test_load_model_results_absent_corrupt_oversized_and_valid(tmp_path):
    from backend_nautilus.hourly_flow.model_results import (
        load_model_results,
        MAX_RESULTS_BYTES,
    )

    absent = load_model_results(tmp_path / "missing.json", now_ms=NOW_MS)
    assert absent["status"] == "not_available"
    assert absent["reason"] == "results_file_absent"
    assert absent["approved_for_trading"] is False
    assert absent["backtesting"] is None

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text('{"approved_for_trading": false, "backtesting": {', encoding="utf-8")
    bad = load_model_results(corrupt, now_ms=NOW_MS)
    assert bad["status"] == "error"
    assert bad["reason"] == "results_file_corrupt"
    assert bad["approved_for_trading"] is False

    not_object = tmp_path / "array.json"
    not_object.write_text("[1, 2, 3]", encoding="utf-8")
    assert load_model_results(not_object, now_ms=NOW_MS)["reason"] == "results_file_corrupt"

    large = tmp_path / "large.json"
    large.write_text("x" * (MAX_RESULTS_BYTES + 1), encoding="utf-8")
    too_large = load_model_results(large, now_ms=NOW_MS)
    assert too_large["status"] == "error"
    assert too_large["reason"] == "results_file_too_large"
    assert too_large["approved_for_trading"] is False

    valid_path = tmp_path / "valid.json"
    valid_path.write_text(json.dumps(_payload()), encoding="utf-8")
    valid = load_model_results(valid_path, now_ms=NOW_MS)
    assert valid["status"] == "ok"
    assert valid["approved_for_trading"] is False
    assert valid["generated_at"] == "2026-12-25T15:00:00Z"
    assert valid["source"] == "results/multi_signal/report/{metrics.json,ui_data.json}"
    assert valid["backtesting"]["periods"][2]["label"] == "2024–26 con DOM"
    assert valid["backtesting"]["periods"][2]["metrics"]["trades"] == 221
    assert valid["backtesting"]["trades"]["total"] == 221
    assert valid["full_replay"] is None


def test_load_model_results_preserves_full_replay_block(tmp_path):
    from backend_nautilus.hourly_flow.model_results import load_model_results

    path = tmp_path / "results.json"
    path.write_text(json.dumps(_payload(full_replay={
        "source": "results/multi_signal/full_replay/stats.json",
        "generated_at": "2026-12-25T15:10:00Z",
        "data": {"orders": 414},
    })), encoding="utf-8")
    out = load_model_results(path, now_ms=NOW_MS)
    assert out["status"] == "ok"
    assert out["full_replay"]["generated_at"] == "2026-12-25T15:10:00Z"
    assert out["full_replay"]["data"]["orders"] == 414


def test_api_model_results_endpoint_states_get_only_and_isolated(tmp_path):
    svc, app, live_dir = _make_service(tmp_path)
    client = TestClient(app)

    absent = client.get("/api/hourly-flow/model-results")
    assert absent.status_code == 200
    body = absent.json()
    assert body["status"] == "not_available"
    assert body["reason"] == "results_file_absent"
    assert body["approved_for_trading"] is False
    assert body["backtesting"] is None

    assert client.post("/api/hourly-flow/model-results").status_code == 405

    results_path = live_dir / "model_results.json"
    results_path.parent.mkdir(parents=True, exist_ok=True)
    results_path.write_text(json.dumps(_payload()), encoding="utf-8")
    ok = client.get("/api/hourly-flow/model-results")
    assert ok.status_code == 200
    ok_body = ok.json()
    assert ok_body["status"] == "ok"
    assert ok_body["approved_for_trading"] is False
    assert ok_body["backtesting"]["periods"][0]["label"] == "2018–19 spot · sin DOM"
    assert ok_body["backtesting"]["equity"]["series"][0][0] == "2024-01-01"

    results_path.write_text("not json", encoding="utf-8")
    corrupt = client.get("/api/hourly-flow/model-results")
    assert corrupt.status_code == 200
    assert corrupt.json()["status"] == "error"
    assert corrupt.json()["reason"] == "results_file_corrupt"
    # Other endpoints remain independent and healthy.
    assert client.get("/api/hourly-flow/model-history").status_code == 200
    assert client.get("/api/hourly-flow/model-trades").status_code == 200
    assert client.get("/api/hourly-flow/health").status_code == 200


def test_service_model_results_never_raises(tmp_path, monkeypatch):
    svc, _app, _live = _make_service(tmp_path)

    def boom(_path, now_ms=None):
        raise RuntimeError("disk exploded")

    monkeypatch.setattr("backend_nautilus.hourly_flow.service.load_model_results", boom)
    out = svc.model_results()
    assert out["status"] == "error"
    assert out["approved_for_trading"] is False
