"""Run-scoped retry budgets must not leak between async tasks."""
import asyncio
from types import SimpleNamespace

import pytest
from backend.llm.base import LLMUsage
from backend.llm.budget_guard import BudgetGuard, BudgetReservationExhausted
from backend.llm.retry import retry_llm


def test_decorated_provider_reads_current_run_guard_at_call_time():
    from backend.llm.retry import current_budget_guard
    calls = []
    @retry_llm()
    async def generate(request):
        calls.append(request)
        return SimpleNamespace(usage=LLMUsage(estimated_cost_usd=0.4))

    async def run():
        guard = BudgetGuard(1.0)
        token = current_budget_guard.set((guard, lambda request: 0.7))
        try:
            await generate('first')
            with pytest.raises(BudgetReservationExhausted):
                await generate('second')
            assert guard.accounted_usd == pytest.approx(0.4)
        finally:
            current_budget_guard.reset(token)
        await generate('unguarded')
    asyncio.run(run())
    assert calls == ['first', 'unguarded']


def test_async_tasks_inherit_context_without_leaking_between_runs():
    from backend.llm.retry import current_budget_guard
    @retry_llm()
    async def generate(request):
        await asyncio.sleep(0)
        return SimpleNamespace(usage=LLMUsage(estimated_cost_usd=request))

    async def worker(cap, spend):
        guard = BudgetGuard(cap)
        token = current_budget_guard.set((guard, lambda request: 0.8))
        try:
            await asyncio.create_task(generate(spend))
            return guard.accounted_usd
        finally:
            current_budget_guard.reset(token)

    async def run():
        return await asyncio.gather(worker(1, 0.1), worker(2, 0.2))
    assert asyncio.run(run()) == pytest.approx([0.1, 0.2])
