"""A provider failure where the LLM never answered must not be recorded as a parse failure.

Two real runs showed the defect: an HTTP 401 (invalid API key) and an HTTP 400
(credit balance too low) were both persisted as ``fail_parse``, so the funnel
counted them under ``parse`` and the real cause lived only in the worker log.
"""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from backend.generator.llm_designer.iterator import (
    StrategyIterator,
    classify_llm_request_failure,
    counts_toward_consecutive_failures,
    next_consecutive_failures,
)
from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome
from backend.generator.models import LLMRunConfig
from backend.generator.rejection_funnel import build_rejection_funnel
from backend.llm.exceptions import (
    LLMAPIError,
    LLMConfigError,
    LLMConnectionError,
    LLMInvalidResponseError,
    LLMRateLimitError,
    LLMTimeoutError,
)

_PROMPT_BUILDER = "backend.generator.llm_designer.prompt_builder.PromptBuilder"


class _FailingProvider:
    default_model = "mock-model"

    def __init__(self, exc: Exception) -> None:
        self._exc = exc
        self.calls = 0

    async def generate(self, request: Any) -> Any:
        self.calls += 1
        raise self._exc

    def count_tokens(self, text: str) -> int:
        return len(text) // 4


def _make_iterator(exc: Exception, stack: ExitStack) -> tuple[StrategyIterator, AsyncMock, _FailingProvider]:
    stack.enter_context(patch(f"{_PROMPT_BUILDER}._ensure_catalog_snapshot"))
    for method in ("_get_allowed_catalog", "_get_filtered_catalog_for_archetype"):
        stack.enter_context(
            patch(f"{_PROMPT_BUILDER}.{method}", return_value={"orderflow": [], "general": []})
        )
    storage = AsyncMock()
    provider = _FailingProvider(exc)
    iterator = StrategyIterator(
        run_config=LLMRunConfig(
            run_id="test-provider-failure",
            direction="LONG",
            trigger_timeframes=["5m"],
            context_timeframes=["4h"],
            backtest_mode="fast",
            date_from="2025-01-01",
            date_to="2025-01-10",
            max_iterations=1,
            indicator_filters={"modules": ["orderflow", "general"]},
            archetype="momentum_continuation",
        ),
        designer_config=DesignerConfig(provider="mock", model="mock-model", dry_run=True),
        storage=storage,
        provider=provider,
    )
    iterator._persist_rejected = AsyncMock()
    iterator._persist_iteration = AsyncMock()
    return iterator, storage, provider


def _run_one_iteration(iterator: StrategyIterator) -> Any:
    return asyncio.run(
        iterator._run_iteration(iteration=1, last_result=None, data_dir="data", output_dir="results")
    )


@pytest.mark.parametrize(
    "exc, outcome, transient",
    [
        (LLMConfigError("opencode_zen: API key invalida."), IterationOutcome.FAIL_PROVIDER, False),
        (LLMAPIError("credit balance too low", status_code=400, provider="anthropic"), IterationOutcome.FAIL_PROVIDER, False),
        (LLMAPIError("not found", status_code=404), IterationOutcome.FAIL_PROVIDER, False),
        (LLMAPIError("no status"), IterationOutcome.FAIL_PROVIDER, False),
        (LLMAPIError("server error", status_code=500), IterationOutcome.FAIL_PROVIDER, True),
        (LLMAPIError("bad gateway", status_code=502), IterationOutcome.FAIL_PROVIDER, True),
        (LLMRateLimitError("slow down", status_code=429), IterationOutcome.FAIL_PROVIDER, True),
        (LLMTimeoutError("timeout"), IterationOutcome.FAIL_PROVIDER, True),
        (LLMConnectionError("reset"), IterationOutcome.FAIL_PROVIDER, True),
        (LLMInvalidResponseError("malformed body"), IterationOutcome.FAIL_PARSE, False),
        (ValueError("unexpected"), IterationOutcome.FAIL_PARSE, False),
    ],
)
def test_classify_llm_request_failure(exc, outcome, transient):
    assert classify_llm_request_failure(exc) == (outcome, transient)
    from backend.generator.llm_designer.models import IterationResult
    result = IterationResult(iteration=1, outcome=outcome, transient_provider_error=transient)
    assert counts_toward_consecutive_failures(result) is (not transient)
    assert next_consecutive_failures(2, result) == (2 if transient else 3)


def test_billing_error_is_recorded_as_provider_failure_not_parse():
    exc = LLMAPIError("Solicitud invalida a Anthropic: credit balance is too low", status_code=400, provider="anthropic")
    with ExitStack() as stack:
        iterator, _storage, provider = _make_iterator(exc, stack)
        result = _run_one_iteration(iterator)

    assert provider.calls == 1
    assert result.outcome == IterationOutcome.FAIL_PROVIDER
    assert result.transient_provider_error is False
    assert result.error_msg == (
        "Provider error [LLMAPIError]: Solicitud invalida a Anthropic: credit balance is too low"
    )
    iterator._persist_iteration.assert_not_awaited()
    iterator._persist_rejected.assert_awaited_once()
    kwargs = iterator._persist_rejected.await_args.kwargs
    assert kwargs["rejection_layer"] == "provider"
    assert kwargs["rejection_details"] == result.error_msg
    assert kwargs["rejection_payload"] == {
        "error_type": "LLMAPIError",
        "status_code": 400,
        "provider": "anthropic",
    }
    funnel = build_rejection_funnel([{"outcome": result.outcome.value, "rejection_layer": "provider"}])
    stages = {stage["stage"]: stage for stage in funnel["stages"]}
    assert stages["llm_response"]["rejected"] == 1
    assert stages["parse"]["entered"] == 0


def test_config_error_is_recorded_as_provider_failure_and_still_aborts():
    exc = LLMConfigError("opencode_zen: API key invalida.")
    with ExitStack() as stack:
        iterator, _storage, _provider = _make_iterator(exc, stack)
        with pytest.raises(LLMConfigError):
            _run_one_iteration(iterator)

    iterator._persist_iteration.assert_not_awaited()
    iterator._persist_rejected.assert_awaited_once()
    kwargs = iterator._persist_rejected.await_args.kwargs
    assert kwargs["result"].outcome == IterationOutcome.FAIL_PROVIDER
    assert kwargs["rejection_layer"] == "provider"
    assert kwargs["rejection_details"] == "Provider error [LLMConfigError]: opencode_zen: API key invalida."


def test_config_error_abort_marks_run_failed_with_error_stop_reason():
    exc = LLMConfigError("opencode_zen: API key invalida.")
    with ExitStack() as stack:
        iterator, storage, _provider = _make_iterator(exc, stack)
        with pytest.raises(LLMConfigError):
            asyncio.run(iterator.run(data_dir="data", output_dir="results"))

    failed_calls = [
        call for call in storage.mark_run_completed.await_args_list
        if call.kwargs.get("final_status") == "failed"
    ]
    assert len(failed_calls) == 1
    assert failed_calls[0].kwargs["stop_reason"] == "error"


def test_transient_timeout_keeps_previous_provider_recording():
    exc = LLMTimeoutError("timeout", provider="anthropic")
    with ExitStack() as stack:
        iterator, _storage, _provider = _make_iterator(exc, stack)
        result = _run_one_iteration(iterator)

    assert result.outcome == IterationOutcome.FAIL_PROVIDER
    assert result.transient_provider_error is True
    assert result.error_msg == "Provider error [LLMTimeoutError]: timeout"
    iterator._persist_iteration.assert_not_awaited()
    assert iterator._persist_rejected.await_args.kwargs["rejection_layer"] == "provider"


def test_non_provider_exception_keeps_parse_recording():
    exc = ValueError("unexpected")
    with ExitStack() as stack:
        iterator, _storage, _provider = _make_iterator(exc, stack)
        result = _run_one_iteration(iterator)

    assert result.outcome == IterationOutcome.FAIL_PARSE
    assert result.transient_provider_error is False
    assert result.error_msg == "LLM error: unexpected"
    iterator._persist_rejected.assert_not_awaited()
    iterator._persist_iteration.assert_awaited_once()
