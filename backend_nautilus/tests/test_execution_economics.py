from decimal import Decimal

import pytest

from backend_nautilus.execution.economics import (
    InstrumentRules,
    check_executable_order_interval,
    quantize_quantity_down,
    verify_executable_order_receipt,
)


RULES = InstrumentRules(
    size_increment=Decimal("0.001"),
    min_quantity=Decimal("0.001"),
    min_notional=Decimal("100"),
)


def test_quantization_rounds_down_and_exact_buffered_boundary_passes():
    assert quantize_quantity_down(Decimal("0.002999"), Decimal("0.001")) == Decimal("0.002")
    receipt = check_executable_order_interval(
        capital=Decimal("5000"), leverage=Decimal("2"), allocation=Decimal("0.02"),
        allocation_mode="fraction", min_price=Decimal("50050"),
        max_price=Decimal("90000"), rules=RULES,
    )
    assert receipt["accepted"] is True
    assert receipt["quantity"] == "0.002"
    assert receipt["worst_notional"] == "100.100"
    assert verify_executable_order_receipt(receipt) is True


def test_lot_zero_and_sub_buffered_notional_fail_closed():
    zero = check_executable_order_interval(
        capital=Decimal("1000"), leverage=Decimal("2"), allocation=Decimal("0.02"),
        allocation_mode="fraction", min_price=Decimal("50000"),
        max_price=Decimal("100001"), rules=RULES,
    )
    assert zero["accepted"] is False
    assert zero["reason"] == "quantity_below_minimum"

    below = check_executable_order_interval(
        capital=Decimal("2500"), leverage=Decimal("2"), allocation=Decimal("0.02"),
        allocation_mode="fraction", min_price=Decimal("80000"),
        max_price=Decimal("90000"), rules=RULES,
    )
    assert below["accepted"] is False
    assert below["reason"] == "notional_below_buffered_minimum"


def test_missing_price_or_invalid_rules_fail_closed():
    with pytest.raises(ValueError, match="price envelope"):
        check_executable_order_interval(
            capital=Decimal("5000"), leverage=Decimal("2"), allocation=Decimal("0.02"),
            allocation_mode="fraction", min_price=None, max_price=None, rules=RULES,
        )
    with pytest.raises(ValueError, match="size_increment"):
        quantize_quantity_down(Decimal("1"), Decimal("0"))
