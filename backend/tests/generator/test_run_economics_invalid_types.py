import pytest

from backend.generator.replay_approval import ReplayApprovalError, run_economics


@pytest.mark.parametrize("field,expected_field", [
    ("fees_pct", "fees_pct"), ("maker_fees_pct", "maker_fees_pct"),
    ("slippage_pct", "slippage_pct"), ("taker_fee", "fees_pct"),
    ("maker_fee", "maker_fees_pct"),
])
@pytest.mark.parametrize("value", [-1, float("nan"), float("inf"), "bad", False, True])
def test_invalid_run_economics_are_rejected(field, expected_field, value):
    with pytest.raises(ReplayApprovalError, match=f"^invalid run economics: {expected_field}$"):
        run_economics({field: value})


def test_zero_economics_are_not_defaulted():
    assert run_economics({"taker_fee": 0, "maker_fee": 0, "slippage_pct": 0}) == (
        {"fees_pct": 0, "maker_fees_pct": 0, "slippage_pct": 0}, [])


def test_historical_defaults_are_explicit():
    assert run_economics({}) == (
        {"fees_pct": 0.055, "maker_fees_pct": 0.02, "slippage_pct": 0.01},
        ["fees_pct", "maker_fees_pct", "slippage_pct"])
