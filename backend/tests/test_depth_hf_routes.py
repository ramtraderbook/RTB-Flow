"""Tests de honestidad de /recorder/depth-hf/start — fix C1 (JD round 1).

C1: la ruta HF asignaba `started = await hf.start()` y lo IGNORABA — devolvía
HTTP 200 "started" aunque start() retornara False (writer_lock ocupado /
liveness indeterminada). El supervisor trata 200 como éxito y loguea
"HFRecorder: iniciado exitosamente", así que el retry 3x/5s nunca dispara:
una sonda indeterminada persistente ⇒ HF no graba NADA, indefinidamente, con
logs verdes. Espejo del fix D2 que la ruta L2 ya tenía
(test_depth_l2_raw_routes.py::test_start_writer_lock_busy_is_not_409).

Mismo patrón que test_depth_l2_raw_routes.py: FastAPI mínima con el router
montado y un `_app_state` fake con dobles AsyncMock — sin disco.
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.api.routes as routes_mod
from backend.api.routes import router


@pytest.fixture()
def app():
    _app = FastAPI()
    _app.include_router(router)
    return _app


@pytest.fixture()
def client(app):
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def reset_app_state():
    yield
    routes_mod.set_app_state(None)


def _set_fake_state(recorder) -> None:
    routes_mod.set_app_state(SimpleNamespace(depth_hf_recorder=recorder, symbol="btcusdt"))


def test_start_already_running_returns_409(client):
    """Caso idempotente real: ya corriendo -> 409, start() no se llama."""
    recorder = MagicMock()
    recorder._running = True
    recorder._recording_since = None
    recorder.start = AsyncMock()
    _set_fake_state(recorder)

    resp = client.post("/api/recorder/depth-hf/start")

    assert resp.status_code == 409
    recorder.start.assert_not_called()


def test_start_success_returns_200_started(client):
    """Control: happy path (start() -> True) devuelve 200 'started'."""
    recorder = MagicMock()
    recorder._running = False
    recorder.start = AsyncMock(return_value=True)
    _set_fake_state(recorder)

    resp = client.post("/api/recorder/depth-hf/start")

    assert resp.status_code == 200
    assert resp.json()["status"] == "started"


def test_start_lost_concurrent_race_returns_409_not_500(client):
    """W5 (JD round 2): doble-POST concurrente — ambos requests pasan el guard
    `_running` (hay awaits dentro de start() en el path marker-exists), el
    perdedor recibe False del guard interno de start() MIENTRAS el recorder
    SÍ está grabando. Eso es 'ya activo' (409), no 'no se pudo adquirir'
    (500): un 500 acá es un incidente falso para el operador."""
    recorder = MagicMock()
    recorder._running = False
    recorder._recording_since = None

    async def losing_start():
        # El otro request ganó durante el await: al retornar, el recorder
        # ESTÁ corriendo aunque este start() haya devuelto False.
        recorder._running = True
        return False

    recorder.start = AsyncMock(side_effect=losing_start)
    _set_fake_state(recorder)

    resp = client.post("/api/recorder/depth-hf/start")

    assert resp.status_code == 409, (
        "perder la carrera de un doble-POST no es una falla de adquisición: "
        "el recorder está grabando — debe ser 409, no 500"
    )


def test_start_writer_lock_busy_is_500_not_silent_200(client):
    """C1: start() -> False (writer_lock ocupado / liveness indeterminada) NO
    puede devolver 200 'started' — el supervisor lo tomaría como éxito y el
    HF quedaría sin grabar indefinidamente con logs verdes. Debe ser 500
    (mismo contrato que el D2 fix de la ruta L2)."""
    recorder = MagicMock()
    recorder._running = False
    recorder.start = AsyncMock(return_value=False)
    _set_fake_state(recorder)

    resp = client.post("/api/recorder/depth-hf/start")

    recorder.start.assert_awaited_once()
    assert resp.status_code != 200, "un start fallido no puede reportarse 'started'"
    assert resp.status_code != 409, "no es el caso benigno 'ya activo'"
    assert resp.status_code == 500
