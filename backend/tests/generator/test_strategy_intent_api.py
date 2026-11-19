from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database
from backend.tests.generator.strategy_intent_test_helpers import request_payload


def _noop_task(coro, *args, **kwargs):
    coro.close()
    return MagicMock()


def route_client(storage_mock):
    import backend.api.generator_routes as routes

    if isinstance(storage_mock, MagicMock):
        storage_mock.get_recoverable_classic_runs = AsyncMock(return_value=[])
        storage_mock.get_running_batch_run = AsyncMock(return_value=None)
        storage_mock.record_worker_launch = AsyncMock()

    routes._current_run_id = None
    routes._current_process = None
    routes._current_task = None
    routes._storage = storage_mock
    routes._ws_manager = None
    engine = MagicMock()
    engine._indicator_registry = MagicMock()
    engine.data_dir = "data"
    routes._engine = engine
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app, raise_server_exceptions=False), routes


@pytest.fixture(autouse=True)
def _isolate_worker_logs(monkeypatch, tmp_path):
    monkeypatch.setenv("RTB_LLM_LOGS_ROOT", str(tmp_path))


@pytest_asyncio.fixture
async def real_storage(tmp_path):
    db = Database(str(tmp_path / "api-intent.db"))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    yield storage
    await db.close()


def test_staged_persists_ambiguities_without_spawn():
    storage = MagicMock()
    storage.find_idempotent_request = AsyncMock(return_value=None)
    storage.admit_request_aware_llm_run = AsyncMock(
        side_effect=lambda run, intent, runtime: (run.run_id, intent.request_id, True)
    )
    storage.get_llm_run_config = AsyncMock()
    client, routes = route_client(storage)
    request = request_payload(
        mode="staged", ambiguities=["Whether depth data is required"]
    )
    with patch.object(routes, "build_allowed_catalog_from_registry", return_value={"general": []}), \
         patch.object(routes.subprocess, "Popen") as popen:
        response = client.post("/api/generator/llm/runs", json={"strategy_request": request})
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "staged"
    persisted_intent = storage.admit_request_aware_llm_run.call_args.args[1]
    assert persisted_intent.ambiguities == ("Whether depth data is required",)
    popen.assert_not_called()


@pytest.mark.parametrize("reserved_status", ["staged", "error"])
def test_staged_retry_preflights_before_status_transition_and_remains_retryable(
    real_storage,
    reserved_status,
):
    client, routes = route_client(real_storage)
    process = MagicMock(pid=1234)
    process.poll.return_value = None
    preflight_failure = HTTPException(
        status_code=400,
        detail={"error": "NAUTILUS_CACHE_COVERAGE_INCOMPLETE"},
    )
    with patch.object(routes, "_get_nautilus_venv_python", return_value="python"), \
         patch.object(
             routes,
             "_ensure_nautilus_cache_coverage_or_400",
             side_effect=[preflight_failure, None],
         ) as preflight, \
         patch.object(routes, "build_allowed_catalog_from_registry", return_value={"general": []}), \
         patch.object(routes.os, "makedirs"), \
         patch("builtins.open", MagicMock()), \
         patch.object(routes.subprocess, "Popen", return_value=process) as popen, \
         patch.object(routes.asyncio, "create_task", side_effect=_noop_task):
        payload = {"strategy_request": request_payload(mode="staged", ambiguities=[])}
        staged = client.post("/api/generator/llm/runs", json=payload)
        if reserved_status == "error":
            asyncio.run(real_storage.mark_run_error(staged.json()["run_id"], "prior launch failure"))
        rejected = client.post("/api/generator/llm/runs", json=payload)
        persisted_after_rejection = asyncio.run(
            real_storage.get_llm_run_config(staged.json()["run_id"])
        )
        resumed = client.post("/api/generator/llm/runs", json=payload)
    assert staged.json()["status"] == "staged"
    assert rejected.status_code == 400, rejected.text
    assert rejected.json()["detail"]["error"] == "NAUTILUS_CACHE_COVERAGE_INCOMPLETE"
    assert persisted_after_rejection.status == reserved_status
    assert resumed.json()["status"] == "started"
    assert resumed.json()["run_id"] == staged.json()["run_id"]
    popen.assert_called_once()
    assert preflight.call_count == 2


def test_automatic_admission_precedes_spawn_and_retry_does_not_respawn():
    storage = MagicMock()
    storage.find_idempotent_request = AsyncMock(return_value=None)
    order = []

    async def admit(run, intent, runtime):
        if storage.find_idempotent_request.return_value is not None:
            prior = storage.find_idempotent_request.return_value
            return prior[0], prior[1], False
        order.append("persist")
        storage.find_idempotent_request.return_value = (run.run_id, intent.request_id)
        return run.run_id, intent.request_id, True

    storage.admit_request_aware_llm_run = AsyncMock(side_effect=admit)
    storage.get_llm_run_config = AsyncMock(
        return_value=MagicMock(status="in_progress")
    )
    client, routes = route_client(storage)
    process = MagicMock(pid=1234)
    process.poll.return_value = None

    def spawn(*args, **kwargs):
        order.append("spawn")
        return process

    with patch.object(routes, "_get_nautilus_venv_python", return_value="python"), \
         patch.object(routes, "_ensure_nautilus_cache_coverage_or_400"), \
         patch.object(routes, "build_allowed_catalog_from_registry", return_value={"general": []}), \
         patch.object(routes.os, "makedirs"), \
         patch("builtins.open", MagicMock(return_value=MagicMock())), \
         patch.object(routes.subprocess, "Popen", side_effect=spawn) as popen, \
         patch.object(routes.asyncio, "create_task", side_effect=_noop_task):
        first = client.post(
            "/api/generator/llm/runs", json={"strategy_request": request_payload()}
        )
        second = client.post(
            "/api/generator/llm/runs", json={"strategy_request": request_payload()}
        )
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert order == ["persist", "spawn"]
    assert second.json()["idempotent_replay"] is True
    popen.assert_called_once()


def test_automatic_ambiguities_fail_closed_before_admission():
    storage = MagicMock()
    storage.find_idempotent_request = AsyncMock(return_value=None)
    storage.admit_request_aware_llm_run = AsyncMock()
    client, _ = route_client(storage)
    response = client.post(
        "/api/generator/llm/runs",
        json={"strategy_request": request_payload(ambiguities=["Unknown trigger"])},
    )
    assert response.status_code == 409
    storage.admit_request_aware_llm_run.assert_not_called()


@pytest.mark.asyncio
async def test_launch_failure_marks_admitted_request_run_terminal(real_storage):
    import backend.api.generator_routes as routes

    routes._current_run_id = None
    routes._current_process = None
    routes._current_task = None
    routes._storage = real_storage
    routes._ws_manager = None
    engine = MagicMock()
    engine._indicator_registry = MagicMock()
    engine.data_dir = "data"
    routes._engine = engine
    body = routes.LLMRunBody.model_validate_json(
        json.dumps({"strategy_request": request_payload()})
    )
    with patch.object(routes, "_get_nautilus_venv_python", return_value="python"), \
         patch.object(routes, "_ensure_nautilus_cache_coverage_or_400"), \
         patch.object(routes, "build_allowed_catalog_from_registry", return_value={"general": []}), \
         patch.object(routes.os, "makedirs"), \
         patch("builtins.open", MagicMock(return_value=MagicMock())), \
         patch.object(routes.subprocess, "Popen", side_effect=OSError("spawn denied")):
        with pytest.raises(HTTPException) as raised:
            await routes.start_llm_run(body)
    assert raised.value.status_code == 500
    conn = real_storage._db._conn
    assert conn is not None
    async with conn.execute(
        "SELECT status, error_message FROM generator_runs"
    ) as cursor:
        row = await cursor.fetchone()
    assert row[0] == "error"
    assert "spawn denied" in row[1]


@pytest.mark.asyncio
async def test_launch_failure_is_retryable_without_new_run(real_storage):
    client, routes = route_client(real_storage)
    process = MagicMock(pid=1234)
    process.poll.return_value = None
    common = [
        patch.object(routes, "_get_nautilus_venv_python", return_value="python"),
        patch.object(routes, "_ensure_nautilus_cache_coverage_or_400"),
        patch.object(routes, "build_allowed_catalog_from_registry", return_value={"general": []}),
        patch.object(routes.os, "makedirs"), patch("builtins.open", MagicMock()),
        patch.object(routes.asyncio, "create_task", side_effect=_noop_task),
    ]
    for item in common:
        item.start()
    try:
        with patch.object(routes.subprocess, "Popen", side_effect=OSError("denied")):
            first = client.post("/api/generator/llm/runs", json={"strategy_request": request_payload()})
        with patch.object(routes.subprocess, "Popen", return_value=process):
            second = client.post("/api/generator/llm/runs", json={"strategy_request": request_payload()})
    finally:
        for item in reversed(common):
            item.stop()
    assert first.status_code == 500
    assert second.status_code == 200
    conn = real_storage._db._conn
    assert conn is not None
    async with conn.execute("SELECT run_id, status FROM generator_runs") as cursor:
        rows = await cursor.fetchall()
    assert rows == [(second.json()["run_id"], "in_progress")]
