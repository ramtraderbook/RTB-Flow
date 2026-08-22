from __future__ import annotations

import asyncio

import pytest
import pytest_asyncio

from backend.generator.models import LLMRunConfig
from backend.generator.request_assembler import assemble_strategy_request
from backend.generator.storage import SCHEMA_VERSION, GeneratorStorage, StrategyIntentConflictError
from backend.generator.strategy_intent import (
    StrategyIntent,
    canonical_economics_binding,
)
from backend.storage.database import Database


class _BarrierCursorContext:
    """Delay one SQL context entry so independent DB connections race honestly."""

    def __init__(self, inner, barrier: asyncio.Barrier) -> None:
        self._inner = inner
        self._barrier = barrier

    async def __aenter__(self):
        await self._barrier.wait()
        return await self._inner.__aenter__()

    async def __aexit__(self, exc_type, exc, traceback):
        return await self._inner.__aexit__(exc_type, exc, traceback)


class _BarrierConnection:
    """Make two independent admission checks observe the pre-insert database."""

    def __init__(self, inner, barrier: asyncio.Barrier) -> None:
        self._inner = inner
        self._barrier = barrier
        self._delayed = False

    def execute(self, sql, parameters=()):
        context = self._inner.execute(sql, parameters)
        if not self._delayed and "FROM strategy_intents i JOIN generator_runs r" in sql:
            self._delayed = True
            return _BarrierCursorContext(context, self._barrier)
        return context

    def __getattr__(self, name):
        return getattr(self._inner, name)


def _run(run_id: str) -> LLMRunConfig:
    return LLMRunConfig(
        run_id=run_id,
        source="web",
        strategy_brief="Order-flow continuation",
        direction="LONG",
        trigger_timeframes=["5m", "15m"],
        context_timeframes=["1h", "4h"],
        backtest_mode="precise",
        date_from="2026-01-01",
        date_to="2026-01-10",
        max_iterations=4,
        initial_capital=1000.0,
        leverage=2,
        slippage_pct=0.01,
        taker_fee=0.00055,
        maker_fee=0.0002,
        indicator_filters={"modules": ["general", "orderflow"]},
        status="staged",
    )


@pytest_asyncio.fixture
async def storage(tmp_path):
    db = Database(str(tmp_path / "milestone.db"))
    await db.connect()
    value = GeneratorStorage(db)
    await value.initialize()
    yield value
    await db.close()


def test_server_assembler_preserves_exact_instruction_and_owns_controls():
    request = assemble_strategy_request(
        run_id="llm_1",
        strategy_brief="  Trade order-flow continuation\nonly  ",
        run_config=_run("llm_1"),
    )

    assert request.original_instruction == "  Trade order-flow continuation\nonly  "
    assert request.strategy_brief == "Trade order-flow continuation\nonly"
    assert request.allowed_modules == ("general", "orderflow")
    assert request.idempotency_key == "milestone:llm_1"
    assert request.mode == "automatic"


def test_economics_binding_normalizes_percent_and_fraction_units():
    intent = StrategyIntent.seal(
        assemble_strategy_request(
            run_id="llm_2", strategy_brief="Trade imbalance", run_config=_run("llm_2")
        )
    )

    assert canonical_economics_binding(intent) == {
        "capital_e8": 100_000_000_000,
        "leverage": 2,
        "slippage_rate_ppb": 100_000,
        "taker_fee_rate_ppb": 550_000,
        "maker_fee_rate_ppb": 200_000,
    }


@pytest.mark.asyncio
async def test_v13_admission_atomically_persists_intent_and_milestone(storage):
    run = _run("llm_atomic_milestone")
    intent = StrategyIntent.seal(
        assemble_strategy_request(
            run_id=run.run_id, strategy_brief=run.strategy_brief, run_config=run
        )
    )

    admitted = await storage.admit_screening_milestone(
        run, intent, {"designer": {"provider": "test"}, "use_nautilus": True}
    )

    assert admitted == (run.run_id, intent.request_id, True)
    milestone = await storage.get_milestone(run.run_id)
    assert milestone["state"] == "GENERATING"
    assert milestone["state_version"] == 0
    assert await storage.get_strategy_intent(run.run_id) == intent

    conn = storage._db._conn
    assert conn is not None
    async with conn.execute("PRAGMA user_version") as cursor:
        assert (await cursor.fetchone())[0] == SCHEMA_VERSION


@pytest.mark.asyncio
async def test_v13_leaves_legacy_runs_without_milestone_rows(storage):
    await storage.save_llm_run(_run("legacy_run"))

    assert await storage.get_milestone("legacy_run") is None


@pytest.mark.asyncio
async def test_cross_process_executable_identity_conflict(storage):
    """A race may not downgrade a changed executable configuration to idempotency."""
    second_db = Database(str(storage._db._path))
    await second_db.connect()
    second_storage = GeneratorStorage(second_db)
    await second_storage.initialize()
    run = _run("llm_cross_process")
    intent = StrategyIntent.seal(
        assemble_strategy_request(
            run_id=run.run_id, strategy_brief=run.strategy_brief, run_config=run
        )
    )
    barrier = asyncio.Barrier(2)
    first_connection = storage._db._conn
    second_connection = second_db._conn
    assert first_connection is not None and second_connection is not None
    storage._db._conn = _BarrierConnection(first_connection, barrier)
    second_db._conn = _BarrierConnection(second_connection, barrier)
    try:
        results = await asyncio.gather(
            storage.admit_screening_milestone(
                run, intent, {"designer": {"provider": "first"}, "use_nautilus": True}
            ),
            second_storage.admit_screening_milestone(
                run, intent, {"designer": {"provider": "second"}, "use_nautilus": True}
            ),
            return_exceptions=True,
        )
    finally:
        storage._db._conn = first_connection
        second_db._conn = second_connection
        await second_db.close()

    assert sum(isinstance(result, StrategyIntentConflictError) for result in results) == 1
    assert sum(result[2] is True for result in results if isinstance(result, tuple)) == 1
