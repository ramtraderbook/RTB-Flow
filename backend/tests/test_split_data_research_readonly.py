"""Data's split research surface and database startup contract."""
import asyncio
import json
from unittest.mock import Mock
import os
from pathlib import Path
import subprocess
import sys

import pytest


BASELINE = Path(__file__).parent / "fixtures" / "lab_split_route_baseline.json"
READ_ONLY = {
    ("/api/research/studies", "GET"),
    ("/api/research/books", "GET"),
    ("/api/research/books/latest", "GET"),
    ("/api/research/books/{book_id}", "GET"),
    ("/api/research/cells/{study_id}/{cell_key}", "GET"),
    ("/api/research/live/context", "GET"),
    ("/api/research/live/scenarios", "GET"),
}


def routes_for_mode(mode):
    code = ("import json; from backend.main import app; "
            "print(json.dumps([[type(r).__name__, r.path, sorted(getattr(r, 'methods', None) or [])] for r in app.routes]))")
    env = {**os.environ, "RTB_LAB_EXTERNAL": mode, "RTB_DATA_RESEARCH_INPUTS": "0", "RTB_DATA_AI_INPUTS": "0"}
    result = subprocess.run([sys.executable, "-B", "-c", code], env=env,
                            capture_output=True, text=True, check=True)
    return json.loads(result.stdout.splitlines()[-1])


def test_split_research_routes_are_exactly_read_only():
    routes = routes_for_mode("1")
    actual = {(path, method) for _, path, methods in routes
              if path.startswith("/api/research/") for method in methods}
    assert actual == READ_ONLY
    assert {("/api/research/books/latest", "GET"),
            ("/api/research/books/{book_id}", "GET"),
            ("/api/research/live/scenarios", "GET")} <= actual


def test_default_route_table_unchanged():
    assert routes_for_mode("0") == json.loads(BASELINE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("mode", ["1", "0"])
def test_database_startup_logs_only_in_split_mode(mode, monkeypatch, tmp_path):
    import backend.main as main

    db_path = str(tmp_path / "rtbflow.db")
    seen = []
    class StopStartup(Exception):
        pass
    class FakeDatabase:
        def __init__(self, path):
            seen.append(path)
        async def connect(self):
            raise StopStartup

    monkeypatch.setenv("RTB_LAB_EXTERNAL", mode)
    monkeypatch.setattr(main, "resolve_data_db_path", lambda: db_path)
    monkeypatch.setattr(main, "Database", FakeDatabase)
    monkeypatch.setattr(main, "configure_noisy_loggers", lambda: None)
    info = Mock()
    monkeypatch.setattr(main.logger, "info", info)
    async def start():
        async with main.lifespan(main.app):
            pass
    with pytest.raises(StopStartup):
        asyncio.run(start())
    assert seen == [db_path]
    messages = [call for call in info.call_args_list if db_path in call.args]
    assert len(messages) == (1 if mode == "1" else 0)
