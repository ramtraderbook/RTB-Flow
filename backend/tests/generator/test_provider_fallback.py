"""Zen credit exhaustion must be distinguished from transient failures."""
from __future__ import annotations

import pytest

from backend.generator.llm_designer.provider_fallback import is_credit_exhaustion
from backend.llm.exceptions import LLMAPIError, LLMConfigError, LLMRateLimitError, LLMTimeoutError


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (LLMAPIError("payment required", status_code=402, provider="opencode_zen"), True),
        (LLMAPIError("INSUFFICIENT BALANCE", status_code=400, provider="opencode_zen"), True),
        (LLMAPIError("credit exhausted", status_code=403, provider="opencode_zen"), True),
        (LLMAPIError("quota depleted", status_code=400, provider="opencode_zen"), True),
        (LLMAPIError("Billing address is invalid", status_code=400, provider="opencode_zen"), False),
        (LLMAPIError("payment issue", status_code=400, provider="opencode_zen"), True),
        (LLMAPIError("unauthorized", status_code=401, provider="opencode_zen"), False),
        (LLMAPIError("forbidden", status_code=403, provider="opencode_zen"), False),
        (LLMAPIError("credit", status_code=500, provider="opencode_zen"), False),
        (LLMRateLimitError("quota", status_code=429, provider="opencode_zen"), False),
        (LLMTimeoutError("credit", provider="opencode_zen"), False),
        (LLMAPIError("credit", status_code=402, provider="openai"), False),
        (LLMAPIError("credit", provider="opencode_zen"), False),
        (LLMConfigError("opencode_zen: API key invalida. insufficient credits"), True),
        (LLMConfigError("opencode_zen: API key invalida. invalid key"), False),
        (LLMConfigError("openai: insufficient credit"), False),
    ],
)
def test_credit_exhaustion(error, expected):
    assert is_credit_exhaustion(error) is expected


@pytest.mark.parametrize(("status", "message", "expected"), [
    (401, "Model is disabled due to insufficient credits", True),
    (401, "Invalid API key", False),
    (400, "Billing address is invalid", False),
    (402, "Payment required", True),
])
def test_real_zen_error_classification(status, message, expected):
    import httpx
    from backend.llm.opencode_zen_provider import OpenCodeZenProvider

    response = httpx.Response(status, json={"error": {"message": message}})
    with pytest.raises((LLMConfigError, LLMAPIError)) as raised:
        OpenCodeZenProvider._raise_for_status(None, response)
    assert is_credit_exhaustion(raised.value) is expected


def test_body_and_loader_roundtrip():
    from pydantic import ValidationError
    from backend.api.generator_routes import LLMRunBody, _build_designer_config
    from backend.generator.designer_config_loader import designer_config_from_payload

    body = LLMRunBody(strategy_brief="test", designer={"provider_fallback": "none"})
    assert _build_designer_config(body).provider_fallback == "none"
    assert designer_config_from_payload(body.designer.model_dump(), "run").provider_fallback == "none"
    assert LLMRunBody(strategy_brief="test").designer.provider_fallback == "openai"
    with pytest.raises(ValidationError):
        LLMRunBody(strategy_brief="test", designer={"provider_fallback": "wrong"})


def test_preflight_fallback(monkeypatch):
    from backend.api import generator_routes as routes
    from backend.llm import factory
    monkeypatch.setattr(factory, "list_available_providers", lambda: [
        {"provider": "openai", "configured": True},
        {"provider": "opencode_zen", "configured": True},
    ])
    monkeypatch.setattr(routes, "_ensure_nautilus_cache_coverage_or_400", lambda *a, **kw: None)
    monkeypatch.setattr(routes, "_preflight_launch_checks", lambda body: {
        "milestone_configured": True, "engine_available": True,
        "run_in_progress": None, "config_errors": [],
    })
    body = routes.LLMRunBody(strategy_brief="test", designer={"provider_fallback": "none"})
    assert routes.llm_launch_preflight(body)["provider_fallback"] == {
        "mode": "none", "target": "openai/gpt-6.1-sol", "configured": True,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["switch", "disabled", "unconfigured", "server", "rate", "timeout", "auth", "credit401"])
async def test_iteration_fallback(tmp_path, monkeypatch, kind):
    from unittest.mock import AsyncMock, MagicMock
    from backend.generator.llm_designer import iterator as module
    from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome
    from backend.generator.llm_designer.hypothesis_planner import HypothesisPlanner
    from backend.generator.models import LLMRunConfig
    from backend.generator.storage import GeneratorStorage
    from backend.storage.database import Database
    from backend.llm.base import LLMResponse, LLMUsage
    from backend.llm import factory

    db = Database(str(tmp_path / "generator.db"))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        run = LLMRunConfig(run_id="fallback", strategy_brief="test", date_from="2026-01-01", date_to="2026-01-10", max_iterations=2, indicator_filters={"modules": ["general"]}, catalog_snapshot={"allowed_catalog": {"general": []}})
        await storage.save_llm_run(run)
        errors = {
            "server": LLMAPIError("credit", status_code=500, provider="opencode_zen"),
            "rate": LLMRateLimitError("quota", status_code=429, provider="opencode_zen"),
            "timeout": LLMTimeoutError("timeout", provider="opencode_zen"),
            "auth": LLMConfigError("opencode_zen: API key invalida. invalid key"),
            "credit401": LLMConfigError("opencode_zen: API key invalida. insufficient credits"),
        }
        zen = MagicMock()
        zen.default_model = "deepseek-v4.1-flash"
        zen_error = errors.get(kind, LLMAPIError("payment required", status_code=402, provider="opencode_zen"))
        zen_response = LLMResponse(content="not yaml", model="deepseek-v4.1-flash", provider="opencode_zen", usage=LLMUsage(prompt_tokens=100, completion_tokens=50, estimated_cost_usd=.0001))
        zen.generate = AsyncMock(side_effect=[zen_response, zen_error] if kind in ("switch", "credit401") else zen_error)
        openai = MagicMock()
        openai.generate = AsyncMock(return_value=LLMResponse(content="not yaml", model="gpt-6.1-sol", provider="openai", usage=LLMUsage(prompt_tokens=100, completion_tokens=50, estimated_cost_usd=.0007)))
        monkeypatch.setattr(factory, "list_available_providers", lambda: [{"provider": "openai", "configured": kind != "unconfigured"}])
        factory_call = MagicMock(return_value=openai)
        monkeypatch.setattr(module, "get_provider", factory_call)
        cfg = DesignerConfig(provider="opencode_zen", model="deepseek-v4.1-flash", provider_fallback="none" if kind == "disabled" else "openai")
        it = module.StrategyIterator(run, cfg, storage, zen)
        planner = HypothesisPlanner(zen, max_retries=0)
        it._hypothesis_planner = planner
        if kind == "auth":
            with pytest.raises(LLMConfigError):
                await it._run_iteration(1, None, str(tmp_path), str(tmp_path))
        else:
            first = await it._run_iteration(1, None, str(tmp_path), str(tmp_path))
            if kind in ("switch", "credit401"):
                assert first.outcome == IterationOutcome.FAIL_PARSE
                assert first.cost_usd == pytest.approx(.0001)
                second = await it._run_iteration(2, first, str(tmp_path), str(tmp_path))
                third = await it._run_iteration(3, second, str(tmp_path), str(tmp_path))
                assert second.outcome == third.outcome == IterationOutcome.FAIL_PARSE
                assert second.cost_usd == third.cost_usd == pytest.approx(.0007)
                assert zen.generate.await_count == 2 and openai.generate.await_count == 2
                assert [call.args[0].model for call in openai.generate.await_args_list] == ["gpt-6.1-sol"] * 2
                assert planner.provider is openai
                planned = await planner.plan_brief({"direction": "BOTH", "archetypes": [], "strategy_brief": "test"}, None, {}, [])
                assert planned.cost_usd == pytest.approx(.0007)
                assert openai.generate.await_count == 3 and zen.generate.await_count == 2
                config = await storage.get_run_config_dict("fallback")
                event = config["provider_fallback_event"]
                assert (event["from_provider"], event["from_model"], event["to_provider"], event["to_model"], event["iteration"]) == ("opencode_zen", "deepseek-v4.1-flash", "openai", "gpt-6.1-sol", 2)
                assert event["reason"] and event["at"]
                rows = await storage.get_run_iterations("fallback")
                assert len(rows) == 3
                assert [row["cost_usd"] for row in rows] == pytest.approx([.0001, .0007, .0007])
                factory_call.assert_called_once_with("openai", model="gpt-6.1-sol")
            else:
                assert first.outcome == IterationOutcome.FAIL_PROVIDER
        if kind not in ("switch", "credit401"):
            assert not openai.generate.await_count
            assert "provider_fallback_event" not in await storage.get_run_config_dict("fallback")
    finally:
        await db.close()
