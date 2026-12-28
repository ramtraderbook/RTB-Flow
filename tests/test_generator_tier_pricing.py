"""Pricing metadata for conservative generator estimates."""

import pytest

from backend.llm.catalog import get_model_info


@pytest.mark.parametrize(
    ("model", "input_price", "output_price"),
    [
        ("gpt-6.3-astra", 16, 60),
        ("gpt-6.2-astra", 16, 60),
        ("gpt-6.2-sol", 4, 15),
        ("gpt-6.1-sol", 4, 15),
        ("gpt-6-astra", 20, 75),
        ("gpt-6-sol", 4, 15),
        ("gpt-6-luna", 0.20, 0.75),
        ("gpt-5.6-sol", 8, 30),
        ("gpt-5.6-terra", 4, 18),
        ("gpt-5.6-luna", 0.40, 1.80),
        ("gpt-5.5", 10, 45),
        ("gpt-5.4", 5, 22.5),
        ("claude-haiku-5-5", 0.50, 2.50),
        ("grok-4.5", 4, 12),
        ("muse-ember-1.0", 0.30, 1.50),
    ],
)
def test_documented_zen_tier_prices(model, input_price, output_price):
    info = get_model_info("opencode_zen", model)
    assert info.tier_pricing_known is True
    assert info.pricing_max == (input_price, output_price)


def test_documented_anthropic_haiku_tier_without_changing_base():
    info = get_model_info("anthropic", "claude-haiku-5-5")
    assert info.tier_pricing_known is True
    assert info.pricing_max == (0.50, 2.50)
    assert (info.input_price_per_1m, info.output_price_per_1m) == (0.10, 0.50)


def test_undocumented_tier_is_explicitly_unknown_without_changing_base():
    info = get_model_info("anthropic", "claude-sonnet-5-5")
    assert info.tier_pricing_known is False
    assert info.pricing_max is None
    assert (info.input_price_per_1m, info.output_price_per_1m) == (2.00, 10.00)
