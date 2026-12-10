"""Shared per-attempt pricing for the preflight and runtime budget."""

import pytest
from backend.llm.catalog import get_model_info


def test_attempt_bound_uses_context_and_highest_available_model_price():
    from backend.llm.cost_tracker import maximum_attempt_cost
    primary = get_model_info('opencode_zen', 'deepseek-v4.1-flash')
    fallback = get_model_info('openai', 'gpt-6.1-sol')
    assert maximum_attempt_cost([primary, fallback], 1000) == pytest.approx(
        (1049000 * 2 + 1000 * 10) / 1_000_000)
    zen_tier = get_model_info('opencode_zen', 'gpt-6.1-sol')
    assert maximum_attempt_cost([zen_tier], 1000) == pytest.approx(
        (1049000 * 4 + 1000 * 15) / 1_000_000)


def test_attempt_bound_refuses_invalid_context_or_empty_models():
    from backend.llm.cost_tracker import maximum_attempt_cost
    model = get_model_info('openai', 'gpt-6.1-sol')
    assert maximum_attempt_cost([model], model.context_window) is None
    assert maximum_attempt_cost([model], 0) is None
    assert maximum_attempt_cost([], 100) is None
