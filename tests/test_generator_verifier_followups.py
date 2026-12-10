import asyncio

from backend.llm.retry import retry_llm


def test_unguarded_retry_returns_response_without_inspecting_usage():
    class Response:
        @property
        def usage(self):
            raise AssertionError("usage must not be inspected")

    response = Response()

    @retry_llm(max_retries=1)
    async def call():
        return response

    assert asyncio.run(call()) is response


def test_pool_timeout_is_unbilled_including_wrapped_causes():
    import httpx
    import pytest
    from backend.llm.budget_guard import BudgetGuard
    from backend.llm.exceptions import LLMTimeoutError, LLMAPIError
    from backend.llm.retry import budget_unpriced_attempt_observer, with_retry

    async def check(exc, expected):
        charges = []
        token = budget_unpriced_attempt_observer.set(lambda amount, error: charges.append(amount))
        try:
            async def fail():
                raise exc
            with pytest.raises(type(exc)):
                await with_retry(fail, max_retries=1, guard=BudgetGuard(10, lambda: sum(charges)),
                                 worst_case=lambda: 1)
            assert sum(charges) == expected
        finally:
            budget_unpriced_attempt_observer.reset(token)

    wrapped = LLMTimeoutError('wrapped')
    wrapped.__cause__ = httpx.PoolTimeout('pool')
    for exc, expected in [(httpx.PoolTimeout('pool'), 0), (wrapped, 0),
                          (httpx.ReadTimeout('read'), 1), (httpx.WriteTimeout('write'), 1),
                          (LLMAPIError('server', status_code=500), 1)]:
        asyncio.run(check(exc, expected))
