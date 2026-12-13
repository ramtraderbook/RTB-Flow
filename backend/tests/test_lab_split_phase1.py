"""Public route contracts for the first Data/Lab split phase."""

import json
import os
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient

from backend.tests.route_signature import ROUTE_TABLE_PROGRAM, route_signature


FIXTURE = Path(__file__).parent / "fixtures" / "lab_split_route_baseline.json"
LAB_ONLY_ROUTES = [["APIRoute", "/api/campaigns/{campaign_id}/candidates/{candidate_id}/stress-details", ["GET"]]]
LAB_PREFIXES = (
    "/api/cache", "/api/nautilus/backtest", "/api/nautilus/live",
    "/api/nautilus/fleet", "/api/robustness", "/api/campaigns",
    "/ws/nautilus/live",
)


def signature(app):
    return route_signature(app)


def is_lab(route):
    return any(route[1] == prefix or route[1].startswith(prefix + "/")
               for prefix in LAB_PREFIXES)


def subprocess_result(code, **env):
    result = subprocess.run(
        [sys.executable, "-B", "-c", code],
        env={**os.environ, **env}, capture_output=True, text=True, check=True,
    )
    return json.loads(result.stdout.splitlines()[-1])


def test_default_route_signature_matches_baseline(monkeypatch):
    monkeypatch.delenv("RTB_LAB_EXTERNAL", raising=False)
    actual = subprocess_result(
        ROUTE_TABLE_PROGRAM,
        RTB_LAB_EXTERNAL="0",
    )
    assert actual == json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert not any(route in actual for route in LAB_ONLY_ROUTES)


def test_external_lab_removes_only_lab_routes_in_same_order():
    actual = subprocess_result(
        ROUTE_TABLE_PROGRAM,
        RTB_LAB_EXTERNAL="1",
    )
    baseline = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert not any(map(is_lab, actual))
    assert not any(route[1].startswith('/api/generator') for route in actual)
    assert [route for route in actual if route[1] == '/api/analysis' or route[1].startswith('/api/analysis/')] == [
        ['APIRoute', '/api/analysis/snapshot', ['GET']],
    ]
    assert actual == [route for route in baseline if not is_lab(route) and not route[1].startswith('/api/generator') and (not route[1].startswith('/api/analysis') or route[1] == '/api/analysis/snapshot') and route[1] not in ('/api/research/books/build', '/api/research/jobs', '/api/research/jobs/{job_id}', '/api/research/jobs/{job_id}/cancel')]


def test_route_publisher_keeps_included_routes_hidden_from_openapi():
    class Hidden:
        pass

    class Socket:
        pass

    class Late:
        pass

    class Included:
        def effective_route_contexts(self):
            return [
                type("Ctx", (), {
                    "original_route": Hidden(),
                    "path": "/api/hidden",
                    "methods": {"POST"},
                    "starlette_route": None,
                })(),
                type("Ctx", (), {
                    "original_route": Socket(),
                    "path": "",
                    "methods": set(),
                    "starlette_route": type("SocketRoute", (), {"path": "/ws/hidden"})(),
                })(),
            ]

        def effective_low_priority_routes(self):
            return [
                type("Ctx", (), {
                    "original_route": Late(),
                    "path": "/api/late",
                    "methods": {"GET"},
                    "starlette_route": None,
                })()
            ]

        def openapi(self):
            raise AssertionError("route publication must not consult OpenAPI")

    class Top:
        path = "/api/top"
        methods = {"GET"}

    class App:
        routes = [Included(), Top()]

        def openapi(self):
            raise AssertionError("route publication must not consult OpenAPI")

    assert route_signature(App()) == [
        ["Hidden", "/api/hidden", ["POST"]],
        ["Socket", "/ws/hidden", []],
        ["Late", "/api/late", ["GET"]],
        ["Top", "/api/top", ["GET"]],
    ]


def test_lab_routes_and_health(monkeypatch):
    monkeypatch.delenv("RTB_LAB_GENERATOR", raising=False)
    from backend.lab_app import create_lab_app

    app = create_lab_app()
    actual = signature(app)
    baseline = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert [route for route in actual if is_lab(route) and route not in LAB_ONLY_ROUTES] == [route for route in baseline if is_lab(route)]
    assert all(route in actual for route in LAB_ONLY_ROUTES)
    assert ["APIRoute", "/api/lab/health", ["GET"]] in actual
    excluded = ("/api/ws", "/api/generator", "/api/analysis", "/api/price")
    assert not any(route[1].startswith(excluded) for route in actual)
    with TestClient(app) as client:
        response = client.get("/api/lab/health")
    assert response.status_code == 200
    assert response.json() == {"service": "rtb-flow-lab", "status": "ok", "instance": os.environ.get("RTB_LAB_INSTANCE_TOKEN")}


def test_lab_allows_cache_preflight_from_vite_ipv4():
    from backend.lab_app import app

    origin = "http://127.0.0.1:5173"
    with TestClient(app) as client:
        response = client.options(
            "/api/cache/build-nautilus",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin


def test_lab_launcher_binds_only_to_loopback():
    actual = subprocess_result(
        "import json, runpy, uvicorn; "
        "uvicorn.run = lambda app, **kwargs: print(json.dumps([app, kwargs['host'], kwargs['port']])); "
        "runpy.run_module('backend.lab_app', run_name='__main__')",
        BACKEND_HOST="0.0.0.0",
        RTB_LAB_PORT="",
    )
    assert actual == ["backend.lab_app:app", "127.0.0.1", 8001]


def test_importing_lab_does_not_import_data_app():
    assert subprocess_result(
        "import json, sys; import backend.lab_app; print(json.dumps('backend.main' in sys.modules))"
    ) is False
