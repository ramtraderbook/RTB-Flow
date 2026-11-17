"""A refused discard leaves the whole SQLite file byte-identical (proposed by the independent verifier)."""
import asyncio
import hashlib
import json

import pytest

from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database
from scripts import llm_generator as cli


@pytest.mark.parametrize("bound", [None, "0", "-1", "nan", "inf", "bad"])
def test_discard_cost_refusal_preserves_database(tmp_path, capsys, bound):
    path = tmp_path / "generator.db"

    async def seed():
        db = Database(str(path))
        await db.connect()
        try:
            storage = GeneratorStorage(db)
            await storage.initialize()
            await storage.save_llm_run(LLMRunConfig(
                run_id="r", strategy_brief="synthetic", date_from="2026-01-01", date_to="2026-01-03",
                indicator_filters={"modules": ["general"]},
            ))
            config = await storage.get_run_config_dict("r")
            config["designer"] = {"provider": "stub", "features": {"exploration_progress_v1": True}}
            await db._conn.execute("UPDATE generator_runs SET status='interrupted', config_json=? WHERE run_id='r'",
                                   (json.dumps(config),))
            await storage.upsert_llm_iteration_early("r", 1, "backtesting", yaml_content="orphan")
            await db._conn.commit()
        finally:
            await db.close()

    asyncio.run(seed())
    before = hashlib.sha256(path.read_bytes()).digest()
    argv = ["auto-run", "--run-id", "r", "--db", str(path), "--resume", "--discard-unfinished", "-q"]
    if bound is not None:
        argv += ["--unrecorded-cost", bound]
    assert asyncio.run(cli.cmd_auto_run(cli.build_parser().parse_args(argv))) == 1
    output = capsys.readouterr()
    reason = ("unfinished iterations require --unrecorded-cost USD" if bound is None
              else "--unrecorded-cost must be finite and greater than zero")
    assert output.out == ""
    assert output.err == f"[ERROR] auto-run --resume: {reason}\n"
    assert hashlib.sha256(path.read_bytes()).digest() == before
