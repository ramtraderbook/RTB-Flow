"""Regressions proposed by the independent verifier (mwl4yj1i-3g-1zmr): real CAS race, persisted binding via API, charged discard budget."""
import pytest


@pytest.fixture(autouse=True)
def _synthetic_settings(monkeypatch):
    # Importing the engine builds Settings; test-only values scoped to each test.
    monkeypatch.setenv("BINANCE_API_KEY", "test-only")
    monkeypatch.setenv("BINANCE_API_SECRET", "test-only")

import asyncio
import hashlib
import json
from unittest.mock import MagicMock

import httpx
import yaml
from fastapi import FastAPI

from backend.api import generator_routes
from backend.generator.features import GeneratorFeatures
from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import (
    DesignerConfig, IterationOutcome, IterationResult,
)
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database
from scripts import llm_generator as cli


async def open_storage(path):
    db = Database(str(path))
    await db.connect()
    return db, GeneratorStorage(db)


async def seed(path, *, critic=False, rows=False):
    db, storage = await open_storage(path)
    try:
        await storage.initialize()
        await storage.save_llm_run(LLMRunConfig(
            run_id="r", strategy_brief="synthetic",
            date_from="2026-01-01", date_to="2026-01-10",
            max_iterations=8,
            indicator_filters={"modules": ["general"]},
            catalog_snapshot={"allowed_catalog": {"general": []}},
        ))
        config = await storage.get_run_config_dict("r")
        config["use_nautilus"] = True
        config["designer"] = {
            "provider": "stub", "max_budget_usd": 0.5,
            "max_failures": 99, "patience": 99, "target_passed": 99,
            "features": {
                "exploration_progress_v1": True,
                "hypothesis_critic_v1": critic,
            },
        }
        await db._conn.execute(
            "UPDATE generator_runs SET status='interrupted', "
            "config_json=? WHERE run_id='r'",
            (json.dumps(config),),
        )
        if rows:
            await storage.save_rejected_strategy(
                "r", 1, "s1", "raw", "parse", "x", "fail_parse",
                cost_usd=0.4,
            )
            await storage.upsert_llm_iteration_early(
                "r", 2, "backtesting", yaml_content="orphan",
            )
            await db._conn.execute(
                "UPDATE llm_iterations SET cost_usd=0.4 WHERE run_id='r'"
            )
        await db._conn.commit()
    finally:
        await db.close()


def test_concurrent_claim_has_exactly_one_owner(tmp_path):
    async def scenario():
        path = tmp_path / "race.db"
        await seed(path)
        da, a = await open_storage(path)
        db, b = await open_storage(path)
        try:
            results = await asyncio.gather(
                a.claim_classic_resume("r", "a" * 32),
                b.claim_classic_resume("r", "b" * 32),
            )
            assert sorted(results) == [False, True]
            stale = "b" * 32 if results[0] else "a" * 32
            before = await a.get_run_detail("r")
            assert not await b.release_classic_resume("r", stale)
            assert await a.get_run_detail("r") == before
        finally:
            await da.close()
            await db.close()

    asyncio.run(scenario())


def test_rejected_newline_binding_reaches_api(tmp_path, monkeypatch):
    async def scenario():
        path = tmp_path / "binding.db"
        await seed(path, critic=True)
        db, storage = await open_storage(path)
        try:
            config = await storage.get_llm_run_config("r")
            iterator = StrategyIterator(
                config,
                DesignerConfig(features=GeneratorFeatures(
                    exploration_progress_v1=True,
                    hypothesis_critic_v1=True,
                )),
                storage, MagicMock(),
            )
            text = yaml.safe_dump({
                "name": "one", "direction": "LONG",
                "required_conditions": [],
            })
            result = IterationResult(
                iteration=1, outcome=IterationOutcome.FAIL_VALIDATE,
                yaml_content=text, yaml_raw=text + "\n",
            )
            await iterator._apply_hypothesis_critic(
                result, yaml.safe_load(text), 1,
            )
            binding = json.loads(iterator._iteration_audit_blob(result))[
                "critic_yaml_binding"
            ]
            assert binding["status"] == "verified"
            assert binding["inspected_sha256"] == hashlib.sha256(
                text.encode()
            ).hexdigest()

            await iterator._persist_rejected(result, 1, "critic", "test")
            row = (await storage.get_run_iterations("r"))[0]
            binding = json.loads(row["llm_audit_json"])["critic_yaml_binding"]
            assert binding["status"] == "mismatch"
            assert binding["persisted_sha256"] == hashlib.sha256(
                row["yaml_content"].encode()
            ).hexdigest()

            monkeypatch.setattr(generator_routes, "_storage", storage)
            app = FastAPI()
            app.include_router(generator_routes.router)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
            ) as client:
                response = await client.get(
                    "/api/generator/llm/runs/r/iterations"
                )
            assert response.status_code == 200
            assert len(response.json()) == 1
            assert response.json()[0]["critic_yaml_binding"] == binding
        finally:
            await db.close()

    asyncio.run(scenario())


def test_discard_historical_charge_exhausts_restored_budget(
    tmp_path, monkeypatch,
):
    async def forbidden(*args, **kwargs):
        raise AssertionError("attempt after restored budget exhausted")

    monkeypatch.setattr(
        "backend.registry_bootstrap.build_backtest_registry",
        lambda: (None, None, None),
    )
    monkeypatch.setattr(
        "backend.generator.llm_designer.iterator.get_provider",
        lambda *args, **kwargs: MagicMock(),
    )
    monkeypatch.setattr(StrategyIterator, "_run_iteration", forbidden)

    async def scenario():
        path = tmp_path / "charged.db"
        await seed(path, rows=True)
        args = cli.build_parser().parse_args([
            "auto-run", "--run-id", "r", "--db", str(path), "-q",
            "--resume", "--discard-unfinished", "--unrecorded-cost", "0.2",
        ])
        assert await cli.cmd_auto_run(args) == 2
        db, storage = await open_storage(path)
        try:
            row = (await storage.get_run_iterations("r"))[1]
            assert row["outcome"] == "fail_backtest"
            assert row["cost_usd"] == 0.4
            assert row["rejection_details"]["payload"] == {
                "cost_usd_charged": 0.4,
                "cost_source": "historical_max",
                "operator_value": 0.2,
            }
            detail = await storage.get_run_detail("r")
            assert detail["stop_reason"] == "budget_exceeded"
            assert detail["worker_nonce"] is None
        finally:
            await db.close()

    asyncio.run(scenario())
