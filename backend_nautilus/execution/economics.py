"""Deterministic order-sizing and venue-admissibility authority."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from typing import Any

MIN_NOTIONAL_BUFFER = Decimal("0.001")


@dataclass(frozen=True)
class InstrumentRules:
    size_increment: Decimal
    min_quantity: Decimal
    min_notional: Decimal

    def __post_init__(self) -> None:
        for name, value in asdict(self).items():
            if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
                raise ValueError(f"{name} must be a positive finite Decimal")

    def canonical(self) -> dict[str, str]:
        return {key: str(value) for key, value in asdict(self).items()}


def _decimal(value: Any, name: str) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite decimal") from exc
    if not result.is_finite():
        raise ValueError(f"{name} must be a finite decimal")
    return result


def quantize_quantity_down(quantity: Decimal, increment: Decimal) -> Decimal:
    quantity = _decimal(quantity, "quantity")
    increment = _decimal(increment, "size_increment")
    if increment <= 0:
        raise ValueError("size_increment must be positive")
    if quantity <= 0:
        return Decimal("0")
    return (quantity / increment).to_integral_value(rounding=ROUND_DOWN) * increment


def canonical_hash(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def check_executable_order_interval(
    *, capital: Decimal, leverage: Decimal, allocation: Decimal,
    allocation_mode: str, min_price: Decimal | None, max_price: Decimal | None,
    rules: InstrumentRules,
) -> dict[str, Any]:
    """Prove the smallest order is executable over an authoritative price interval."""
    if min_price is None or max_price is None:
        raise ValueError("price envelope is required")
    capital = _decimal(capital, "capital")
    leverage = _decimal(leverage, "leverage")
    allocation = _decimal(allocation, "allocation")
    min_price = _decimal(min_price, "min_price")
    max_price = _decimal(max_price, "max_price")
    if min(capital, leverage, allocation, min_price, max_price) <= 0 or min_price > max_price:
        raise ValueError("economics and price envelope must be positive and ordered")
    if allocation_mode == "fraction":
        allocated_capital = capital * min(allocation, Decimal("1"))
    elif allocation_mode == "fixed_usd":
        allocated_capital = min(capital, allocation)
    else:
        raise ValueError("unsupported allocation_mode")
    raw_quantity = allocated_capital * leverage / max_price
    quantity = quantize_quantity_down(raw_quantity, rules.size_increment)
    required_notional = rules.min_notional * (Decimal("1") + MIN_NOTIONAL_BUFFER)
    worst_notional = quantity * min_price
    reason = None
    if quantity < rules.min_quantity:
        reason = "quantity_below_minimum"
    elif worst_notional < required_notional:
        reason = "notional_below_buffered_minimum"
    body: dict[str, Any] = {
        "schema_version": "1.0", "accepted": reason is None, "reason": reason,
        "capital": str(capital), "leverage": str(leverage),
        "allocation": str(allocation), "allocation_mode": allocation_mode,
        "min_price": str(min_price), "max_price": str(max_price),
        "raw_quantity": str(raw_quantity), "quantity": str(quantity),
        "worst_notional": str(worst_notional),
        "required_notional": str(required_notional), "rules": rules.canonical(),
    }
    body["receipt_sha256"] = canonical_hash(body)
    return body


def verify_executable_order_receipt(receipt: dict[str, Any]) -> bool:
    supplied = receipt.get("receipt_sha256")
    body = {key: value for key, value in receipt.items() if key != "receipt_sha256"}
    if supplied != canonical_hash(body):
        raise ValueError("economics receipt hash mismatch")
    replayed = check_executable_order_interval(
        capital=Decimal(body["capital"]), leverage=Decimal(body["leverage"]),
        allocation=Decimal(body["allocation"]), allocation_mode=body["allocation_mode"],
        min_price=Decimal(body["min_price"]), max_price=Decimal(body["max_price"]),
        rules=InstrumentRules(**{k: Decimal(v) for k, v in body["rules"].items()}),
    )
    if replayed != receipt:
        raise ValueError("economics receipt is not independently reproducible")
    return True
