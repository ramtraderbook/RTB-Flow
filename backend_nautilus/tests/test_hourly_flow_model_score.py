"""Read-only model-score reducer and API endpoint for hourly flow (T3)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

HOUR_MS = 3_600_000
NOW_MS = int(datetime(2026, 12, 24, 19, 30, tzinfo=timezone.utc).timestamp() * 1000)
HOUR_TS_MS = int(datetime(2026, 12, 24, 19, 0, tzinfo=timezone.utc).timestamp() * 1000)

REDUCED_KEYS = {
    "status", "generated_at", "hour_ts", "score_percentile", "label",
    "decision_ts", "decision_score_percentile", "target_exposure",
    "previous_exposure", "rules", "next_decision_ts", "contributions_ridge",
    "data_quality", "approved_for_trading",
}


def _score_payload(**overrides):
    base = {
        "approved_for_trading": False,
        "warning": "research candidate, display only; not approved for paper or real money",
        "generated_at": "2026-12-24T19:15:44Z",
        "model_month": "2026-12",
        "model_train_end": "2026-11-27T23:00:00",
        "hour_ts": "2026-12-24T19:00:00Z",
        "score_status": "ok",
        "score_percentile": 74.0741,
        "label": "neutral",
        "decision_ts": "2026-12-24T16:00:00Z",
        "execution_ts": "2026-12-24T16:05:00Z",
        "decision_score_percentile": 80.0926,
        "decision_status": "applied",
        "target_exposure": 0.063285,
        "previous_exposure": 0.020792,
        "rules": {"long": 3, "short": 0, "flat": 9},
        "next_decision_ts": "2026-12-24T20:00:00Z",
        "contributions_ridge": {
            "order_flow": -0.0032,
            "order_book": -0.3403,
            "positioning": 0.4651,
            "price_volatility": -0.0712,
            "levels": 0.0908,
        },
        "data_quality": {
            "not_available_reasons": [],
            "notes": [],
            "last_hour": {"trades_ok": True, "depth_ok": True},
        },
    }
    base.update(overrides)
    return base


def _write_score(tmp_path: Path, payload) -> Path:
    path = tmp_path / "score.json"
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_load_model_score_reduces_real_shape(tmp_path):
    from backend_nautilus.hourly_flow.model_score import load_model_score

    path = _write_score(tmp_path, _score_payload())
    reduced = load_model_score(path, NOW_MS)

    assert set(reduced) == REDUCED_KEYS
    assert reduced["status"] == "ok"
    assert reduced["generated_at"] == "2026-12-24T19:15:44Z"
    assert reduced["hour_ts"] == "2026-12-24T19:00:00Z"
    assert reduced["score_percentile"] == pytest.approx(74.0741)
    assert reduced["label"] == "neutral"
    assert reduced["decision_ts"] == "2026-12-24T16:00:00Z"
    assert reduced["decision_score_percentile"] == pytest.approx(80.0926)
    assert reduced["target_exposure"] == pytest.approx(0.063285)
    assert reduced["previous_exposure"] == pytest.approx(0.020792)
    assert reduced["rules"] == {"long": 3, "short": 0, "flat": 9}
    assert reduced["next_decision_ts"] == "2026-12-24T20:00:00Z"
    assert reduced["contributions_ridge"]["positioning"] == pytest.approx(0.4651)
    assert reduced["contributions_ridge"]["order_book"] == pytest.approx(-0.3403)
    assert reduced["data_quality"] == {"not_available_reasons": []}
    assert reduced["approved_for_trading"] is False


def test_load_model_score_marks_stale_after_2h30m_and_nulls_score(tmp_path):
    from backend_nautilus.hourly_flow.model_score import load_model_score

    path = _write_score(tmp_path, _score_payload())
    threshold_ms = 2 * HOUR_MS + 30 * 60_000

    fresh = load_model_score(path, HOUR_TS_MS + threshold_ms)
    assert fresh["status"] == "ok"
    assert fresh["score_percentile"] == pytest.approx(74.0741)
    assert fresh["label"] == "neutral"

    stale = load_model_score(path, HOUR_TS_MS + threshold_ms + 1)
    assert stale["status"] == "stale"
    assert stale["score_percentile"] is None
    assert stale["label"] is None
    # context fields remain available for display/debugging
    assert stale["decision_ts"] == "2026-12-24T16:00:00Z"
    assert stale["next_decision_ts"] == "2026-12-24T20:00:00Z"
    assert stale["rules"] == {"long": 3, "short": 0, "flat": 9}
    assert stale["approved_for_trading"] is False


def test_load_model_score_not_available_keeps_reasons(tmp_path):
    from backend_nautilus.hourly_flow.model_score import load_model_score

    reasons = ["last_hour_lacks_trades", "more_than_10pct_of_168h_lack_trades_or_depth"]
    path = _write_score(tmp_path, _score_payload(
        score_status="not_available",
        score_percentile="not_available",
        label="not_available",
        contributions_ridge=None,
        data_quality={"not_available_reasons": reasons, "notes": ["x"]},
    ))
    reduced = load_model_score(path, NOW_MS)
    assert reduced["status"] == "not_available"
    assert reduced["score_percentile"] is None
    assert reduced["label"] is None
    assert reduced["contributions_ridge"] is None
    assert reduced["data_quality"] == {"not_available_reasons": reasons}


def test_load_model_score_missing_file_returns_missing(tmp_path):
    from backend_nautilus.hourly_flow.model_score import load_model_score

    reduced = load_model_score(tmp_path / "absent.json", NOW_MS)
    assert set(reduced) == REDUCED_KEYS
    assert reduced["status"] == "missing"
    assert reduced["score_percentile"] is None
    assert reduced["label"] is None
    assert reduced["target_exposure"] is None
    assert reduced["data_quality"] == {"not_available_reasons": []}
    assert reduced["approved_for_trading"] is False


def test_load_model_score_partially_written_or_unreadable_is_error(tmp_path):
    from backend_nautilus.hourly_flow.model_score import load_model_score

    partial = _write_score(tmp_path, '{"approved_for_trading": false, "hour_ts": "2026-')
    r = load_model_score(partial, NOW_MS)
    assert r["status"] == "error"
    assert r["score_percentile"] is None
    assert r["label"] is None

    not_object = _write_score(tmp_path, "[1, 2, 3]")
    assert load_model_score(not_object, NOW_MS)["status"] == "error"

    directory = tmp_path / "score_dir"
    directory.mkdir()
    assert load_model_score(directory, NOW_MS)["status"] == "error"


def _make_service(tmp_path: Path, score_payload=None, *, model_score_file=None):
    from backend_nautilus.hourly_flow.service import HourlyFlowService, create_app

    data_root = tmp_path / "data_root"
    state_root = tmp_path / "state"
    score_file = data_root / "results" / "multi_signal" / "live" / "score.json"
    score_file.parent.mkdir(parents=True, exist_ok=True)
    if score_payload is not None:
        score_file.write_text(json.dumps(score_payload), encoding="utf-8")
    now = NOW_MS
    svc = HourlyFlowService(
        data_root, state_root, clock=lambda: now, rebuild_hours=0,
        positioning_enabled=False, background_rebuild=False,
        model_score_file=model_score_file,
    )
    return svc, create_app(svc), score_file


def test_api_model_score_returns_reduced_file_and_is_read_only(tmp_path):
    svc, app, _ = _make_service(tmp_path, _score_payload())
    client = TestClient(app)
    r = client.get("/api/hourly-flow/model-score")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == REDUCED_KEYS
    assert body["status"] == "ok"
    assert body["score_percentile"] == pytest.approx(74.0741)
    assert body["label"] == "neutral"
    assert body["data_quality"] == {"not_available_reasons": []}
    assert client.post("/api/hourly-flow/model-score").status_code == 405


def test_api_model_score_missing_or_broken_never_breaks_other_endpoints(tmp_path):
    svc, app, score_file = _make_service(tmp_path, _score_payload())
    client = TestClient(app)
    assert client.get("/api/hourly-flow/model-score").json()["status"] == "ok"

    # deleted after the service started: read per request, degrades to missing
    score_file.unlink()
    missing = client.get("/api/hourly-flow/model-score")
    assert missing.status_code == 200
    assert missing.json()["status"] == "missing"
    assert client.get("/api/hourly-flow?hours=2").status_code == 200
    assert client.get("/api/hourly-flow/health").status_code == 200

    # partially written file: error status, other endpoints keep working
    score_file.write_text('{"score_percentile": 7', encoding="utf-8")
    broken = client.get("/api/hourly-flow/model-score")
    assert broken.status_code == 200
    assert broken.json()["status"] == "error"
    assert client.get("/api/hourly-flow?hours=2").status_code == 200
    assert client.get("/api/hourly-flow/health").status_code == 200


def test_api_model_score_explicit_file_override(tmp_path):
    svc, app, _ = _make_service(tmp_path, None)
    custom = tmp_path / "custom_score.json"
    custom.write_text(json.dumps(_score_payload(label="compra fuerte", score_percentile=95.5)), encoding="utf-8")
    svc.model_score_file = custom
    client = TestClient(app)
    body = client.get("/api/hourly-flow/model-score").json()
    assert body["status"] == "ok"
    assert body["label"] == "compra fuerte"
    assert body["score_percentile"] == pytest.approx(95.5)


def test_cli_model_score_file_flag():
    import importlib.util

    script = Path(__file__).resolve().parents[2] / "scripts" / "run_hourly_flow.py"
    spec = importlib.util.spec_from_file_location("run_hourly_flow_cli_score_test", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    args = mod.parse_args(["--model-score-file", "D:/tmp/custom_score.json"])
    assert args.model_score_file == "D:/tmp/custom_score.json"
    assert mod.parse_args([]).model_score_file is None
