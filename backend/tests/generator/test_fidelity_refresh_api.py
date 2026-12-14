"""Portable fidelity preparation through the Generator public API."""
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
import backend.api.generator_routes as gr

@pytest.mark.parametrize("status", ["ready", "running", "failed", "interrupted"])
def test_prepare_returns_fidelity_state_without_launching_replay(status):
    storage = MagicMock()
    storage.get_strategy_by_id = AsyncMock(return_value={"id": 7, "run_id": "r"})
    storage.get_run_config_dict = AsyncMock(return_value={
        "date_from": "2026-01-01", "date_to": "2026-01-02", "min_trades": 1,
    })
    gr.set_generator_components(MagicMock(), storage, ws_manager=None)
    app = FastAPI()
    app.include_router(gr.router)
    with patch.object(gr, "_replay_python", return_value="replay-python"), patch("backend.generator.fidelity_refresh.request_status", return_value={"status": status}) as request, TestClient(app) as client:
        r = client.post("/api/generator/strategies/7/prepare-replay")
        assert r.status_code == 200, r.text
        assert r.json()["status"] == status
        assert request.call_args.args == ("replay-python",)
        assert request.call_args.kwargs == {"start": True}
        request.reset_mock()
        r = client.get("/api/generator/fidelity-gates")
        assert r.status_code == 200 and r.json()["status"] == status
        assert request.call_args.kwargs == {"start": False}

def test_unknown_strategy_never_starts_gates():
    storage = MagicMock()
    storage.get_strategy_by_id = AsyncMock(return_value=None)
    gr.set_generator_components(MagicMock(), storage, ws_manager=None)
    app = FastAPI()
    app.include_router(gr.router)
    with patch("backend.generator.fidelity_refresh.request_status") as request, TestClient(app) as client:
        assert client.post("/api/generator/strategies/7/prepare-replay").status_code == 404
        request.assert_not_called()


def test_refresh_and_preflight_use_replay_interpreter(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from backend_nautilus.api import backtest_routes
    generator = tmp_path / 'generator-python.exe'
    replay = tmp_path / 'replay-python.exe'
    generator.touch()
    replay.touch()
    monkeypatch.setenv('NAUTILUS_VENV_PATH', str(generator))
    monkeypatch.setenv('RTB_NAUTILUS_PYTHON', str(replay))
    with patch.object(gr, '_get_nautilus_venv_python', return_value=str(generator)), \
         patch('backend.generator.fidelity_refresh.request_status', return_value={'status': 'ready'}) as refresh, \
         patch.object(gr.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='{"gate_status":"passed"}')) as checker:
        assert asyncio.run(gr._fidelity_state(start=True))['status'] == 'ready'
        assert gr._fidelity_gate_ready()
    refresh.assert_called_once_with(str(replay), start=True)
    assert checker.call_args.args[0][0] == str(replay)
    assert backtest_routes._resolve_nautilus_python() == str(replay)
