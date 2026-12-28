"""Independent S2 provider-to-budget/storage regression probes."""
import asyncio
import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from conftest import configure_prompt_builder_stub

from backend.generator.llm_designer import iterator as it
from backend.generator.llm_designer.models import DesignerConfig
from backend.generator.models import LLMRunConfig
from backend.llm import openai_provider as op
from backend.llm.base import LLMMessage, LLMRequest, LLMRole
from backend.llm.cost_tracker import SessionCostTracker
from backend.llm.exceptions import LLMConfigError, LLMResponseError


def request(**kwargs):
    return LLMRequest(
        messages=[LLMMessage(LLMRole.USER, "offline probe")], **kwargs
    )


def payload(kind, inp=417, out=612):
    blocks = {
        "ok": [{"type": "output_text", "text": "name: probe\nexit_config: {}\n"}],
        "incomplete": [{"type": "output_text", "text": "name: partial\n"}],
        "refusal": [{"type": "refusal", "refusal": "not allowed"}],
        "empty": [],
    }
    return {
        "status": "incomplete" if kind == "incomplete" else "completed",
        "incomplete_details": {"reason": "max_output_tokens"},
        "output": [{"type": "message", "content": blocks[kind]}],
        "usage": {"input_tokens": inp, "output_tokens": out},
    }


async def provider_for(bodies, seen):
    provider = op.OpenAIProvider(api_key="offline-placeholder")
    await provider.close()

    def reply(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json=next(bodies))

    provider._client = httpx.AsyncClient(
        transport=httpx.MockTransport(reply)
    )
    return provider


def make_loop(monkeypatch, provider, budget):
    builder = NS(
        strategy_brief_context="",
        current_archetype="momentum_continuation",
        build_request=lambda **kw: request(max_tokens=612),
        build_semantic_retry_request=lambda **kw: request(max_tokens=612),
    )
    monkeypatch.setattr(it, "PromptBuilder", lambda *a, **kw: configure_prompt_builder_stub(builder))
    storage = AsyncMock()
    obj = it.StrategyIterator(
        LLMRunConfig(
            run_id="independent-probe",
            max_iterations=4,
            date_from="2025-02-01",
            date_to="2025-02-03",
        ),
        DesignerConfig(max_budget_usd=budget, provider="openai"),
        storage,
        provider,
    )
    obj._persist_nearmiss_to_memory = Mock()
    return obj, storage


@pytest.mark.parametrize("kind", ["incomplete", "refusal", "empty"])
def test_billed_failure_reaches_budget_and_storage(monkeypatch, kind):
    async def check():
        tracker = SessionCostTracker()
        monkeypatch.setattr(op, "cost_tracker", tracker)
        seen = []
        provider = await provider_for(
            iter([payload(kind), payload(kind)]), seen
        )
        try:
            with pytest.raises(LLMResponseError) as caught:
                await provider.generate(request())
            assert tracker.total_calls() == 1
            assert tracker.total_cost() == pytest.approx(.006954)
            expected = {
                "incomplete": (
                    "openai: respuesta incompleta "
                    "(status=incomplete, reason=max_output_tokens); "
                    "max_tokens incluye razonamiento, subi el limite si se agoto."
                ),
                "refusal": (
                    "openai: respuesta rechazada por el proveedor (refusal)."
                ),
                "empty": (
                    "openai: respuesta sin texto de salida "
                    "(status=completed, incomplete_reason=max_output_tokens). "
                    "Si el motivo es max_output_tokens, subi max_tokens: "
                    "el limite incluye los tokens de razonamiento."
                ),
            }[kind]
            assert str(caught.value) == expected
            worst = it._request_attempt_cost(provider, request(max_tokens=612))
            obj, storage = make_loop(monkeypatch, provider, worst + .006954 / 2)
            summary = await obj.run()
            result, = summary.iterations
            assert result.outcome.value == "fail_provider"
            assert not result.transient_provider_error
            assert result.error_msg == (
                "Provider error [LLMResponseError]: " + expected
            )
            assert summary.stop_reason.value == "budget_reservation_exhausted"
            assert (summary.total_iterations, summary.failed_count) == (1, 1)
            assert (
                summary.total_prompt_tokens,
                summary.total_completion_tokens,
            ) == (417, 612)
            assert summary.total_cost_usd == pytest.approx(.006954)
            assert summary.to_dict()["total_tokens"] == 1029
            row = storage.save_rejected_strategy.await_args.kwargs
            assert (row["tokens_in"], row["tokens_out"]) == (417, 612)
            assert row["cost_usd"] == pytest.approx(.006954)
            assert row["rejection_layer"] == "provider"
            assert json.loads(row["rejection_details"])["summary"] == (
                result.error_msg
            )
            assert len(seen) == tracker.total_calls() == 2
        finally:
            await provider.close()

    asyncio.run(check())


@pytest.mark.parametrize("kind", ["incomplete", "refusal", "empty"])
def test_semantic_retry_cost_is_additive_end_to_end(monkeypatch, kind):
    async def check():
        seen = []
        provider = await provider_for(
            iter([payload("ok", 37, 41), payload(kind)]), seen
        )
        tracker = SessionCostTracker()
        monkeypatch.setattr(op, "cost_tracker", tracker)
        worst = it._request_attempt_cost(provider, request(max_tokens=612))
        obj, storage = make_loop(monkeypatch, provider, worst + .000484 + .006954 / 2)
        obj._semantic_catalog = {"probe": {}}
        obj._parser.parse = Mock(return_value=NS(
            success=True,
            reasoning="",
            audit_blob="",
            yaml_raw="name: probe",
            yaml_content="name: probe",
            yaml_dict={"name": "probe", "exit_config": {}},
        ))
        monkeypatch.setattr(
            "backend.signals.strategy_validator."
            "autocorrect_modules_from_catalog",
            lambda value: ([], []),
        )
        monkeypatch.setattr(
            it, "validate_strategy_dict_with_catalog",
            lambda *a, **kw: [],
        )
        issue = NS(
            rule_id="R02", message="probe conflict",
            offending_indicators=[], details={},
        )
        monkeypatch.setattr(
            it, "validate_strategy_for_archetype",
            lambda **kw: NS(is_valid=False, errors=[issue]),
        )
        try:
            summary = await obj.run()
            result, = summary.iterations
            assert result.outcome.value == "fail_validate"
            assert "retry del LLM falló" in result.error_msg
            assert len(seen) == tracker.total_calls() == 2
            assert summary.stop_reason.value == "budget_reservation_exhausted"
            assert summary.total_cost_usd == pytest.approx(.007438)
            assert tracker.total_cost() == pytest.approx(.007438)
            assert (
                summary.total_prompt_tokens,
                summary.total_completion_tokens,
            ) == (454, 653)
            for method in (
                storage.save_llm_iteration,
                storage.save_rejected_strategy,
            ):
                row = method.await_args.kwargs
                assert row["cost_usd"] == pytest.approx(.007438)
                assert (row["tokens_in"], row["tokens_out"]) == (454, 653)
        finally:
            await provider.close()

    asyncio.run(check())


@pytest.mark.parametrize("model", [
    "gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol",
    "gpt-6.1-sol", "gpt-6-astra", "gpt-6.1-terra",
    "gpt-6-sol", "gpt-6-luna",
])
def test_explicit_temperature_warned_and_omitted(monkeypatch, model):
    async def check():
        seen = []
        provider = await provider_for(iter([payload("ok")]), seen)
        warning = Mock()
        monkeypatch.setattr(op.logger, "warning", warning)
        try:
            answer = await provider.generate(request(
                model=model, temperature=.93, stop_sequences=[]
            ))
            assert answer.content.startswith("name: probe")
            assert seen[0]["model"] == model
            assert "temperature" not in seen[0]
            warning.assert_called_once_with(
                "openai: temperature no soportada por %s; se omite.",
                model,
            )
        finally:
            await provider.close()

    asyncio.run(check())


@pytest.mark.parametrize("stops", [["END"], [""]])
def test_nonempty_stop_list_rejected_before_http(monkeypatch, stops):
    async def check():
        seen = []
        provider = await provider_for(iter([]), seen)
        tracker = SessionCostTracker()
        monkeypatch.setattr(op, "cost_tracker", tracker)
        try:
            with pytest.raises(LLMConfigError) as error:
                await provider.generate(request(stop_sequences=stops))
            assert str(error.value) == (
                "openai: stop_sequences no esta soportado por la Responses API; "
                "quitalo de la solicitud o usa otro provider"
            )
            assert seen == []
            assert tracker.total_calls() == 0
        finally:
            await provider.close()

    asyncio.run(check())
