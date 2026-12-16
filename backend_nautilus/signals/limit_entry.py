"""State and passive-price rounding for Replay Nautilus maker entries."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nautilus_trader.model.orders import LimitOrder

    from backend_nautilus.signals.exit_manager import ExitConfig
    from backend_nautilus.signals.models import Signal


@dataclass
class LimitEntry:
    order: LimitOrder
    signal: Signal
    exit_config: ExitConfig
    allowed_market_modes: list[str] | None
    metadata: dict
    has_fill: bool = False
    saw_partial: bool = False
    cancel_requested: bool = False
    timed_out: bool = False

    @property
    def alert_name(self) -> str:
        return f"limit-entry:{self.order.client_order_id}"


@dataclass
class LimitEntryStats:
    submitted: int = 0
    filled: int = 0  # Orders with at least one confirmed fill.
    partially_filled: int = 0  # Orders that received a partial fill, even if later completed.
    cancelled_on_timeout: int = 0  # Confirmed cancellations, not cancel requests.
    post_only_rejected: int = 0
    ignored_signals_while_resting: int = 0


def passive_price(reference: float, bps: float, tick: Decimal, *, buy: bool) -> Decimal:
    offset = Decimal(str(bps)) / 10_000
    factor = 1 - offset if buy else 1 + offset
    rounding = ROUND_FLOOR if buy else ROUND_CEILING
    return (Decimal(str(reference)) * factor / tick).to_integral_value(rounding=rounding) * tick
