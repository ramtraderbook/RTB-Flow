"""Request-specific runtime reservation price estimates."""
from types import SimpleNamespace

import pytest

from backend.generator.llm_designer.iterator import _request_attempt_cost
from backend.llm.base import LLMMessage, LLMRequest, LLMRole
from backend.llm.catalog import get_model_info
from backend.llm.exceptions import LLMConfigError


def test_attempt_cost_includes_system_history_and_max_output():
    provider = SimpleNamespace(provider_name='openai', default_model='gpt-6.1-sol',
                               count_tokens=lambda text, model=None: len(text))
    request = LLMRequest(system_prompt='system', messages=[LLMMessage(LLMRole.USER, 'history')], max_tokens=20)
    model = get_model_info('openai', 'gpt-6.1-sol')
    inp, out = model.pricing_max or (model.input_price_per_1m, model.output_price_per_1m)
    assert _request_attempt_cost(provider, request) == pytest.approx((13 * inp + 20 * out) / 1_000_000)


def test_attempt_cost_uses_top_tier_and_rejects_unknown_model():
    provider = SimpleNamespace(provider_name='opencode_zen', default_model='gpt-6.1-sol',
                               count_tokens=lambda text, model=None: len(text))
    model = get_model_info(provider.provider_name, provider.default_model)
    assert model.pricing_max is not None
    request = LLMRequest(messages=[LLMMessage(LLMRole.USER, 'hello')], max_tokens=10)
    inp, out = model.pricing_max
    assert _request_attempt_cost(provider, request) == pytest.approx((5 * inp + 10 * out) / 1_000_000)
    request.model = 'unknown-model'
    with pytest.raises(LLMConfigError):
        _request_attempt_cost(provider, request)
