from __future__ import annotations

import hashlib
import json

from pydantic import ValidationError
import pytest
import pytest_asyncio

import backend.api.generator_routes as generator_routes
from backend.api.generator_routes import MilestoneRunBody, _build_milestone_request
from backend.generator.models import LLMRunConfig
from backend.generator.request_assembler import assemble_strategy_request
from backend.generator.screening_priority import build_screening_evidence, rank_screening_candidates
from backend.generator.storage import GeneratorStorage
from backend.generator.strategy_intent import StrategyIntent
from backend.storage.database import Database


def _payload() -> dict:
    return {
        "strategy_brief": "  Find order-flow continuation\nwith confirmation  ",
        "run_config": {
            "direction": "LONG",
            "trigger_timeframes": ["5m"],
            "context_timeframes": ["1h"],
            "date_from": "2026-01-01",
            "date_to": "2026-01-10",
            "max_iterations": 3,
            "initial_capital": 1000.0,
            "leverage": 2,
            "slippage_pct": 0.01,
            "taker_fee": 0.00055,
            "maker_fee": 0.0002,
            "indicator_filters": {"modules": ["general", "orderflow"]},
        },
        "designer": {"target_passed": 2},
        "use_nautilus": True,
    }


def test_milestone_body_rejects_client_owned_intent_and_preserves_instruction():
    payload = _payload()
    payload["strategy_request"] = {"strategy_brief": "client authority"}
    with pytest.raises(ValidationError):
        MilestoneRunBody.model_validate(payload)

    body = MilestoneRunBody.model_validate(_payload())
    assert body.strategy_brief == "  Find order-flow continuation\nwith confirmation  "

    payload = _payload()
    payload["designer"]["dry_run"] = True
    with pytest.raises(ValidationError, match="dry_run"):
        MilestoneRunBody.model_validate(payload)


def test_server_builds_automatic_request_and_requires_multiple_candidates():
    body = MilestoneRunBody.model_validate(_payload())
    request, run_config = _build_milestone_request(body, "llm_api")

    assert request.original_instruction == body.strategy_brief
    assert request.strategy_brief == "Find order-flow continuation\nwith confirmation"
    assert request.idempotency_key == "milestone:llm_api"
    assert run_config.max_iterations == 3

    payload = _payload()
    payload["run_config"]["max_iterations"] = 1
    with pytest.raises(ValueError, match="max_iterations >= 2"):
        _build_milestone_request(MilestoneRunBody.model_validate(payload), "llm_too_short")


@pytest_asyncio.fixture
async def validated_storage(tmp_path):
    db = Database(str(tmp_path / "validated-export.db"))
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    run = LLMRunConfig(
        run_id="validated_export_run", source="web", strategy_brief="Order flow",
        direction="LONG", trigger_timeframes=["5m"], context_timeframes=["1h"],
        backtest_mode="precise", date_from="2026-01-01", date_to="2026-01-03",
        max_iterations=2, initial_capital=1000.0, leverage=2, slippage_pct=0.01,
        taker_fee=0.00055, maker_fee=0.0002, indicator_filters={"modules": ["orderflow"]},
        status="completed",
    )
    intent = StrategyIntent.seal(
        assemble_strategy_request(run_id=run.run_id, strategy_brief=run.strategy_brief, run_config=run)
    )
    await storage.admit_screening_milestone(run, intent, {"designer": {}})
    yaml_content = "name: validated\ndirection: LONG\nentry: {all: [{indicator: cvd}]}\n"
    evidence = build_screening_evidence(
        {"result_class": "SCREENING", "eval_clean": True, "coverage_observed": 2,
         "coverage_expected": 2, "total_trades": 3},
        semantic_valid=True,
        indicators_supported=True,
    )
    conn = db._conn
    assert conn is not None
    cursor = await conn.execute(
        """INSERT INTO generator_strategies (
               run_id,strategy_name,direction,yaml_content,passes_filters,fitness_json,
               created_at,result_class
           ) VALUES (?, 'validated', 'LONG', ?, 1, ?, '2026-01-01T00:00:00+00:00', 'SCREENING')""",
        (run.run_id, yaml_content, json.dumps({"screening_evidence": evidence})),
    )
    await conn.commit()
    strategy_id = cursor.lastrowid
    ranked = rank_screening_candidates(await storage.list_screening_candidates(run.run_id))
    await storage.persist_shortlist(run.run_id, ranked)
    shortlist = await storage.get_shortlist(run.run_id)
    expected_binding = {"yaml_sha256": shortlist[0]["yaml_sha256"]}
    attempt = await storage.claim_validation_dispatch(
        run.run_id, shortlist[0], expected_binding, owner="test", lease_seconds=30
    )
    await storage.record_attempt_dispatch(attempt["attempt_id"], "naut_validated", str(tmp_path))
    raw_sha256 = hashlib.sha256(yaml_content.encode("utf-8")).hexdigest()
    receipt = {
        "schema_version": "1.0", "accepted": True, "result_class": "VALIDATED",
        "artifact_hashes": {"strategy.yaml": raw_sha256},
    }
    receipt["receipt_sha256"] = hashlib.sha256(
        json.dumps(receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    assert await storage.commit_validated_candidate(attempt, receipt) is True
    yield storage, run.run_id, strategy_id
    await db.close()


@pytest.mark.asyncio
async def test_validated_export_rejects_mutated_raw_hash(validated_storage):
    storage, run_id, strategy_id = validated_storage
    conn = storage._db._conn
    assert conn is not None
    await conn.execute(
        "UPDATE generator_strategies SET yaml_content=? WHERE id=?",
        ("name: mutated\ndirection: LONG\nentry: {all: [{indicator: cvd}]}\n", strategy_id),
    )
    await conn.commit()

    with pytest.raises(ValueError, match="raw YAML"):
        await storage.get_validated_candidate_export(run_id)


@pytest.mark.asyncio
async def test_request_delete_preserves_validated_export_binding(validated_storage):
    storage, run_id, _ = validated_storage
    before = await storage.get_validated_candidate_export(run_id)

    assert await storage.delete_run(run_id) is True
    after = await storage.get_validated_candidate_export(run_id)

    assert after == before
    assert after["raw_yaml_sha256"] == after["fresh_artifact_raw_yaml_sha256"]
    assert after["canonical_yaml_sha256"] == after["expected_binding"]["yaml_sha256"]


@pytest.mark.asyncio
async def test_milestone_status_projects_content_bound_shortlist_for_ui(
    validated_storage, monkeypatch
):
    storage, run_id, strategy_id = validated_storage
    monkeypatch.setattr(generator_routes, "_storage", storage)

    dto = await generator_routes.get_screening_milestone(run_id)

    assert dto["state"] == "VALIDATED"
    assert dto["candidate"]["strategy_id"] == strategy_id
    assert dto["candidate"]["strategy_name"] == "validated"
    assert dto["candidate"]["canonical_yaml_sha256"] == dto["shortlist"][0][
        "canonical_yaml_sha256"
    ]
    assert dto["shortlist"][0]["id"] == strategy_id
    assert dto["shortlist"][0]["strategy_name"] == "validated"
    assert dto["shortlist"][0]["result_class"] == "VALIDATED"
    assert "raw_yaml_sha256" not in dto["shortlist"][0]


@pytest.mark.asyncio
async def test_server_owned_progress_pure_get(monkeypatch):
    class Storage:
        async def get_milestone(self, run_id):
            return {"run_id": run_id, "state": "VALIDATING", "state_version": 3}

        async def get_shortlist(self, _run_id):
            return [{"rank": 1, "strategy_id": 7, "yaml_sha256": "a" * 64}]

        async def get_validation_attempts(self, _run_id):
            return [{"attempt_id": "attempt_1", "status": "RUNNING"}]

        async def get_validated_candidate(self, _run_id):
            return None

    class Coordinator:
        async def tick(self, _run_id):
            raise AssertionError("GET must not advance the milestone")

    monkeypatch.setattr(generator_routes, "_storage", Storage())
    monkeypatch.setattr(generator_routes, "_milestone_coordinator", Coordinator())

    dto = await generator_routes.get_screening_milestone("milestone_read")

    assert dto == {
        "run_id": "milestone_read", "state": "VALIDATING", "state_version": 3,
        "shortlist": [{
            "rank": 1,
            "strategy_id": 7,
            "yaml_sha256": "a" * 64,
            "id": 7,
            "canonical_yaml_sha256": "a" * 64,
            "result_class": "SCREENING",
        }],
        "attempts": [{"attempt_id": "attempt_1", "status": "RUNNING"}],
        "candidate": None, "downstream_calls": 0,
    }


@pytest.mark.asyncio
async def test_active_endpoint_exposes_latest_durable_milestone(monkeypatch):
    class Storage:
        async def get_latest_milestone(self):
            return {"run_id": "milestone_latest", "state": "VALIDATED"}

    monkeypatch.setattr(generator_routes, "_current_run_id", None)
    monkeypatch.setattr(generator_routes, "_current_process", None)
    monkeypatch.setattr(generator_routes, "_current_task", None)
    monkeypatch.setattr(generator_routes, "_storage", Storage())

    assert await generator_routes.get_active_llm_run() == {
        "active": False, "run_id": "milestone_latest", "status": "VALIDATED",
        "run_type": "milestone", "milestone_state": "VALIDATED",
    }


@pytest.mark.asyncio
async def test_active_endpoint_exposes_durable_milestone_after_process_exit(monkeypatch):
    class Storage:
        async def get_milestone(self, run_id):
            return {"run_id": run_id, "state": "COMPLETED_NO_VALIDATED_CANDIDATE"}

    class ExitedProcess:
        def poll(self):
            return 0

    monkeypatch.setattr(generator_routes, "_current_run_id", "llm_milestone_exited")
    monkeypatch.setattr(generator_routes, "_current_process", ExitedProcess())
    monkeypatch.setattr(generator_routes, "_storage", Storage())

    assert await generator_routes.get_active_llm_run() == {
        "active": False,
        "run_id": "llm_milestone_exited",
        "status": "COMPLETED_NO_VALIDATED_CANDIDATE",
        "run_type": "milestone",
        "milestone_state": "COMPLETED_NO_VALIDATED_CANDIDATE",
    }


def test_idempotent_milestone_replay_keeps_milestone_run_type():
    assert generator_routes._idempotent_run_type(screening_milestone=True) == "milestone"
    assert generator_routes._idempotent_run_type(screening_milestone=False) == "llm"
