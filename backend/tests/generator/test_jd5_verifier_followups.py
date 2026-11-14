"""S7: cross-run lookup only reads rows of runs with the same evaluation context."""
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import patch

import aiosqlite
import pytest

import backend.generator.screening_priority as priority
from backend.generator.storage import GeneratorStorage


@pytest.mark.asyncio
async def test_s7_incompatible_history_does_not_require_yaml_scan(tmp_path):
    path = tmp_path / "lookup.db"
    async with aiosqlite.connect(path) as conn:
        await conn.executescript("""
            CREATE TABLE generator_runs(run_id TEXT, config_json TEXT);
            CREATE TABLE generator_strategies(
                id INTEGER, run_id TEXT, yaml_content TEXT, iteration_number INTEGER);
            CREATE TABLE llm_iterations(run_id TEXT, iteration INTEGER, outcome TEXT);
        """)
        config = {"date_from": "2026-01-01", "date_to": "2026-01-03",
                  "initial_capital": 1000, "leverage": 1, "fitness_targets": {}}
        await conn.executemany("INSERT INTO generator_runs VALUES (?, ?)", [
            ("current", json.dumps(config)),
            ("other", json.dumps({**config, "date_to": "2026-01-04"})),
            ("same", json.dumps(config)),
        ])
        texts = [f"name: other{i}\ndirection: LONG\n" for i in range(20)]
        await conn.executemany("INSERT INTO generator_strategies VALUES (?, ?, ?, NULL)",
                               [(i, "other", t) for i, t in enumerate(texts, 1)])
        same_text = "name: same\ndirection: SHORT\n"
        await conn.execute("INSERT INTO generator_strategies VALUES (99, 'same', ?, NULL)", (same_text,))
        await conn.commit()
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        storage = GeneratorStorage(SimpleNamespace(_conn=conn))
        real = priority.thesis_fingerprint
        calls = []

        def traced(text):
            calls.append(text)
            return real(text)

        with patch.object(priority, "thesis_fingerprint", side_effect=traced):
            result = await storage.find_cross_run_match("current", "name: probe\ndirection: SHORT\n")
        assert result == {"kind": "same_thesis", "run_id": "same", "strategy_id": 99}
        assert hashlib.sha256(path.read_bytes()).hexdigest() == before
        assert not set(texts).intersection(calls)
