"""Fresh API forwards and validates the optional signal window boundary."""
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend_nautilus.api import backtest_routes as routes


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        yield client


def launch(client, tmp_path, **extra):
    body = {"strategy": "momentum_long", "date_from": "2026-03-10", "date_to": "2026-03-12", **extra}
    proc = MagicMock(pid=31337)
    proc.poll.return_value = None
    with (patch.object(routes, "_strategy_exists", return_value=True),
          patch.object(routes, "_check_data_available", return_value=["2026-03-10"]),
          patch.object(routes, "_RESULTS_DIR", tmp_path),
          patch.object(routes, "_LOGS_DIR", tmp_path),
          patch("subprocess.Popen", return_value=proc) as popen):
        response = client.post("/api/nautilus/backtest/run", json=body)
    return response, popen.call_args.args[0] if popen.called else None


def test_signal_start_forwarded(client, tmp_path):
    response, cmd = launch(client, tmp_path, signal_start="2026-03-12")
    assert response.status_code == 200
    assert cmd[cmd.index("--signal-start") + 1] == "2026-03-12"


def test_null_preserves_omitted_argv(client, tmp_path):
    with patch.object(routes.uuid, "uuid4", return_value=MagicMock(hex="fixed")):
        first, omitted = launch(client, tmp_path)
        second, explicit = launch(client, tmp_path, signal_start=None)
    assert first.status_code == second.status_code == 200
    assert omitted == explicit
    assert "--signal-start" not in omitted


@pytest.mark.parametrize("value", ["2026-03-10", "2026-03-09", "2026-03-13", "2026-02-30", "2026-3-11", ""])
def test_invalid_signal_start_rejected_before_spawn(client, tmp_path, value):
    response, cmd = launch(client, tmp_path, signal_start=value)
    assert response.status_code == 422
    assert cmd is None
