"""A parse failure must keep a bounded excerpt of what the model actually answered.

A real run returned 89 output tokens with no YAML: the iteration was stored as
``fail_parse`` with only the parser's error, so the answer that was paid for
could not be read back and the failure could not be diagnosed.
"""
from __future__ import annotations

import asyncio
from contextlib import ExitStack
from typing import Any
from unittest.mock import AsyncMock, patch

from backend.generator.llm_designer.iterator import (
    PARSE_FAILURE_EXCERPT_CHARS,
    StrategyIterator,
)
from backend.generator.llm_designer.models import DesignerConfig, IterationOutcome
from backend.generator.models import LLMRunConfig
from backend.llm.base import LLMResponse, LLMUsage

_PROMPT_BUILDER = "backend.generator.llm_designer.prompt_builder.PromptBuilder"


class _AnsweringProvider:
    default_model = "mock-model"

    def __init__(self, content: str) -> None:
        self._content = content

    async def generate(self, request: Any) -> LLMResponse:
        return LLMResponse(
            content=self._content,
            model="mock-model",
            provider="mock",
            usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            finish_reason="stop",
            raw_response={},
        )

    def count_tokens(self, text: str) -> int:
        return len(text) // 4


def _run_parse_failure(content: str) -> tuple[Any, AsyncMock]:
    with ExitStack() as stack:
        stack.enter_context(patch(f"{_PROMPT_BUILDER}._ensure_catalog_snapshot"))
        for method in ("_get_allowed_catalog", "_get_filtered_catalog_for_archetype"):
            stack.enter_context(
                patch(f"{_PROMPT_BUILDER}.{method}", return_value={"orderflow": [], "general": []})
            )
        iterator = StrategyIterator(
            run_config=LLMRunConfig(
                run_id="test-parse-excerpt",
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
            storage=AsyncMock(),
            provider=_AnsweringProvider(content),
        )
        iterator._persist_rejected = AsyncMock()
        iterator._persist_iteration = AsyncMock()
        result = asyncio.run(
            iterator._run_iteration(iteration=1, last_result=None, data_dir="data", output_dir="results")
        )
    return result, iterator._persist_rejected


def test_parse_failure_keeps_the_model_answer():
    answer = "I cannot design this strategy with the indicators provided."
    result, persist_rejected = _run_parse_failure(answer)

    assert result.outcome == IterationOutcome.FAIL_PARSE
    kwargs = persist_rejected.await_args.kwargs
    assert kwargs["rejection_layer"] == "parse"
    payload = kwargs["rejection_payload"]
    assert payload["error"] == result.error_msg
    assert payload["raw_response_excerpt"] == answer
    assert payload["raw_response_chars"] == len(answer)
    assert payload["raw_response_truncated"] is False


def test_parse_failure_excerpt_is_bounded():
    answer = "no yaml here " * 1000
    _result, persist_rejected = _run_parse_failure(answer)

    payload = persist_rejected.await_args.kwargs["rejection_payload"]
    assert payload["raw_response_excerpt"] == answer[:PARSE_FAILURE_EXCERPT_CHARS]
    assert payload["raw_response_chars"] == len(answer)
    assert payload["raw_response_truncated"] is True
