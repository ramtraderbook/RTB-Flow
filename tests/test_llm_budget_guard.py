"""Per-attempt reservation through the public retry interface."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from backend.llm.base import LLMUsage
from backend.llm.exceptions import LLMTimeoutError
from backend.llm.retry import with_retry, retry_llm


def test_retry_refuses_before_next_attempt_and_charges_unknown_timeout():
    from backend.llm.budget_guard import BudgetGuard, BudgetReservationExhausted
    guard = BudgetGuard(cap_usd=1.5)
    call = AsyncMock(side_effect=LLMTimeoutError('timeout'))
    async def run():
        with patch('backend.llm.retry.asyncio.sleep', new_callable=AsyncMock):
            with pytest.raises(BudgetReservationExhausted):
                await with_retry(call, guard=guard, worst_case=lambda: 1.0)
    asyncio.run(run())
    assert call.await_count == 1
    assert guard.accounted_usd == 1.0


def test_reported_usage_settles_once_and_next_call_is_refused():
    from backend.llm.budget_guard import BudgetGuard, BudgetReservationExhausted
    guard = BudgetGuard(cap_usd=1.5)
    call = AsyncMock(return_value=SimpleNamespace(usage=LLMUsage(estimated_cost_usd=0.6)))
    async def run():
        await with_retry(call, guard=guard, worst_case=lambda: 1.0)
        with pytest.raises(BudgetReservationExhausted):
            await with_retry(call, guard=guard, worst_case=lambda: 1.0)
    asyncio.run(run())
    assert call.await_count == 1
    assert guard.accounted_usd == pytest.approx(0.6)


def test_decorator_reserves_and_charges_reported_error_once():
    from backend.llm.budget_guard import BudgetGuard
    from backend.llm.exceptions import LLMResponseError
    guard = BudgetGuard(cap_usd=3)
    calls = []
    @retry_llm(guard=guard, worst_case=lambda *a, **k: 1.0)
    async def generate():
        calls.append(1)
        raise LLMResponseError('billed', usage=LLMUsage(estimated_cost_usd=0.25), reason='bad', provider='test')
    with pytest.raises(LLMResponseError):
        asyncio.run(generate())
    assert len(calls) == 1
    assert guard.accounted_usd == 0.25


def test_no_guard_keeps_retry_success_behavior():
    call = AsyncMock(side_effect=[LLMTimeoutError('first'), 'ok'])
    async def run():
        with patch('backend.llm.retry.asyncio.sleep', new_callable=AsyncMock):
            assert await with_retry(call) == 'ok'
    asyncio.run(run())
    assert call.await_count == 2


def test_pending_reservations_cannot_oversubscribe_and_double_settle():
    from backend.llm.budget_guard import BudgetGuard, BudgetReservationExhausted
    guard = BudgetGuard(cap_usd=2)
    reservation = guard.reserve(1.5)
    with pytest.raises(BudgetReservationExhausted):
        guard.reserve(1)
    guard.settle(reservation, 0.5)
    with pytest.raises(ValueError):
        guard.settle(reservation, 0.5)
    assert guard.accounted_usd == 0.5
