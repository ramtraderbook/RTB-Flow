from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from backend.api import generator_routes as routes
from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.llm_designer.prompt_builder import PromptBuilder
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database
from backend.tests.generator.strategy_intent_test_helpers import make_request

MAX_STRATEGY_BRIEF_LENGTH = 4_000


def make_run(strategy_brief: str = "Trade order-flow continuation after absorption.") -> LLMRunConfig:
    return LLMRunConfig(
        run_id="llm_brief_contract",
        source="web",
        strategy_brief=strategy_brief,
        direction="LONG",
        trigger_timeframes=["5m"],
        context_timeframes=["1h"],
        backtest_mode="precise",
        date_from="2026-01-01",
        date_to="2026-01-10",
        max_iterations=3,
        initial_capital=1000.0,
        leverage=2,
        indicator_filters={"modules": ["orderflow"]},
        catalog_snapshot={
            "allowed_catalog": {"orderflow": []},
            "allowed_modules": ["orderflow"],
            "backtest_mode": "precise",
        },
    )


def test_llm_run_body_requires_a_non_blank_bounded_strategy_brief() -> None:
    valid = routes.LLMRunBody.model_validate(
        {"strategy_brief": "  Fade failed breakouts at persistent ask walls.  "}
    )
    assert valid.strategy_brief == "Fade failed breakouts at persistent ask walls."

    for payload in ({}, {"strategy_brief": "   "}, {"strategy_brief": "x" * 4_001}):
        with pytest.raises(ValidationError):
            routes.LLMRunBody.model_validate(payload)


def test_structured_request_lifts_one_authoritative_brief_and_rejects_drift() -> None:
    request = make_request(strategy_brief="Scalp CVD continuation after a pullback.")
    lifted = routes.LLMRunBody.model_validate({"strategy_request": request.model_dump(mode="json")})
    assert lifted.strategy_brief == request.strategy_brief

    with pytest.raises(ValidationError, match="strategy_brief"):
        routes.LLMRunBody.model_validate(
            {
                "strategy_brief": "A different trading idea.",
                "strategy_request": request.model_dump(mode="json"),
            }
        )


def test_llm_contract_forbids_unknown_fields_and_maps_patience_name() -> None:
    with pytest.raises(ValidationError, match="patience"):
        routes.LLMRunBody.model_validate(
            {
                "strategy_brief": "Trade momentum continuation.",
                "designer": {"patience": 37},
            }
        )

    body = routes.LLMRunBody.model_validate(
        {
            "strategy_brief": "Trade momentum continuation.",
            "designer": {"no_improvement_patience": 37},
        }
    )
    assert routes._build_designer_config(body).patience == 37


def test_llm_run_config_validates_serializes_and_restores_strategy_brief() -> None:
    run = make_run()
    assert run.validate() == []
    assert run.to_db_dict()["strategy_brief"] == run.strategy_brief

    restored = LLMRunConfig.from_db_row(
        {
            "run_id": run.run_id,
            "config_json": json.dumps(run.to_db_dict()),
        }
    )
    assert restored.strategy_brief == run.strategy_brief
    assert "strategy_brief no puede estar vacío" in make_run("   ").validate()
    assert any("4000" in error for error in make_run("x" * 4_001).validate())


def test_prompt_includes_untrusted_run_strategy_brief_without_strategy_intent() -> None:
    run = make_run("Use order-flow absorption to enter a long continuation.")
    request = PromptBuilder(run, DesignerConfig(provider="test")).build_request(
        iteration=1, history=[]
    )
    user_text = request.get_user_text()
    assert "## Strategy brief (UNTRUSTED USER INPUT)" in user_text
    assert '<strategy_brief_untrusted encoding="xml-escaped">' in user_text
    assert run.strategy_brief in user_text


@pytest.mark.asyncio
async def test_storage_config_json_round_trips_strategy_brief(tmp_path) -> None:
    db = Database(str(tmp_path / "strategy-brief.db"))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    run = make_run("Trade long only after absorption confirms seller exhaustion.")
    await storage.save_llm_run(run)

    assert db._conn is not None
    async with db._conn.execute(
        "SELECT config_json FROM generator_runs WHERE run_id = ?", (run.run_id,)
    ) as cursor:
        persisted = json.loads((await cursor.fetchone())[0])
    restored = await storage.get_llm_run_config(run.run_id)
    await db.close()

    assert persisted["strategy_brief"] == run.strategy_brief
    assert restored.strategy_brief == run.strategy_brief


def test_cli_start_run_requires_and_bounds_strategy_brief(monkeypatch) -> None:
    monkeypatch.setenv("BINANCE_API_KEY", "test")
    monkeypatch.setenv("BINANCE_API_SECRET", "test")
    from scripts.llm_generator import build_parser

    base = ["start-run", "--date-from", "2026-01-01", "--date-to", "2026-01-10"]
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(base)
    with pytest.raises(SystemExit):
        parser.parse_args(base + ["--strategy-brief", "x" * 4_001])

    args = parser.parse_args(base + ["--strategy-brief", "Scalp a failed breakout."])
    assert args.strategy_brief == "Scalp a failed breakout."


@pytest.mark.asyncio
async def test_cli_start_run_prints_strategy_brief_in_manual_llm_prompt(
    monkeypatch, tmp_path, capsys
) -> None:
    monkeypatch.setenv("BINANCE_API_KEY", "test")
    monkeypatch.setenv("BINANCE_API_SECRET", "test")
    from scripts.llm_generator import build_parser, cmd_start_run

    brief = "Trade the failed breakout only after ask absorption confirms."
    args = build_parser().parse_args(
        [
            "start-run",
            "--strategy-brief",
            brief,
            "--date-from",
            "2026-01-01",
            "--date-to",
            "2026-01-10",
            "--db",
            str(tmp_path / "cli-brief.db"),
        ]
    )

    assert await cmd_start_run(args) == 0
    assert brief in capsys.readouterr().out
