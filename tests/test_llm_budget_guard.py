"""Per-attempt reservation through the public retry interface."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from backend.llm.base import LLMUsage
from backend.llm.exceptions import LLMTimeoutError
from backend.llm.retry import with_retry, retry_llm


def test_retry_refuses_before_next_attempt_after_external_timeout_charge():
    from backend.llm.budget_guard import BudgetGuard, BudgetReservationExhausted
    charges = []
    guard = BudgetGuard(cap_usd=1.5, accounted_usd=lambda: sum(charges))
    async def timeout():
        charges.append(1.0)
        raise LLMTimeoutError('timeout')
    call = AsyncMock(side_effect=timeout)
    async def run():
        with patch('backend.llm.retry.asyncio.sleep', new_callable=AsyncMock):
            with pytest.raises(BudgetReservationExhausted):
                await with_retry(call, guard=guard, worst_case=lambda: 1.0)
    asyncio.run(run())
    assert call.await_count == 1
    assert sum(charges) == 1.0


def test_reported_usage_settles_once_and_next_call_is_refused():
    from backend.llm.budget_guard import BudgetGuard, BudgetReservationExhausted
    charges = []
    guard = BudgetGuard(cap_usd=1.5, accounted_usd=lambda: sum(charges))
    async def generate():
        charges.append(0.6)
        return SimpleNamespace(usage=LLMUsage(estimated_cost_usd=0.6))
    call = AsyncMock(side_effect=generate)
    async def run():
        await with_retry(call, guard=guard, worst_case=lambda: 1.0)
        with pytest.raises(BudgetReservationExhausted):
            await with_retry(call, guard=guard, worst_case=lambda: 1.0)
    asyncio.run(run())
    assert call.await_count == 1
    assert sum(charges) == pytest.approx(0.6)


def test_decorator_releases_reservation_after_reported_error():
    from backend.llm.budget_guard import BudgetGuard
    from backend.llm.exceptions import LLMResponseError
    charges = []
    guard = BudgetGuard(cap_usd=3, accounted_usd=lambda: sum(charges))
    calls = []
    @retry_llm(guard=guard, worst_case=lambda *a, **k: 1.0)
    async def generate():
        calls.append(1)
        charges.append(0.25)
        raise LLMResponseError('billed', usage=LLMUsage(estimated_cost_usd=0.25), reason='bad', provider='test')
    with pytest.raises(LLMResponseError):
        asyncio.run(generate())
    assert len(calls) == 1
    assert sum(charges) == 0.25
    reservation = guard.reserve(2.75)
    guard.settle(reservation)


def test_guard_uses_external_accumulator_and_settlement_only_releases():
    from backend.llm.budget_guard import BudgetGuard, BudgetReservationExhausted
    charges = [0.2]
    guard = BudgetGuard(cap_usd=1.0, accounted_usd=lambda: sum(charges))
    reservation = guard.reserve(0.7)
    with pytest.raises(BudgetReservationExhausted):
        guard.reserve(0.2)
    guard.settle(reservation)
    charges.append(0.6)
    with pytest.raises(BudgetReservationExhausted):
        guard.reserve(0.3)
    assert sum(charges) == pytest.approx(0.8)


def test_no_guard_keeps_retry_success_behavior():
    call = AsyncMock(side_effect=[LLMTimeoutError('first'), 'ok'])
    async def run():
        with patch('backend.llm.retry.asyncio.sleep', new_callable=AsyncMock):
            assert await with_retry(call) == 'ok'
    asyncio.run(run())
    assert call.await_count == 2


def test_pending_reservations_cannot_oversubscribe_and_double_settle():
    from backend.llm.budget_guard import BudgetGuard, BudgetReservationExhausted
    charges = []
    guard = BudgetGuard(cap_usd=2, accounted_usd=lambda: sum(charges))
    reservation = guard.reserve(1.5)
    with pytest.raises(BudgetReservationExhausted):
        guard.reserve(1)
    guard.settle(reservation)
    with pytest.raises(ValueError):
        guard.settle(reservation)
    assert sum(charges) == 0
