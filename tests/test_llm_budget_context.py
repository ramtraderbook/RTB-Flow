"""Run-scoped retry budgets must not leak between async tasks."""
import asyncio
from types import SimpleNamespace

import pytest
from backend.llm.base import LLMUsage
from backend.llm.budget_guard import BudgetGuard, BudgetReservationExhausted
from backend.llm.retry import retry_llm
from backend.llm.exceptions import LLMTimeoutError, LLMResponseError
from unittest.mock import AsyncMock, patch


def test_decorated_provider_reads_current_run_guard_at_call_time():
    from backend.llm.retry import current_budget_guard
    calls = []
    charges = []
    @retry_llm()
    async def generate(request):
        calls.append(request)
        charges.append(0.4)
        return SimpleNamespace(usage=LLMUsage(estimated_cost_usd=0.4))

    async def run():
        guard = BudgetGuard(1.0, lambda: sum(charges))
        token = current_budget_guard.set((guard, lambda request: 0.7))
        try:
            await generate('first')
            with pytest.raises(BudgetReservationExhausted):
                await generate('second')
            assert sum(charges) == pytest.approx(0.4)
        finally:
            current_budget_guard.reset(token)
        await generate('unguarded')
    asyncio.run(run())
    assert calls == ['first', 'unguarded']


def test_unpriced_failed_attempt_is_charged_before_retry_reservation():
    from backend.llm.retry import current_budget_guard, budget_unpriced_attempt_observer
    charges = []
    calls = []

    @retry_llm()
    async def generate(request):
        calls.append(request)
        raise LLMTimeoutError('timeout')

    async def run():
        guard = BudgetGuard(1.5, lambda: sum(charges))
        guard_token = current_budget_guard.set((guard, lambda request: 1.0))
        observer_token = budget_unpriced_attempt_observer.set(lambda amount, exc: charges.append(amount))
        try:
            with patch('backend.llm.retry.asyncio.sleep', new_callable=AsyncMock):
                with pytest.raises(BudgetReservationExhausted):
                    await generate('repair')
        finally:
            budget_unpriced_attempt_observer.reset(observer_token)
            current_budget_guard.reset(guard_token)
    asyncio.run(run())
    assert calls == ['repair']
    assert charges == [1.0]


def test_reported_error_usage_is_not_charged_as_unpriced():
    from backend.llm.retry import current_budget_guard, budget_unpriced_attempt_observer
    charges = []
    @retry_llm()
    async def generate(request):
        raise LLMResponseError('billed', usage=LLMUsage(estimated_cost_usd=0.25), reason='bad', provider='test')
    async def run():
        guard = BudgetGuard(2, lambda: sum(charges))
        guard_token = current_budget_guard.set((guard, lambda request: 1.0))
        observer_token = budget_unpriced_attempt_observer.set(lambda amount, exc: charges.append(amount))
        try:
            with pytest.raises(LLMResponseError):
                await generate('designer')
        finally:
            budget_unpriced_attempt_observer.reset(observer_token)
            current_budget_guard.reset(guard_token)
    asyncio.run(run())
    assert charges == []


def test_async_tasks_inherit_context_without_leaking_between_runs():
    from backend.llm.retry import current_budget_guard
    @retry_llm()
    async def generate(charges, spend):
        await asyncio.sleep(0)
        charges.append(spend)
        return SimpleNamespace(usage=LLMUsage(estimated_cost_usd=spend))

    async def worker(cap, spend):
        charges = []
        guard = BudgetGuard(cap, lambda: sum(charges))
        token = current_budget_guard.set((guard, lambda *args: 0.8))
        try:
            await asyncio.create_task(generate(charges, spend))
            return sum(charges)
        finally:
            current_budget_guard.reset(token)

    async def run():
        return await asyncio.gather(worker(1, 0.1), worker(2, 0.2))
    assert asyncio.run(run()) == pytest.approx([0.1, 0.2])
