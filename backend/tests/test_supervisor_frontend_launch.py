"""Focused process-boundary coverage for the supervisor frontend launch."""

import subprocess
from unittest.mock import Mock

import scripts.supervisor as sup


def test_frontend_launch_detaches_stdin(tmp_path, monkeypatch):
    frontend_dir = tmp_path / "frontend"
    frontend_dir.mkdir()
    logs_dir = tmp_path / "logs"
    popen = Mock(return_value=Mock())

    monkeypatch.setattr(sup, "FRONTEND_DIR", frontend_dir)
    monkeypatch.setattr(sup, "LOGS_DIR", logs_dir)
    monkeypatch.setattr(sup, "FRONTEND_LOG_PATH", logs_dir / "frontend.log")
    monkeypatch.setattr(sup.subprocess, "Popen", popen)
    monkeypatch.setattr(sup, "_frontend_log_handle", None)

    try:
        assert sup._start_frontend() is popen.return_value
        _, kwargs = popen.call_args
        assert kwargs["stdin"] is subprocess.DEVNULL
        assert kwargs["cwd"] == str(frontend_dir)
        assert kwargs["shell"] is True
    finally:
        if sup._frontend_log_handle is not None:
            sup._frontend_log_handle.close()
            sup._frontend_log_handle = None
