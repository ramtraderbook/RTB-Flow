"""Configuration-only parity with the existing HTTP preflight."""
import os
import subprocess
import sys
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import generator_routes as routes
from backend.generator.launch_config import normalize_launch_payload


BASE = {"strategy_brief": "scalp", "run_config": {"indicator_filters": {"modules": ["orderflow"]}}}


@pytest.mark.parametrize("payload", [
    {"strategy_brief": "scalp"},
    {**BASE, "run_config": {**BASE["run_config"], "direction": "LONG", "initial_capital": 2000, "leverage": 2, "backtest_mode": "fast"}, "generator_features": {"hypothesis_planner_v1": True, "structured_strategy_draft_v1": True}, "designer": {"planner_mode": "separate", "provider": "openai", "max_budget_usd": 3}},
    {**BASE, "generator_features": {"not_a_feature": True}},
    {**BASE, "designer": {"planner_mode": "separate"}},
    {**BASE, "run_config": {**BASE["run_config"], "date_from": "2026-03-10", "date_to": "2026-01-01"}},
    BASE,
])
def test_configuration_parity(payload):
    app = FastAPI()
    app.include_router(routes.router)
    with patch.object(routes, "_ensure_nautilus_cache_coverage_or_400"), \
         patch.object(routes, "_get_nautilus_venv_python", return_value="python"), \
         patch.object(routes, "_fidelity_gate_ready", return_value=True), \
         patch("backend.llm.factory.list_available_providers", return_value=[]), \
         TestClient(app) as client:
        response = client.post("/api/generator/llm/preflight?lane=classic", json=payload)
    if response.status_code == 422:
        messages = [item["msg"] for item in response.json()["detail"]]
    else:
        assert response.status_code == 200
        messages = response.json()["launch"]["config_errors"]
    normalized, errors = normalize_launch_payload(payload, mode="classic")
    assert [error["message"] for error in errors] == messages
    assert bool(errors) == bool(messages)
    assert normalized["preflight_version"] == 1
    if payload.get("designer", {}).get("planner_mode") == "separate" and not errors:
        assert normalized["body"]["run_config"]["backtest_mode"] == "precise"
        assert normalized["body"]["generator_features"] == payload["generator_features"]
    assert all(set(error) == {"field", "message"} for error in errors)


@pytest.mark.parametrize("end,too_short", [("2026-01-20", True), ("2026-01-21", False)])
def test_preflight_lane_default_and_design_window_boundary(end, too_short):
    payload = {**BASE, "run_config": {**BASE["run_config"],
               "date_from": "2026-01-01", "date_to": end}}
    app = FastAPI()
    app.include_router(routes.router)
    with patch.object(routes, "_ensure_nautilus_cache_coverage_or_400"), \
         patch.object(routes, "_get_nautilus_venv_python", return_value="python"), \
         patch.object(routes, "_fidelity_gate_ready", return_value=True), \
         patch("backend.llm.factory.list_available_providers", return_value=[]), \
         TestClient(app) as client:
        default = client.post("/api/generator/llm/preflight", json=payload)
        milestone = client.post("/api/generator/llm/preflight?lane=milestone", json=payload)
        classic = client.post("/api/generator/llm/preflight?lane=classic", json=payload)
    assert default.status_code == milestone.status_code == classic.status_code == 200
    assert default.json() == milestone.json()
    milestone_data, classic_data = milestone.json(), classic.json()
    error = "La ventana de diseño debe contener al menos 14 días"
    assert (error in milestone_data["launch"]["config_errors"]) is too_short
    assert error not in classic_data["launch"]["config_errors"]
    assert "design_window" not in classic_data
    assert "holdout_window" not in classic_data
    if too_short:
        assert "design_window" not in milestone_data
        assert "holdout_window" not in milestone_data
    else:
        assert milestone_data["design_window"] == {"date_from": "2026-01-01", "date_to": "2026-01-14"}
        assert milestone_data["holdout_window"] == {"date_from": "2026-01-15", "date_to": "2026-01-21"}


@pytest.mark.parametrize("payload", [
    BASE,
    {},
    {**BASE, "designer": {"dry_run": True}, "generator_features": {"exploration_progress_v1": True}},
    {**BASE, "designer": {"planner_mode": "separate"}},
    {**BASE, "run_config": {**BASE["run_config"], "date_from": "2026-03-10", "date_to": "2026-01-01"}},
])
def test_milestone_http_admission_parity(payload):
    from fastapi import HTTPException, Request

    async def admission(body, *, screening_milestone, http_request):
        assert screening_milestone
        assert isinstance(http_request, Request)
        assert http_request.method == "POST"
        assert http_request.url.path == "/api/generator/llm/milestones"
        try:
            _, config = routes._build_milestone_request(body, "llm_preflight")
            routes._build_designer_config(body)
            errors = list(config.validate())
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Configuración inválida: {exc}")
        if errors:
            raise HTTPException(status_code=400, detail="; ".join(errors))
        return {"run_id": "test"}

    app = FastAPI()
    app.include_router(routes.router)
    with patch.object(routes, "_milestone_coordinator", object()), \
         patch.object(routes, "_fidelity_gate_ready", return_value=True), \
         patch.object(routes, "_start_llm_run_locked", admission), TestClient(app) as client:
        response = client.post("/api/generator/llm/milestones", json=payload)
    _, errors = normalize_launch_payload(payload)
    assert bool(errors) == (response.status_code != 200)
    if response.status_code == 422:
        assert [e["message"] for e in errors] == [e["msg"] for e in response.json()["detail"]]
    elif response.status_code == 400:
        assert "; ".join(e["message"] for e in errors) == response.json()["detail"]


def test_no_nautilus_import_in_fresh_process():
    command = [sys.executable, "-B", "-c", "import sys; from backend.generator.launch_config import normalize_launch_payload; normalize_launch_payload({'strategy_brief':'scalp'}); assert not any(x == 'backend_nautilus' or x.startswith('backend_nautilus.') for x in sys.modules)"]
    result = subprocess.run(command, capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    assert result.returncode == 0, result.stderr
