from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio

from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage, StrategyIntentConflictError
from backend.generator.strategy_intent import StrategyIntent, canonical_json
from backend.storage.database import Database
from backend.tests.generator.strategy_intent_test_helpers import make_request


def make_run(run_id: str, status: str = "in_progress") -> LLMRunConfig:
    return LLMRunConfig(
        run_id=run_id,
        source="web",
        strategy_brief="Scalp order-flow continuation.",
        direction="LONG",
        trigger_timeframes=["5m", "15m"],
        context_timeframes=["1h", "4h"],
        backtest_mode="precise",
        date_from="2026-01-01",
        date_to="2026-01-10",
        max_iterations=3,
        initial_capital=1000.0,
        leverage=2,
        indicator_filters={"modules": ["general", "orderflow"]},
        status=status,
    )


@pytest_asyncio.fixture
async def storage(tmp_path):
    db = Database(str(tmp_path / "intent.db"))
    await db.connect()
    value = GeneratorStorage(db)
    await value.initialize()
    yield value
    await db.close()


@pytest.mark.asyncio
async def test_migration_and_atomic_round_trip(storage):
    conn = storage._db._conn
    assert conn is not None
    async with conn.execute("PRAGMA table_info(generator_runs)") as cursor:
        assert "request_id" in {row[1] for row in await cursor.fetchall()}
    async with conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'strategy_intents'"
    ) as cursor:
        assert await cursor.fetchone() is not None

    intent = StrategyIntent.seal(make_request())
    admitted = await storage.admit_request_aware_llm_run(
        make_run("llm_intent_1"),
        intent,
        {"designer": {"provider": "test"}, "use_nautilus": True},
    )
    assert admitted == ("llm_intent_1", intent.request_id, True)
    assert await storage.get_strategy_intent("llm_intent_1") == intent


@pytest.mark.asyncio
async def test_idempotent_replay_and_key_conflict(storage):
    request = make_request()
    intent = StrategyIntent.seal(request)
    await storage.admit_request_aware_llm_run(
        make_run("llm_intent_1"), intent, {"designer": {}, "use_nautilus": True}
    )
    replay = await storage.admit_request_aware_llm_run(
        make_run("llm_intent_2"),
        StrategyIntent.seal(request),
        {"designer": {}, "use_nautilus": True},
    )
    assert replay == ("llm_intent_1", intent.request_id, False)
    with pytest.raises(StrategyIntentConflictError):
        await storage.find_idempotent_request(make_request(strategy_brief="Different brief"))


@pytest.mark.asyncio
async def test_concurrent_identical_admissions_create_one_run_and_seven_replays(storage):
    request = make_request()

    async def admit(index: int):
        return await storage.admit_request_aware_llm_run(
            make_run(f"llm_concurrent_{index}"),
            StrategyIntent.seal(request),
            {"designer": {}, "use_nautilus": True},
        )

    results = await asyncio.gather(*(admit(index) for index in range(8)))
    assert sum(created for _, _, created in results) == 1
    assert len({run_id for run_id, _, _ in results}) == 1
    assert len({request_id for _, request_id, _ in results}) == 1
    conn = storage._db._conn
    assert conn is not None
    async with conn.execute(
        "SELECT COUNT(*) FROM generator_runs WHERE run_id LIKE 'llm_concurrent_%'"
    ) as cursor:
        run_count = (await cursor.fetchone())[0]
    async with conn.execute("SELECT COUNT(*) FROM strategy_intents") as cursor:
        intent_count = (await cursor.fetchone())[0]
    assert run_count == 1
    assert intent_count == 1
    print(
        "RUNTIME_ORACLE RUN_COUNT=1 INTENT_COUNT=1 CREATED=1 REPLAYS=7"
    )


@pytest.mark.asyncio
async def test_corruption_and_missing_intent_fail_closed(storage):
    intent = StrategyIntent.seal(make_request())
    await storage.admit_request_aware_llm_run(
        make_run("llm_corrupt"), intent, {"designer": {}, "use_nautilus": True}
    )
    conn = storage._db._conn
    assert conn is not None
    await conn.execute(
        "UPDATE strategy_intents SET intent_json = ? WHERE run_id = ?",
        ("{corrupt", "llm_corrupt"),
    )
    await conn.commit()
    with pytest.raises(ValueError, match="corrupt"):
        await storage.get_strategy_intent("llm_corrupt")

    valid_json = canonical_json(intent)
    await conn.execute(
        "UPDATE strategy_intents SET intent_json = ?, created_at = ? WHERE run_id = ?",
        (valid_json, "2020-01-01T00:00:00+00:00", "llm_corrupt"),
    )
    await conn.commit()
    with pytest.raises(ValueError, match="integrity check"):
        await storage.get_strategy_intent("llm_corrupt")
    await conn.execute(
        "UPDATE strategy_intents SET created_at = ? WHERE run_id = ?",
        (intent.created_at.isoformat(), "llm_corrupt"),
    )
    await conn.execute(
        "UPDATE generator_runs SET created_at = ? WHERE run_id = ?",
        ("2020-01-01T00:00:00+00:00", "llm_corrupt"),
    )
    await conn.commit()
    with pytest.raises(ValueError, match="integrity check"):
        await storage.get_strategy_intent("llm_corrupt")
    await conn.execute("DELETE FROM strategy_intents WHERE run_id = ?", ("llm_corrupt",))
    await conn.commit()
    with pytest.raises(ValueError, match="no StrategyIntent"):
        await storage.get_strategy_intent("llm_corrupt")


@pytest.mark.asyncio
async def test_failed_intent_insert_rolls_back_run(storage):
    intent = StrategyIntent.seal(make_request())
    conn = storage._db._conn
    assert conn is not None
    await conn.execute("DROP TABLE strategy_intents")
    await conn.commit()
    with pytest.raises(Exception):
        await storage.admit_request_aware_llm_run(
            make_run("llm_atomic"), intent, {"designer": {}, "use_nautilus": True}
        )
    async with conn.execute(
        "SELECT 1 FROM generator_runs WHERE run_id = 'llm_atomic'"
    ) as cursor:
        assert await cursor.fetchone() is None


@pytest.mark.asyncio
async def test_intent_storage_never_contains_generated_yaml(storage):
    intent = StrategyIntent.seal(make_request())
    await storage.admit_request_aware_llm_run(
        make_run("llm_no_yaml"), intent, {"designer": {}, "use_nautilus": True}
    )
    conn = storage._db._conn
    assert conn is not None
    async with conn.execute(
        "SELECT intent_json FROM strategy_intents WHERE run_id = ?", ("llm_no_yaml",)
    ) as cursor:
        intent_json = (await cursor.fetchone())[0]
    assert "yaml" not in intent_json.lower()


@pytest.mark.asyncio
async def test_delete_preserves_request_intent(storage):
    intent = StrategyIntent.seal(make_request())
    await storage.admit_request_aware_llm_run(
        make_run("llm_delete"), intent, {"designer": {}, "use_nautilus": True}
    )
    assert await storage.delete_run("llm_delete") is True
    assert await storage.get_strategy_intent("llm_delete") == intent


@pytest.mark.asyncio
async def test_idempotency_binds_executable_configuration(storage):
    request = make_request()
    await storage.admit_request_aware_llm_run(
        make_run("llm_config_1"), StrategyIntent.seal(request),
        {"designer": {"model": "one"}, "use_nautilus": True},
    )
    with pytest.raises(StrategyIntentConflictError, match="executable configuration"):
        await storage.admit_request_aware_llm_run(
            make_run("llm_config_2"), StrategyIntent.seal(request),
            {"designer": {"model": "two"}, "use_nautilus": True},
        )


@pytest.mark.asyncio
async def test_request_retry_accepts_pre_fallback_admission(storage, monkeypatch):
    from unittest.mock import MagicMock
    from backend.api import generator_routes as routes
    from backend.tests.generator.strategy_intent_test_helpers import request_payload

    payload = {'strategy_request': request_payload(mode='staged', ambiguities=['uncertain'])}
    monkeypatch.setattr(routes, '_storage', storage)
    monkeypatch.setattr(routes, '_engine', MagicMock())
    for name in ('_current_run_id', '_current_process', '_current_task'):
        monkeypatch.setattr(routes, name, None)
    monkeypatch.setattr(routes, 'build_allowed_catalog_from_registry', lambda **kwargs: {'general': []})
    admit = storage.admit_request_aware_llm_run

    async def legacy_admit(run, intent, runtime, **kwargs):
        old = dict(runtime)
        old['designer'] = dict(old['designer'])
        old['designer'].pop('provider_fallback', None)
        return await admit(run, intent, old, **kwargs)

    with monkeypatch.context() as legacy:
        legacy.setattr(storage, 'admit_request_aware_llm_run', legacy_admit)
        first = await routes.start_llm_run(routes.LLMRunBody.model_validate(payload))
    replay = await routes.start_llm_run(routes.LLMRunBody.model_validate(payload))
    assert replay['run_id'] == first['run_id']
    assert replay['idempotent_replay'] is True


@pytest.mark.asyncio
async def test_request_retry_accepts_pre_effective_targets_admission(storage, monkeypatch):
    from unittest.mock import MagicMock

    from backend.api import generator_routes as routes
    from backend.tests.generator.strategy_intent_test_helpers import request_payload

    payload = {"strategy_request": request_payload(mode="staged", ambiguities=["uncertain"])}
    monkeypatch.setattr(routes, "_storage", storage)
    monkeypatch.setattr(routes, "_engine", MagicMock())
    for name in ("_current_run_id", "_current_process", "_current_task"):
        monkeypatch.setattr(routes, name, None)
    monkeypatch.setattr(routes, "build_allowed_catalog_from_registry", lambda **kwargs: {"general": []})

    admit = storage.admit_request_aware_llm_run

    async def admit_as_old_version(run, intent, runtime, **kwargs):
        old_runtime = dict(runtime)
        old_runtime.pop("effective_fitness_targets", None)
        return await admit(run, intent, old_runtime, **kwargs)

    with monkeypatch.context() as legacy:
        legacy.setattr(storage, "admit_request_aware_llm_run", admit_as_old_version)
        first = await routes.start_llm_run(routes.LLMRunBody.model_validate(payload))

    replay = await routes.start_llm_run(routes.LLMRunBody.model_validate(payload))
    assert replay["run_id"] == first["run_id"]
    assert replay["idempotent_replay"] is True
