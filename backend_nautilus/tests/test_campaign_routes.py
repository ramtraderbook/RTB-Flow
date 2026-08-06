"""Tests for backend_nautilus/api/campaign_routes.py (Fase 5, tarea 5.2).

Smoke tests using FastAPI TestClient, same shape as
`test_scenarios_routes.py`/`test_wfo_routes.py`: build a bare app with only
this router registered, point the module's `_DB_PATH` at a temp sqlite
file, seed rows directly via `sqlite3`, hit the endpoints.

Run:
    C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
        -m pytest backend_nautilus/tests/test_campaign_routes.py -v
"""

from __future__ import annotations

import json
import sqlite3

import pytest

pytest.importorskip("fastapi")

from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.store import CampaignStore

_IS_FROM, _IS_TO = "2026-01-01", "2026-04-30"
_OOS_FROM, _OOS_TO = "2026-05-01", "2026-05-31"


def _make_test_app():
    from fastapi import FastAPI
    from backend_nautilus.api.campaign_routes import router

    app = FastAPI()
    app.include_router(router)
    return app


@pytest.fixture
def client(tmp_path, monkeypatch):
    import backend_nautilus.api.campaign_routes as campaign_routes_mod

    db_path = str(tmp_path / "campaign.db")
    monkeypatch.setattr(campaign_routes_mod, "_DB_PATH", db_path)

    # Pre-create the schema once so seeding helpers below can INSERT
    # directly without racing `ensure_schema()`'s own idempotent DDL.
    store = CampaignStore(db_path)
    store.ensure_schema()
    store.close()

    from fastapi.testclient import TestClient

    app = _make_test_app()
    with TestClient(app) as c:
        c._db_path = db_path  # stash for the seeding helpers below
        yield c


def _seed_campaign(db_path: str, campaign_id: str) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, "
        "is_from, is_to, oos_from, oos_to) VALUES (?, 0, 'BTCUSDT', '{}', ?, ?, ?, ?)",
        (campaign_id, _IS_FROM, _IS_TO, _OOS_FROM, _OOS_TO),
    )
    con.commit()
    con.close()


def _seed_candidate_at(db_path: str, campaign_id: str, candidate_id: str, state: str) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaign_candidates (candidate_id, campaign_id, state, "
        "created_at_ms, updated_at_ms) VALUES (?, ?, ?, 0, 0)",
        (candidate_id, campaign_id, state),
    )
    con.commit()
    con.close()


def _insert_gate_result(
    db_path: str, *, campaign_id: str, candidate_id: str, gate_id: str,
    verdict: str, details: dict,
) -> int:
    con = sqlite3.connect(db_path)
    cur = con.execute(
        "INSERT INTO campaign_gate_results (campaign_id, candidate_id, gate_id, "
        "verdict, artifact_path, artifact_sha256, details_json, produced_at_ms) "
        "VALUES (?, ?, ?, ?, NULL, NULL, ?, 0)",
        (campaign_id, candidate_id, gate_id, verdict, json.dumps(details)),
    )
    con.commit()
    gate_result_id = cur.lastrowid
    con.close()
    return gate_result_id


def _insert_transition(
    db_path: str, *, campaign_id: str, candidate_id: str, from_state: str,
    to_state: str, gate_result_id: int | None = None,
) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaign_transitions (campaign_id, candidate_id, from_state, "
        "to_state, ts_ms, actor, reason, gate_result_id) "
        "VALUES (?, ?, ?, ?, 0, 'test', NULL, ?)",
        (campaign_id, candidate_id, from_state, to_state, gate_result_id),
    )
    con.commit()
    con.close()


# ---------------------------------------------------------------------
# GET /api/campaigns
# ---------------------------------------------------------------------


def test_list_campaigns_empty(client):
    resp = client.get("/api/campaigns")
    assert resp.status_code == 200
    assert resp.json() == []


def test_list_campaigns_returns_seeded(client):
    _seed_campaign(client._db_path, "camp1")
    resp = client.get("/api/campaigns")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body) == 1
    assert body[0]["campaign_id"] == "camp1"
    assert body[0]["is_from"] == _IS_FROM
    # Finding A, judgment day round de fix (BLOCKER/CRITICAL): este listado
    # de solo-lectura NUNCA expone las fechas OOS reservadas -- ni siquiera
    # las claves estan presentes (spec `campaign-oos-onelook`, "No accessor
    # can return the dates without a trace").
    assert "oos_from" not in body[0]
    assert "oos_to" not in body[0]


# ---------------------------------------------------------------------
# GET /api/campaigns/{campaign_id}/candidates
# ---------------------------------------------------------------------


def test_list_candidates_404_unknown_campaign(client):
    resp = client.get("/api/campaigns/ghost/candidates")
    assert resp.status_code == 404


def test_list_candidates_returns_seeded(client):
    _seed_campaign(client._db_path, "camp1")
    _seed_candidate_at(client._db_path, "camp1", "cand1", CampaignState.MINTED.value)
    resp = client.get("/api/campaigns/camp1/candidates")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body) == 1
    assert body[0]["candidate_id"] == "cand1"
    assert body[0]["state"] == "MINTED"


# ---------------------------------------------------------------------
# GET .../transitions
# ---------------------------------------------------------------------


def test_transitions_404_unknown_candidate(client):
    _seed_campaign(client._db_path, "camp1")
    resp = client.get("/api/campaigns/camp1/candidates/ghost/transitions")
    assert resp.status_code == 404


def test_transitions_returns_rows(client):
    _seed_campaign(client._db_path, "camp1")
    _seed_candidate_at(client._db_path, "camp1", "cand1", CampaignState.CRIBADO_PASSED.value)
    gate_result_id = _insert_gate_result(
        client._db_path, campaign_id="camp1", candidate_id="cand1", gate_id="cribado",
        verdict="PASS", details={"result_class": "SCREENING", "signals_present": True},
    )
    _insert_transition(
        client._db_path, campaign_id="camp1", candidate_id="cand1",
        from_state="MINTED", to_state="CRIBADO_PASSED", gate_result_id=gate_result_id,
    )
    resp = client.get("/api/campaigns/camp1/candidates/cand1/transitions")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body) == 1
    assert body[0]["from_state"] == "MINTED"
    assert body[0]["to_state"] == "CRIBADO_PASSED"
    assert body[0]["gate_result_id"] == gate_result_id


# ---------------------------------------------------------------------
# GET .../report
# ---------------------------------------------------------------------


def test_report_404_unknown_campaign(client):
    resp = client.get("/api/campaigns/ghost/candidates/cand1/report")
    assert resp.status_code == 404


def test_report_200_with_absent_stages(client):
    _seed_campaign(client._db_path, "camp1")
    _seed_candidate_at(client._db_path, "camp1", "cand1", CampaignState.MINTED.value)
    resp = client.get("/api/campaigns/camp1/candidates/cand1/report")
    assert resp.status_code == 200
    body = resp.json()
    assert body["campaign_id"] == "camp1"
    assert body["candidate_id"] == "cand1"
    assert body["current_state"] == "MINTED"
    assert len(body["stages"]) > 0
    assert all(stage["present"] is False for stage in body["stages"])


def test_report_409_on_integrity_mismatch(client):
    _seed_campaign(client._db_path, "camp1")
    _seed_candidate_at(client._db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result(
        client._db_path, campaign_id="camp1", candidate_id="cand1", gate_id="cribado",
        verdict="PASS", details={"result_class": "EXPERIMENTAL", "signals_present": False},
    )
    resp = client.get("/api/campaigns/camp1/candidates/cand1/report")
    assert resp.status_code == 409


# ---------------------------------------------------------------------
# GET .../run-report
# ---------------------------------------------------------------------


def test_run_report_404_unknown_candidate(client):
    _seed_campaign(client._db_path, "camp1")
    resp = client.get("/api/campaigns/camp1/candidates/ghost/run-report")
    assert resp.status_code == 404


def _insert_gate_result_raw_details(
    db_path: str, *, campaign_id: str, candidate_id: str, gate_id: str,
    verdict: str, raw_details_json: str,
) -> int:
    """Como `_insert_gate_result`, pero sin pasar por `json.dumps` -- unico
    camino para sembrar un `details_json` que ni siquiera parsea como JSON
    (Finding B, judgment day round de fix -- CRITICAL)."""
    con = sqlite3.connect(db_path)
    cur = con.execute(
        "INSERT INTO campaign_gate_results (campaign_id, candidate_id, gate_id, "
        "verdict, artifact_path, artifact_sha256, details_json, produced_at_ms) "
        "VALUES (?, ?, ?, ?, NULL, NULL, ?, 0)",
        (campaign_id, candidate_id, gate_id, verdict, raw_details_json),
    )
    con.commit()
    gate_result_id = cur.lastrowid
    con.close()
    return gate_result_id


def test_report_409_on_corrupt_details_json_never_500(client):
    """Finding B, judgment day round de fix (CRITICAL): a raw
    `json.JSONDecodeError` must never escape as an unhandled HTTP 500 --
    corrupt `details_json` maps to the same 409 refusal as any other
    integrity failure."""
    _seed_campaign(client._db_path, "camp1")
    _seed_candidate_at(client._db_path, "camp1", "cand1", CampaignState.MINTED.value)
    _insert_gate_result_raw_details(
        client._db_path, campaign_id="camp1", candidate_id="cand1", gate_id="cribado",
        verdict="PASS", raw_details_json="{not valid json",
    )
    resp = client.get("/api/campaigns/camp1/candidates/cand1/report")
    assert resp.status_code == 409


def test_run_report_409_on_corrupt_smoke_details_json_never_500(client):
    _seed_campaign(client._db_path, "camp1")
    _seed_candidate_at(client._db_path, "camp1", "cand1", CampaignState.SMOKE_PASSED.value)
    _insert_gate_result_raw_details(
        client._db_path, campaign_id="camp1", candidate_id="cand1", gate_id="smoke",
        verdict="PASS", raw_details_json="{not valid json",
    )
    resp = client.get("/api/campaigns/camp1/candidates/cand1/run-report")
    assert resp.status_code == 409


def test_run_report_200_carries_not_modeled_literal(client):
    _seed_campaign(client._db_path, "camp1")
    _seed_candidate_at(client._db_path, "camp1", "cand1", CampaignState.MINTED.value)
    resp = client.get("/api/campaigns/camp1/candidates/cand1/run-report")
    assert resp.status_code == 200
    body = resp.json()
    assert body["unsatisfiable_risk_skips"] == "not_modeled"
    assert body["is_from"] == _IS_FROM
    # Finding A, judgment day round de fix (BLOCKER/CRITICAL): el run-report
    # sirve el ESTADO de la ventana OOS, nunca las fechas -- ningun reveal
    # fue registrado para esta campana todavia, asi que el estado es
    # "reserved".
    assert body["oos_status"] == "reserved"
    assert "oos_from" not in body
    assert "oos_to" not in body
    assert body["in_sample_metrics"] is None


# ---------------------------------------------------------------------
# 503 -- schema ausente o parcialmente migrado (Finding G round 1 +
# Finding D round 2, WARNING). ZERO cobertura de este path antes del round
# 2 -- ambos escenarios probados aca: "no such table" (schema nunca
# inicializado) y "no such column" (`approved_params_sha256` es un target
# ADITIVO de `_reconcile_columns`, NUNCA parte del `CREATE TABLE` -- una DB
# con las tablas creadas pero sin reconciliar levanta "no such column" en
# vez de "no such table", y antes de este round eso escapaba como 500).
# ---------------------------------------------------------------------


def test_list_campaigns_503_when_schema_never_initialized(tmp_path, monkeypatch):
    """Fila cruda: un archivo sqlite existente pero SIN ninguna tabla de
    campana creada -- "no such table"."""
    import backend_nautilus.api.campaign_routes as campaign_routes_mod

    db_path = str(tmp_path / "empty.db")
    con = sqlite3.connect(db_path)
    con.close()  # crea el archivo, cero tablas
    monkeypatch.setattr(campaign_routes_mod, "_DB_PATH", db_path)

    from fastapi.testclient import TestClient

    app = _make_test_app()
    with TestClient(app) as c:
        resp = c.get("/api/campaigns")
    assert resp.status_code == 503
    assert "not initialized" in resp.json()["detail"] or "not fully migrated" in resp.json()["detail"]


def test_report_503_when_db_partially_migrated_missing_added_column(tmp_path, monkeypatch):
    """Finding D, judgment day round 2 de fix (WARNING): tablas CREADAS
    (via el DDL base) pero `_reconcile_columns` NUNCA corrido -- la columna
    aditiva `approved_params_sha256` no existe todavia.
    `get_candidate_full` (que `reporting.build_run_report`/
    `_guard_identity_read_only` SIEMPRE proyectan) levanta "no such column"
    -- antes de este fix, escapaba como 500 crudo en vez del 503 limpio."""
    import backend_nautilus.api.campaign_routes as campaign_routes_mod
    from backend_nautilus.campaign.schema import CAMPAIGN_TABLES_DDL

    db_path = str(tmp_path / "partial.db")
    con = sqlite3.connect(db_path)
    for ddl in CAMPAIGN_TABLES_DDL:
        con.execute(ddl)  # DDL base SOLAMENTE -- nunca _reconcile_columns
    con.execute(
        "INSERT INTO campaigns (campaign_id, created_at_ms, symbol, brief_json, "
        "is_from, is_to, oos_from, oos_to) VALUES (?, 0, 'BTCUSDT', '{}', ?, ?, ?, ?)",
        ("camp1", _IS_FROM, _IS_TO, _OOS_FROM, _OOS_TO),
    )
    con.execute(
        "INSERT INTO campaign_candidates (candidate_id, campaign_id, state, "
        "created_at_ms, updated_at_ms) VALUES (?, ?, ?, 0, 0)",
        ("cand1", "camp1", CampaignState.MINTED.value),
    )
    con.commit()
    con.close()
    monkeypatch.setattr(campaign_routes_mod, "_DB_PATH", db_path)

    from fastapi.testclient import TestClient

    app = _make_test_app()
    with TestClient(app) as c:
        report_resp = c.get("/api/campaigns/camp1/candidates/cand1/report")
        run_report_resp = c.get("/api/campaigns/camp1/candidates/cand1/run-report")
    assert report_resp.status_code == 503
    assert run_report_resp.status_code == 503
