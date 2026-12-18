import pytest
import yaml
from unittest.mock import AsyncMock, MagicMock
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from backend.api import generator_routes as routes
from backend.generator.models import LLMRunConfig
from backend.tests.generator.test_embedded_planner import setup

DEFAULT_MAKER = {
    "entry_order": "limit", "entry_offset_bps": 2.0,
    "entry_timeout_seconds": 300, "tp_order": "limit_post_only",
}


@pytest.mark.parametrize("endpoint", ["run", "llm/runs", "llm/milestones"])
@pytest.mark.parametrize(("field", "value", "message"), [
    ("entry_offset_bps", 1001, "execution.entry_offset_bps must be <= 1000"),
    ("entry_timeout_seconds", True, "execution.entry_timeout_seconds must be an integer > 0"),
    ("entry_timeout_seconds", 0, "execution.entry_timeout_seconds must be an integer > 0"),
    ("tp_order", "market", "execution.tp_order must be 'limit' or 'limit_post_only'"),
])
@pytest.mark.asyncio
async def test_bad_execution_is_rejected_before_launch(endpoint, field, value, message, monkeypatch):
    app = FastAPI()
    app.include_router(routes.router)
    monkeypatch.setattr(routes, "_current_run_id", None)
    monkeypatch.setattr(routes, "_get_storage", lambda: pytest.fail("invalid request reached storage"))
    execution = {"entry_order": "limit", field: value}
    body = {"execution": execution} if endpoint == "run" else {
        "strategy_brief": "scalp", "run_config": {"execution": execution},
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(f"/api/generator/{endpoint}", json=body)
    assert response.status_code == 422, response.text
    error, = response.json()["detail"]
    assert error["loc"] == (["body", "execution"] if endpoint == "run" else ["body", "run_config", "execution"])
    assert error["msg"] == f"Value error, {message}"
    assert routes._current_run_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize("maker", [True, False])
async def test_operator_config_round_trips_into_final_preview_without_changing_request(tmp_path, maker, monkeypatch):
    monkeypatch.setenv("RTB_LLM_LOGS_ROOT", str(tmp_path))
    monkeypatch.setattr("backend.signals.strategy_validator.autocorrect_modules_from_catalog", lambda _: ([], []))
    monkeypatch.setattr("backend.generator.llm_designer.iterator.find_unsupported_nautilus_indicators", lambda *a, **k: [])

    def preview():
        iterator, provider, _, _ = setup()
        iterator._run.direction = "LONG"
        iterator._cfg.dry_run = True
        iterator._validate_strategy = MagicMock(return_value=[])
        iterator._run_semantic_validation_with_retry = AsyncMock(side_effect=lambda **kw: (kw["yaml_dict"], kw["result"], False))
        iterator._run.exit_constraints = {}
        return iterator, provider

    iterator, provider = preview()
    payload = {"entry_order": "limit"} if maker else {"entry_order": "market"}
    body = routes.LLMRunBody(strategy_brief="scalp", run_config={"execution": payload})
    route_config = routes._build_llm_run_config(body, "test")
    persisted = route_config.to_db_dict()
    assert persisted.get("execution") == (DEFAULT_MAKER if maker else None)
    iterator._run.execution = LLMRunConfig.from_db_row({"config_json": persisted}).execution
    result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    actual_request = provider.generate.await_args.args[0]
    baseline, base_provider = preview()
    base_result = await baseline._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome.value == base_result.outcome.value == "skipped"
    assert actual_request == base_provider.generate.await_args.args[0]
    if maker:
        parsed = yaml.safe_load(result.yaml_content)
        assert parsed.pop("execution") == DEFAULT_MAKER
        assert parsed == yaml.safe_load(base_result.yaml_content)
    else:
        assert result.yaml_content == base_result.yaml_content


def test_signals_only_iteration_does_not_invent_underlying_market_metrics():
    iterator, *_ = setup()
    evidence = {"execution_ignored": "maker", "entry_signal_count": 8}
    metrics, outcome = iterator._fitness_row_to_iteration_result({
        "result_class": "SCREENING", "fitness_json": {"screening_evidence": evidence},
        "passes_filters": 1, "net_profit": None, "total_trades": None,
    })
    assert metrics == {"result_class": "SCREENING", "screening_evidence": evidence, "entry_signal_count": 8}
    assert outcome.passes_filters
