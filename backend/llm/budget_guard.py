"""Opt-in accounting for pre-call LLM budget reservations."""
from __future__ import annotations

import math
from collections.abc import Callable


class BudgetReservationExhausted(Exception):
    """The next attempt's reservation would exceed the run budget."""


def _amount(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError('amount must be finite and nonnegative')
    return float(value)


class BudgetGuard:
    """Reserve against accounted and outstanding costs, then settle exactly once."""

    def __init__(self, cap_usd: float, accounted_usd: Callable[[], float]):
        self.cap_usd = _amount(cap_usd)
        self._accounted_usd = accounted_usd
        self._outstanding: dict[object, float] = {}

    def reserve(self, worst_case_usd: float) -> object:
        worst = _amount(worst_case_usd)
        if _amount(self._accounted_usd()) + sum(self._outstanding.values()) + worst > self.cap_usd:
            raise BudgetReservationExhausted('LLM budget reservation exceeds cap')
        reservation = object()
        self._outstanding[reservation] = worst
        return reservation

    def settle(self, reservation: object) -> None:
        if reservation not in self._outstanding:
            raise ValueError('unknown or already settled reservation')
        del self._outstanding[reservation]
