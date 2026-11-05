"""Estados explícitos sin cambiar códigos HTTP ni ejecutar controles reales."""
import io
import json
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

import backend.api.routes as routes
from scripts import depth_recorder_cli as cli
from scripts import supervisor_healthcheck as healthcheck

HF = "/recorder/depth-hf/status"
L2 = "/recorder/depth-l2-raw/status"
DETAIL = "DepthHFRecorder no inicializado"
ABSENT = {"status": "not_initialized", "running": False}


@pytest.mark.parametrize("state", [None, SimpleNamespace(depth_hf_recorder=None, depth_l2_raw_recorder=None)])
def test_http_absence_keeps_legacy_codes_and_adds_explicit_hf_state(monkeypatch, state):
    monkeypatch.setattr(routes, "_app_state", state)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        hf, l2 = client.get("/api" + HF), client.get("/api" + L2)
    assert hf.status_code == 503
    assert hf.json() == {"detail": DETAIL, **ABSENT}
    assert l2.status_code == 200
    assert l2.json() == ABSENT


@pytest.fixture(autouse=True)
def deny_control_calls(monkeypatch):
    def denied(*args, **kwargs):
        pytest.fail("No real POST/DELETE is allowed in status contract tests")
    monkeypatch.setattr(requests, "post", denied)
    monkeypatch.setattr(requests, "delete", denied)


def test_initialized_status_payloads_remain_unchanged(monkeypatch):
    status = {"running": False, "status": "stop_failed", "dirty_buffer": True,
              "writer_lock": True, "pending_buffer_count": 3}
    calls = []

    def get_status():
        calls.append("get")
        return dict(status)

    recorder = SimpleNamespace(get_status=get_status)
    monkeypatch.setattr(routes, "_app_state", SimpleNamespace(
        depth_hf_recorder=recorder, depth_l2_raw_recorder=recorder))
    app = FastAPI(); app.include_router(routes.router)
    with TestClient(app) as client:
        responses = [client.get("/api" + path) for path in (HF, L2)]
    assert all(r.status_code == 200 and r.json() == status for r in responses)
    assert calls == ["get", "get"]
    assert status["pending_buffer_count"] == 3


@pytest.mark.parametrize("body", [{"detail": DETAIL}, {"detail": DETAIL, **ABSENT}])
def test_cli_absence_is_explicit_but_preserves_failure_exit(monkeypatch, capsys, body):
    response = requests.Response()
    response.status_code = 503
    response.url = "http://isolated/api" + HF
    response._content = json.dumps(body).encode()
    monkeypatch.setattr(cli.requests, "get", lambda *a, **k: response)
    with pytest.raises(SystemExit) as error:
        cli.cmd_status()
    assert error.value.code == 1
    output = capsys.readouterr()
    assert output.out == "Estado: NO INICIALIZADO (DepthHFRecorder)\n"
    assert output.err == ""


def test_cli_generic_failure_remains_error(monkeypatch, capsys):
    response = requests.Response()
    response.status_code = 503
    response.url = "http://isolated/api" + HF
    response.reason = "Service Unavailable"
    response._content = b'{"detail":"temporary overload"}'
    monkeypatch.setattr(cli.requests, "get", lambda *a, **k: response)
    with pytest.raises(SystemExit) as error:
        cli.cmd_status()
    assert error.value.code == 1
    output = capsys.readouterr()
    assert output.out == "Error: 503 Server Error: Service Unavailable for url: http://isolated/api" + HF + "\n"
    assert output.err == ""


@pytest.mark.parametrize("path,body,expected", [(HF, {"detail": DETAIL}, ABSENT),
    (HF, {"detail": "temporary overload"}, None),
    (L2, {"detail": "DepthL2RawRecorder no inicializado"}, ABSENT),
    (L2, {"detail": DETAIL}, None),
    ("/scheduler/stats", {"detail": DETAIL}, None)])
def test_healthcheck_keeps_http_error_and_labels_only_explicit_absence(monkeypatch, path, body, expected):
    raw = json.dumps(body)

    def unavailable(*args, **kwargs):
        raise HTTPError("http://isolated", 503, "unavailable", {}, io.BytesIO(raw.encode()))

    monkeypatch.setattr(healthcheck.urllib.request, "urlopen", unavailable)
    response, error = healthcheck.http_get_json(path)
    assert response["http"] == 503
    assert response["body"] == raw
    assert response.get("data") == expected
    assert error == "HTTP 503"
