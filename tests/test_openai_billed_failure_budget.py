"""Billed provider failures must reach the Generator run budget."""
import asyncio
from contextlib import ExitStack
import pytest
from backend.llm.base import LLMUsage
from backend.llm.exceptions import LLMAPIError, LLMResponseError
from backend.generator.llm_designer.models import IterationOutcome
from test_llm_provider_failure_recording import _make_iterator


def test_billed_failure_is_persisted_and_stops_run_at_budget():
    exc = LLMResponseError("openai: incomplete", provider="openai", reason="incomplete",
        usage=LLMUsage(prompt_tokens=1000, completion_tokens=500,
                       total_tokens=1500, estimated_cost_usd=0.007))
    with ExitStack() as stack:
        iterator, storage, provider = _make_iterator(exc, stack)
        iterator._run.max_iterations = 5
        iterator._cfg.max_budget_usd = 0.005
        summary = asyncio.run(iterator.run(data_dir="data", output_dir="results"))
    assert provider.calls == 1
    assert summary.total_cost_usd == pytest.approx(0.007)
    assert summary.stop_reason == "budget_exceeded"
    persisted = iterator._persist_rejected.await_args.kwargs["result"]
    assert persisted.outcome == IterationOutcome.FAIL_PROVIDER
    assert persisted.prompt_tokens == 1000
    assert persisted.completion_tokens == 500
    assert persisted.cost_usd == pytest.approx(0.007)


def test_billed_semantic_retry_preserves_original_and_retry_cost():
    import time
    from types import SimpleNamespace
    from unittest.mock import Mock, patch
    from backend.generator.llm_designer.models import IterationResult
    from backend.llm.base import LLMMessage, LLMRequest, LLMRole
    exc = LLMResponseError("openai: incomplete", provider="openai", reason="incomplete",
                          usage=LLMUsage(1000, 500, 1500, 0.007))
    with ExitStack() as stack:
        iterator, _, provider = _make_iterator(exc, stack)
        iterator._semantic_catalog = {"synthetic": {}}
        iterator._prompt_builder.build_semantic_retry_request = Mock(
            return_value=LLMRequest(messages=[LLMMessage(LLMRole.USER, "repair")]))
        issue = SimpleNamespace(rule_id="R02", message="invalid",
                                offending_indicators=[], details={})
        validation = SimpleNamespace(is_valid=False, errors=[issue])
        result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_VALIDATE,
                                 prompt_tokens=10, completion_tokens=20, cost_usd=0.001)
        with patch("backend.generator.llm_designer.iterator.validate_strategy_for_archetype",
                   return_value=validation):
            _, result, stopped = asyncio.run(iterator._run_semantic_validation_with_retry(
                yaml_dict={"name": "original"}, result=result, iteration=1,
                t0=time.time(), t_llm_call=0, t_parse=0, t_validate=0,
                run_id=iterator._run.run_id, max_retries=1))
    assert provider.calls == 1
    assert stopped
    assert result.cost_usd == pytest.approx(0.008)
    assert result.prompt_tokens == 1010
    assert result.completion_tokens == 520


@pytest.mark.parametrize('timed_out', [False, True, 'recovered'])
def test_semantic_retry_accounting_reaches_storage(timed_out):
    import json
    import time
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock, patch
    from backend.generator.llm_designer.iterator import StrategyIterator
    from backend.generator.llm_designer.models import IterationResult
    from backend.llm.base import LLMMessage, LLMRequest, LLMRole
    from backend.llm.exceptions import LLMTimeoutError
    exc = (LLMTimeoutError('repair timed out', provider='openai') if timed_out is True else
           LLMResponseError('openai: incomplete', provider='openai', reason='incomplete',
                            usage=LLMUsage(1000, 500, 1500, 0.007)))
    with ExitStack() as stack:
        iterator, storage, provider = _make_iterator(exc, stack)
        if timed_out == 'recovered':
            from backend.llm.retry import with_retry
            stack.enter_context(patch('backend.llm.retry.asyncio.sleep', new_callable=AsyncMock))
            attempts = AsyncMock(side_effect=[LLMTimeoutError('first attempt'), exc])

            async def generate(_):
                return await with_retry(attempts)

            provider.generate = generate
        iterator._persist_iteration = StrategyIterator._persist_iteration.__get__(iterator)
        iterator._semantic_catalog = {"synthetic": {}}
        iterator._prompt_builder.build_semantic_retry_request = Mock(
            return_value=LLMRequest(messages=[LLMMessage(LLMRole.USER, "repair")]))
        issue = SimpleNamespace(rule_id="R02", message="invalid",
                                offending_indicators=[], details={})
        result = IterationResult(iteration=1, outcome=IterationOutcome.FAIL_VALIDATE,
                                 prompt_tokens=10, completion_tokens=20, cost_usd=0.001)
        with patch("backend.generator.llm_designer.iterator.validate_strategy_for_archetype",
                   return_value=SimpleNamespace(is_valid=False, errors=[issue])):
            _, result, stopped = asyncio.run(iterator._run_semantic_validation_with_retry(
                yaml_dict={"name": "original"}, result=result, iteration=1,
                t0=time.time(), t_llm_call=0, t_parse=0, t_validate=0,
                run_id=iterator._run.run_id, max_retries=1))
    assert stopped
    storage.save_llm_iteration.assert_awaited_once()
    row = storage.save_llm_iteration.await_args.kwargs
    audit = json.loads(row['audit_blob'] or '{}')
    assert audit.get('unpriced_repair_timeouts', 0) == int(bool(timed_out))
    if timed_out is True:
        assert row['cost_usd'] == pytest.approx(0.001)
        assert (row['tokens_in'], row['tokens_out']) == (10, 20)
    else:
        assert row['cost_usd'] == pytest.approx(0.008)
        assert (row['tokens_in'], row['tokens_out']) == (1010, 520)
