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
        (LLMAPIError("payment issue", status_code=400, provider="opencode_zen"), False),
        (LLMAPIError("Credit card billing address is invalid", status_code=400, provider="opencode_zen"), False),
        (LLMAPIError("out of credits", status_code=400, provider="opencode_zen"), True),
        (LLMAPIError("credit balance is too low", status_code=400, provider="opencode_zen"), True),
        (LLMAPIError("quota exceeded", status_code=400, provider="opencode_zen"), True),
        (LLMAPIError("insufficient_quota", status_code=400, provider="opencode_zen"), True),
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
                assert event["reason"] and event["at"] and event['phase'] == 'designer'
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


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['planner', 'repair'])
@pytest.mark.parametrize('mode', ['switch', 'disabled', 'unconfigured'])
async def test_secondary_request_credit_fallback(stage, mode, tmp_path, monkeypatch, caplog):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from backend.generator.features import GeneratorFeatures
    from backend.generator.llm_designer import iterator as module
    from backend.generator.llm_designer.hypothesis_planner import HypothesisPlanner
    from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome, IterationResult
    from backend.generator.models import LLMRunConfig
    from backend.llm import factory
    from backend.llm.base import LLMResponse, LLMUsage

    run = LLMRunConfig(run_id='secondary', strategy_brief='test', date_from='2026-01-01', date_to='2026-01-02', indicator_filters={'modules': ['general']}, catalog_snapshot={'allowed_catalog': {'general': []}})
    cfg = DesignerConfig(provider='opencode_zen', model='deepseek-v4.1-flash', provider_fallback='none' if mode == 'disabled' else 'openai', planner_mode='separate', features=GeneratorFeatures(hypothesis_planner_v1=stage == 'planner'))
    zen, openai, storage = MagicMock(), MagicMock(), MagicMock()
    zen.default_model = 'deepseek-v4.1-flash'
    zen.generate = AsyncMock(side_effect=LLMAPIError('payment required', status_code=402, provider='opencode_zen'))
    openai.generate = AsyncMock(return_value=LLMResponse(content='bad', model='gpt-6.1-sol', provider='openai', usage=LLMUsage(prompt_tokens=2, completion_tokens=3, estimated_cost_usd=.01)))
    storage.get_run_config_dict = AsyncMock(return_value={})
    storage.merge_run_config_json = AsyncMock()
    storage.save_rejected_strategy = AsyncMock()
    storage.save_llm_iteration = AsyncMock()
    monkeypatch.setattr(factory, 'list_available_providers', lambda: [{'provider': 'openai', 'configured': mode != 'unconfigured'}])
    monkeypatch.setattr(module, 'get_provider', MagicMock(return_value=openai))
    it = module.StrategyIterator(run, cfg, storage, zen, hypothesis_planner=HypothesisPlanner(zen, max_retries=0))
    if stage == 'planner':
        result = await it._run_iteration(1, None, str(tmp_path), str(tmp_path))
    else:
        issue = SimpleNamespace(rule_id='R02', message='bad', offending_indicators=[], details={})
        monkeypatch.setattr(module, 'validate_strategy_for_archetype', lambda **kw: SimpleNamespace(is_valid=False, errors=[issue]))
        result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_PARSE)
        _, result, _ = await it._run_semantic_validation_with_retry({}, result, 1, 0, 0, 0, 0, run.run_id)
    if mode == 'switch':
        openai.generate.assert_awaited_once()
        assert openai.generate.await_args.args[0].model == 'gpt-6.1-sol'
        event = storage.merge_run_config_json.await_args.args[1]['provider_fallback_event']
        assert event['iteration'] == 1 and event['reason'] == 'credit_exhaustion'
        assert event['phase'] == stage
        assert 'switched to openai' in caplog.text
        assert result.cost_usd == pytest.approx(.01)
    else:
        openai.generate.assert_not_awaited()
        assert result.outcome == IterationOutcome.FAIL_PROVIDER
        storage.merge_run_config_json.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(('provider_name', 'error'), [
    ('opencode_zen', LLMAPIError('payment required', status_code=402, provider='opencode_zen')),
    ('openai', LLMAPIError('openai: sin saldo o cuota (HTTP 429). You exceeded your current quota', status_code=429, provider='openai')),
    ('anthropic', LLMAPIError('Solicitud invalida a Anthropic: credit balance is too low', status_code=400, provider='anthropic')),
])
async def test_last_iteration_repair_credit_stops_run(tmp_path, monkeypatch, provider_name, error):
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from backend.generator.llm_designer import iterator as module
    from backend.generator.llm_designer.hypothesis_planner import PlannerResult
    from backend.generator.llm_designer.models import IterationOutcome, StopReason
    from backend.tests.generator.test_hypothesis_planner_iterator import setup_iterator
    from backend.tests.generator.test_structured_iterator import _enable_structured, _valid_draft_json

    it, provider, _, storage = setup_iterator(False, 'off', PlannerResult())
    _enable_structured(it)
    it._cfg.provider = provider_name
    it._cfg.provider_fallback = 'none'
    it._run.max_iterations = 3
    draft, _ = _valid_draft_json()
    names = [c['indicator'] for group in ('required_conditions', 'optional_conditions') for c in json.loads(draft)[group]]
    it._structured_adapter().allowed_catalog = {'general': names}
    response = provider.generate.return_value
    response.content = draft
    provider.generate.side_effect = [item for _ in range(3) for item in (response, error)]
    storage.get_run_config_dict = AsyncMock(return_value={})
    storage.merge_run_config_json = AsyncMock()
    storage.update_run_stats = AsyncMock()
    storage.mark_run_completed = AsyncMock()
    issue = SimpleNamespace(rule_id='R02', message='bad', offending_indicators=[], details={})
    monkeypatch.setattr(module, 'validate_strategy_for_archetype', lambda **kw: SimpleNamespace(is_valid=False, errors=[issue]))
    summary = await it.run(str(tmp_path), str(tmp_path))
    # Exhausted quota stops at once (retrying cannot help): one design + one repair call.
    assert [item.outcome for item in summary.iterations] == [IterationOutcome.FAIL_PROVIDER]
    assert summary.stop_reason == StopReason.PROVIDER_UNAVAILABLE
    assert provider.generate.await_count == 2
    assert all(call.kwargs['outcome'] == 'fail_provider' for call in storage.save_rejected_strategy.await_args_list)


@pytest.mark.asyncio
async def test_repair_credit_at_budget_does_not_retry_and_stops(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from backend.generator.llm_designer import iterator as module
    from backend.generator.llm_designer.hypothesis_planner import PlannerResult
    from backend.generator.llm_designer.models import StopReason
    from backend.llm import factory
    from backend.llm.base import LLMUsage
    from backend.tests.generator.test_hypothesis_planner_iterator import setup_iterator
    from backend.tests.generator.test_structured_iterator import _enable_structured, _valid_draft_json

    it, provider, _, storage = setup_iterator(False, 'off', PlannerResult())
    _enable_structured(it)
    it._cfg.provider = 'opencode_zen'
    it._cfg.provider_fallback = 'openai'
    it._cfg.max_budget_usd = 1.0
    it._run.max_iterations = 1
    draft, _ = _valid_draft_json()
    names = [c['indicator'] for group in ('required_conditions', 'optional_conditions') for c in json.loads(draft)[group]]
    it._structured_adapter().allowed_catalog = {'general': names}
    response = provider.generate.return_value
    response.content = draft
    error = LLMAPIError('payment required', status_code=402, provider='opencode_zen')
    error.usage = LLMUsage(prompt_tokens=1, completion_tokens=1, estimated_cost_usd=.8)
    provider.generate.side_effect = [response, error]
    openai = MagicMock()
    from backend.llm.base import LLMResponse
    openai.generate = AsyncMock(return_value=LLMResponse(content='bad', model='gpt-6.1-sol', provider='openai'))
    monkeypatch.setattr(module, 'get_provider', MagicMock(return_value=openai))
    monkeypatch.setattr(factory, 'list_available_providers', lambda: [{'provider': 'openai', 'configured': True}])
    storage.get_run_config_dict = AsyncMock(return_value={})
    storage.merge_run_config_json = AsyncMock()
    storage.update_run_stats = AsyncMock()
    storage.mark_run_completed = AsyncMock()
    issue = SimpleNamespace(rule_id='R02', message='bad', offending_indicators=[], details={})
    monkeypatch.setattr(module, 'validate_strategy_for_archetype', lambda **kw: SimpleNamespace(is_valid=False, errors=[issue]))
    summary = await it.run(str(tmp_path), str(tmp_path))
    # Budget reached → no paid fallback retry; Zen has no credits → the provider is the stop cause.
    assert summary.stop_reason == StopReason.PROVIDER_UNAVAILABLE
    assert summary.total_cost_usd == pytest.approx(1.0)
    openai.generate.assert_not_awaited()
    assert not any('provider_fallback_event' in call.args[1] for call in storage.merge_run_config_json.await_args_list)
