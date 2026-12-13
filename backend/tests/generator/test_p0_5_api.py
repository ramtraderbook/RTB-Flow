from __future__ import annotations

import hashlib
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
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
    expected_binding = {"run_id": run.run_id, "strategy_id": strategy_id, "yaml_sha256": shortlist[0]["yaml_sha256"]}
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
async def test_llm_history_projects_persisted_evidence_and_legacy_nulls(validated_storage, monkeypatch):
    storage, run_id, _ = validated_storage
    monkeypatch.setattr(generator_routes, "_storage", storage)
    conn = storage._db._conn
    await storage.merge_run_config_json(run_id, {"designer": {"provider": "zen", "model": "model-x"}})
    await conn.execute("INSERT INTO llm_iterations (run_id, iteration, cost_usd, strategy_name, created_at, outcome) VALUES (?, 1, 0.125, 'test', '2026-01-01', 'pass')", (run_id,))
    await conn.execute("INSERT INTO generator_runs (run_id, status, mode, config_json, created_at, run_type) VALUES ('legacy', 'completed', 'auto', '{}', '2026-01-01', 'llm')")
    await conn.commit()
    rows = {row['run_id']: row for row in await generator_routes.list_llm_runs(limit=20)}
    assert rows[run_id]['status'] == 'completed'
    assert {key: rows[run_id][key] for key in ('provider', 'model', 'lane', 'iterations_completed', 'max_iterations', 'candidates_count', 'validated_count', 'milestone_state', 'total_cost_usd')} == {
        'provider': 'zen', 'model': 'model-x', 'lane': 'milestone', 'iterations_completed': 1,
        'max_iterations': 2, 'candidates_count': 1, 'validated_count': 1, 'milestone_state': 'VALIDATED', 'total_cost_usd': 0.125,
    }
    assert rows[run_id]['terminal_reason'] is None
    assert rows['legacy']['lane'] == 'classic'
    assert rows['legacy']['provider'] is None and rows['legacy']['model'] is None
    assert rows['legacy']['total_cost_usd'] is None and rows['legacy']['milestone_state'] is None
    assert rows['legacy']['iterations_completed'] == 0 and rows['legacy']['validated_count'] == 0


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

    empty = await generator_routes.get_screening_milestone(run_id)
    assert (empty["provider"], empty["model"], empty["max_iterations"], empty["total_cost_usd"]) == (None, None, 2, None)
    assert empty["design_window"] is None and empty["holdout_window"] is None
    assert empty["shortlist"][0]["replay_pf"] is None
    await storage.merge_run_config_json(run_id, {"designer": {"provider": "zen", "model": "model-x"}, "design_window": {"date_from": "2026-01-01", "date_to": "2026-01-03"}, "holdout_window": {"date_from": "2026-01-04", "date_to": "2026-01-10"}})
    conn = storage._db._conn
    await conn.execute("UPDATE generator_strategies SET profit_factor=1.3, win_rate=45.2, max_drawdown_pct=6.5, total_trades=20, fitness_score=0.7 WHERE id=?", (strategy_id,))
    from backend_nautilus.api.fresh_run_artifacts import _json_hash

    attempt = (await storage.get_validation_attempts(run_id))[0]
    receipt = {
        "expected_binding_sha256": _json_hash(attempt["expected_binding"]),
        "metrics": {"profit_factor_haircut": 1.12, "profit_factor": 1.2, "total_trades": 8},
    }
    receipt["receipt_sha256"] = _json_hash(receipt)
    await conn.execute("UPDATE fresh_validation_attempts SET receipt_json=? WHERE run_id=?", (json.dumps(receipt), run_id))
    await conn.execute("INSERT INTO llm_iterations (run_id, iteration, cost_usd, strategy_name, created_at) VALUES (?, ?, ?, 'test', '2026-01-01')", (run_id, 1, 0.125))
    await conn.execute("INSERT INTO llm_iterations (run_id, iteration, cost_usd, strategy_name, created_at) VALUES (?, ?, ?, 'test', '2026-01-01')", (run_id, 2, 0.25))
    await conn.commit()
    dto = await generator_routes.get_screening_milestone(run_id)

    assert (dto["provider"], dto["model"], dto["max_iterations"], dto["total_cost_usd"]) == ("zen", "model-x", 2, 0.375)
    assert dto["state"] == "VALIDATED"
    assert dto["design_window"] == {"from": "2026-01-01", "to": "2026-01-03"}
    assert dto["holdout_window"] == {"from": "2026-01-04", "to": "2026-01-10"}
    row = dto["shortlist"][0]
    assert (row["direction"], row["profit_factor"], row["win_rate"], row["max_drawdown_pct"], row["total_trades"], row["fitness_score"]) == ("LONG", 1.3, 45.2, 6.5, 20, 0.7)
    assert (row["replay_pf"], row["replay_trades"]) == (1.12, 8)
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

        async def get_run_config_dict(self, _run_id):
            return {}

        async def get_llm_run_config(self, _run_id):
            raise KeyError(_run_id)

        async def get_run_iterations(self, _run_id):
            return []

        async def get_shortlist(self, _run_id):
            return [{"rank": 1, "strategy_id": 7, "yaml_sha256": "a" * 64}]

        async def get_validation_attempts(self, _run_id):
            return [{"attempt_id": "attempt_1", "status": "RUNNING"}]

        async def get_validated_candidate(self, _run_id):
            return None

        async def get_strategy_detail(self, _strategy_id):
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
            "direction": None, "profit_factor": None, "win_rate": None,
            "max_drawdown_pct": None, "total_trades": None, "fitness_score": None,
            "replay_pf": None, "replay_trades": None,
            "replay_metrics": {}, "replay_status": None, "replay_reason": None,
        }],
        "attempts": [{"attempt_id": "attempt_1", "status": "RUNNING"}],
        "candidate": None, "downstream_calls": 0,
        "provider": None, "model": None, "max_iterations": None, "total_cost_usd": None,
        "design_window": None, "holdout_window": None, "terminal_reason": None,
        "mechanism_diversity": {
            "yaml_count": 0, "unparseable_count": 0,
            "distinct_indicators": 0, "distinct_mechanisms": 0,
            "normalized_entropy": None, "dominant_mechanism": None,
            "dominant_share": None, "mechanism_counts": [],
        },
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


@pytest.mark.parametrize("iterations, expected", [
    ([{"id": 1, "cost_usd": 0.125}, {"id": 2, "cost_usd": None}], None),
    ([{"id": 1, "cost_usd": 0.125, "llm_audit_json": '{"unpriced_repair_timeouts": 1}'}], None),
    ([{"id": 1, "cost_usd": 0.125}, {"id": 1, "cost_usd": 0.125}, {"id": 2, "cost_usd": 0.25}], 0.375),
])
def test_cost_projection_via_api(monkeypatch, iterations, expected):
    class Storage:
        async def get_milestone(self, run_id): return {"run_id": run_id, "state": "VALIDATING"}
        async def get_run_config_dict(self, run_id): return {}
        async def get_llm_run_config(self, run_id): raise KeyError(run_id)
        async def get_run_iterations(self, run_id): return iterations
        async def get_shortlist(self, run_id): return []
        async def get_validation_attempts(self, run_id): return []
        async def get_validated_candidate(self, run_id): return None
        async def list_runs_by_type(self, **kwargs): return [{"run_id": "run"}]
        async def get_run_detail(self, run_id): return {}

    monkeypatch.setattr(generator_routes, "_storage", Storage())
    app = FastAPI()
    app.include_router(generator_routes.router)
    with TestClient(app) as client:
        status = client.get("/api/generator/llm/milestones/run")
        history = client.get("/api/generator/llm/runs")
    assert status.status_code == history.status_code == 200
    assert status.json()["total_cost_usd"] == expected
    assert history.json()[0]["total_cost_usd"] == expected


def test_history_counts_only_completed_iterations_via_api(monkeypatch):
    class Storage:
        async def list_runs_by_type(self, **kwargs): return [{"run_id": "run"}]
        async def get_run_detail(self, run_id): return {}
        async def get_run_config_dict(self, run_id): return {}
        async def get_run_iterations(self, run_id):
            return [{"id": 1, "outcome": "pass", "cost_usd": 0.1},
                    {"id": 2, "outcome": "backtesting", "cost_usd": 0.2}]
        async def get_milestone(self, run_id): return None

    monkeypatch.setattr(generator_routes, "_storage", Storage())
    app = FastAPI()
    app.include_router(generator_routes.router)
    with TestClient(app) as client:
        response = client.get("/api/generator/llm/runs")
    assert response.status_code == 200
    assert response.json()[0]["iterations_completed"] == 1
    assert response.json()[0]["total_cost_usd"] == pytest.approx(0.3)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome, expected", [
    ("backtesting", 1), ("in_progress", 1), ("prompting", 1), ("validating", 1),
    ("pass", 2), ("fail_validate", 2), ("duplicate", 2), ("skipped", 2),
    ("unknown", 2), (None, 1),
])
async def test_history_sqlite_http_iteration_outcomes(validated_storage, monkeypatch, outcome, expected):
    from httpx import ASGITransport, AsyncClient

    storage, run_id, _ = validated_storage
    monkeypatch.setattr(generator_routes, "_storage", storage)
    conn = storage._db._conn
    await conn.executemany(
        """INSERT INTO llm_iterations
           (run_id, iteration, cost_usd, strategy_name, created_at, outcome)
           VALUES (?, ?, ?, 'test', '2026-01-01', ?)""",
        [(run_id, 1, 0.1, 'pass'), (run_id, 2, 0.2, outcome)],
    )
    await conn.commit()
    app = FastAPI()
    app.include_router(generator_routes.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/generator/llm/runs")
    assert response.status_code == 200
    row = next(row for row in response.json() if row["run_id"] == run_id)
    assert row["iterations_completed"] == expected
    assert row["total_cost_usd"] == pytest.approx(0.3)


@pytest.mark.parametrize("config", [None, {"designer": "legacy"}])
def test_milestone_legacy_config_via_api(monkeypatch, config):
    class Storage:
        async def get_milestone(self, run_id): return {"run_id": run_id, "state": "VALIDATING"}
        async def get_run_config_dict(self, run_id): return config
        async def get_llm_run_config(self, run_id): raise KeyError(run_id)
        async def get_run_iterations(self, run_id): return []
        async def get_shortlist(self, run_id): return []
        async def get_validation_attempts(self, run_id): return []
        async def get_validated_candidate(self, run_id): return None

    monkeypatch.setattr(generator_routes, "_storage", Storage())
    app = FastAPI()
    app.include_router(generator_routes.router)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/api/generator/llm/milestones/run")
    assert response.status_code == 200
    assert all(response.json()[key] is None for key in (
        "provider", "model", "max_iterations", "total_cost_usd", "design_window", "holdout_window"
    ))


@pytest.mark.asyncio
@pytest.mark.parametrize("config_json", ['null', '{"designer": "legacy"}'])
async def test_milestone_stored_legacy_config_via_api(validated_storage, monkeypatch, config_json):
    storage, run_id, _ = validated_storage
    monkeypatch.setattr(generator_routes, "_storage", storage)
    await storage._db._conn.execute(
        "UPDATE generator_runs SET config_json=? WHERE run_id=?", (config_json, run_id)
    )
    await storage._db._conn.commit()
    app = FastAPI()
    app.include_router(generator_routes.router)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(f"/api/generator/llm/milestones/{run_id}")
    assert response.status_code == 200
    assert response.json()["provider"] is None and response.json()["model"] is None
    assert response.json()["design_window"] is None and response.json()["holdout_window"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_config", ["null", '{"designer":"legacy"}'])
async def test_milestone_http_tolerates_legacy_config_and_omits_partial_cost(
    validated_storage, monkeypatch, legacy_config
):
    from httpx import ASGITransport, AsyncClient

    storage, run_id, _ = validated_storage
    monkeypatch.setattr(generator_routes, "_storage", storage)
    conn = storage._db._conn
    await conn.execute(
        "UPDATE generator_runs SET config_json=? WHERE run_id=?", (legacy_config, run_id)
    )
    await conn.execute(
        """INSERT INTO llm_iterations
           (run_id, iteration, cost_usd, strategy_name, created_at, outcome, llm_audit_json)
           VALUES (?, 1, 0.125, 'priced', '2026-01-01', 'pass', ?)""",
        (run_id, '{"unpriced_repair_timeouts":1}'),
    )
    await conn.execute(
        """INSERT INTO llm_iterations
           (run_id, iteration, cost_usd, strategy_name, created_at, outcome)
           VALUES (?, 2, 0.25, 'provisional', '2026-01-01', 'backtesting')""",
        (run_id,),
    )
    await conn.commit()

    app = FastAPI()
    app.include_router(generator_routes.router)
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        dto = await client.get(f"/api/generator/llm/milestones/{run_id}")
        assert dto.status_code == 200
        assert dto.json()["state"] == "VALIDATED"
        assert dto.json().get("total_cost_usd") is None
        history = await client.get("/api/generator/llm/runs")
        assert history.status_code == 200
        row = next(row for row in history.json() if row["run_id"] == run_id)
        assert row.get("total_cost_usd") is None
        assert row["iterations_completed"] == 1


def test_idempotent_milestone_replay_keeps_milestone_run_type():
    assert generator_routes._idempotent_run_type(screening_milestone=True) == "milestone"
    assert generator_routes._idempotent_run_type(screening_milestone=False) == "llm"
