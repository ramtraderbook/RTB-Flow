"""Provenance failures must not break shutdown or supervisor isolation."""
import json
import logging
from unittest.mock import MagicMock

from backend_nautilus.native import engine_provenance
from scripts import run_live_nautilus as live, trading_supervisor as supervisor


def test_save_state_survives_provenance_failure(monkeypatch, tmp_path, caplog):
    def fail():
        raise RuntimeError("provenance unavailable")

    monkeypatch.setattr(engine_provenance, "engine_provenance", fail)
    target = tmp_path / "state.json"
    with caplog.at_level(logging.WARNING):
        live._save_state(str(target), "example", 1234.56789, {"side": "LONG"})
    state = json.loads(target.read_text(encoding="utf-8"))
    assert state["indicator_engine"] is None
    assert state["strategy"] == "example"
    assert state["capital"] == 1234.5679
    assert state["position"] == {"side": "LONG"}
    assert "provenance unavailable" in caplog.text


def test_supervisor_provenance_failure_uses_crash_path(monkeypatch, tmp_path):
    def fail():
        raise RuntimeError("provenance unavailable")

    monkeypatch.setattr(engine_provenance, "engine_provenance", fail)
    spawn = MagicMock()
    node = supervisor.NodeSupervisor(supervisor.NodeSpec("test", "example", "test"), str(tmp_path), spawn_fn=spawn)
    node.start(10.0)
    spawn.assert_not_called()
    assert node.state == supervisor.NodeState.RESTARTING
    assert node._restart_due_at == 15.0
    assert node._crash_exit_codes == [-1]
