from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.generator.llm_designer.iterator import StrategyIterator
from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.generator.strategy_intent import (
    StrategyIntent,
    canonical_json,
    prompt_facing_canonical_json,
)
from backend.storage.database import Database
from backend.tests.generator.strategy_intent_test_helpers import make_request


def make_prompt_run(run_id: str) -> LLMRunConfig:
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
        catalog_snapshot={
            "allowed_catalog": {"general": []},
            "allowed_modules": ["general", "orderflow"],
            "backtest_mode": "precise",
        },
    )


@pytest.mark.asyncio
async def test_provider_receives_prompt_facing_intent_without_duplicate_brief(tmp_path):
    db = Database(str(tmp_path / "prompt-intent.db"))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    request = make_request()
    sealed = StrategyIntent.seal(request)
    run = make_prompt_run("llm_prompt_intent")
    await storage.admit_request_aware_llm_run(
        run,
        sealed,
        {"designer": {"provider": "test"}, "use_nautilus": True},
    )
    persisted = await storage.get_strategy_intent(run.run_id)

    provider = MagicMock()
    provider.generate = AsyncMock()
    iterator = StrategyIterator(
        run_config=run,
        designer_config=DesignerConfig(provider="test"),
        storage=storage,
        provider=provider,
        strategy_intent=persisted,
    )
    await provider.generate(
        iterator._prompt_builder.build_request(iteration=1, history=[])
    )
    provider_request = provider.generate.await_args.args[0]
    user_text = provider_request.get_user_text()
    persisted_json = canonical_json(persisted)
    expected = prompt_facing_canonical_json(persisted)
    await db.close()
    assert f"```json\n{expected}\n```" in user_text
    decoded = json.loads(expected)
    persisted_decoded = json.loads(persisted_json)
    assert persisted_decoded == persisted.model_dump(mode="json")
    assert persisted_decoded["strategy_brief"] == persisted.strategy_brief
    assert persisted_decoded["original_instruction"] == persisted.original_instruction
    assert "strategy_brief" not in decoded
    assert "original_instruction" not in decoded
    assert decoded["instruction_sha256"] == persisted.instruction_sha256
    assert set(decoded) == {
        "schema_version",
        "request_id",
        "instruction_sha256",
        "direction",
        "allowed_modules",
        "trigger_timeframes",
        "context_timeframes",
        "date_window",
        "economics",
        "execution_constraints",
        "mode",
        "created_at",
    }
    assert "generated_yaml" not in expected


@pytest.mark.asyncio
async def test_worker_fails_closed_before_engine_when_intent_is_invalid():
    import backend.generator.worker as worker

    connection = MagicMock()
    connection.close = AsyncMock()
    storage = MagicMock()
    storage.get_strategy_intent = AsyncMock(side_effect=ValueError("corrupt intent"))
    row = {
        "run_id": "llm_request_1",
        "request_id": "req_1",
        "config_json": '{"use_nautilus": true}',
    }
    with patch.object(worker, "_open_db", AsyncMock(return_value=connection)), \
         patch.object(worker, "_fetch_run_row", AsyncMock(return_value=row)), \
         patch.object(worker, "_mark_run_failed", AsyncMock()) as mark_failed, \
         patch("backend.storage.database.Database"), \
         patch("backend.generator.storage.GeneratorStorage", return_value=storage), \
         patch("backend.generator.engine.GeneratorEngine") as engine:
        await worker._run("llm_request_1", "test.db", "data")
    storage.get_strategy_intent.assert_awaited_once_with("llm_request_1")
    engine.assert_not_called()
    mark_failed.assert_awaited_once()


@pytest.mark.asyncio
async def test_worker_passes_reconstructed_intent_to_engine():
    import backend.generator.worker as worker

    intent = StrategyIntent.seal(make_request())
    connection = MagicMock()
    connection.execute = AsyncMock()
    connection.commit = AsyncMock()
    connection.close = AsyncMock()
    storage = MagicMock()
    storage.get_strategy_intent = AsyncMock(return_value=intent)
    row = {
        "run_id": "llm_request_2",
        "request_id": intent.request_id,
        "run_type": "llm",
        "source": "web",
        "direction": "LONG",
        "backtest_mode": "precise",
        "date_from": "2026-01-01",
        "date_to": "2026-01-10",
        "max_iterations": 1,
        "initial_capital": 1000.0,
        "leverage": 2,
        "indicator_filters": '["general"]',
        "config_json": '{"use_nautilus": true, "indicator_filters": {"modules": ["general"]}}',
    }
    summary = SimpleNamespace(
        stop_reason=None,
        best_fitness=0.0,
        passed_count=0,
        failed_count=0,
        total_cost_usd=0.0,
    )
    engine = MagicMock()
    engine.run_llm = AsyncMock(return_value=summary)
    engine.is_paused = False
    # LB-03: el worker preciso arma su registry vía registry_bootstrap, ya no vía
    # BacktestReplay. Parchear el bootstrap real para que el test no construya los
    # módulos General/OrderFlow de verdad.
    fake_registry_result = (MagicMock(), None, None)
    with patch.dict(os.environ, {"BINANCE_API_KEY": "test", "BINANCE_API_SECRET": "test"}), \
         patch.object(worker, "_open_db", AsyncMock(return_value=connection)), \
         patch.object(worker, "_fetch_run_row", AsyncMock(return_value=row)), \
         patch.object(worker, "_check_stop_requested", AsyncMock(return_value=False)), \
         patch.object(worker, "_check_pause_requested", AsyncMock(return_value=False)), \
         patch("backend.storage.database.Database"), \
         patch("backend.generator.storage.GeneratorStorage", return_value=storage), \
         patch("backend.registry_bootstrap.build_backtest_registry",
               return_value=fake_registry_result), \
         patch("backend.generator.engine.GeneratorEngine", return_value=engine):
        await worker._run("llm_request_2", "test.db", "data")
    assert engine.run_llm.await_args.kwargs["strategy_intent"] == intent
