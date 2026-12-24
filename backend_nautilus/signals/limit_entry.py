"""State and passive-price rounding for Replay Nautilus maker entries."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nautilus_trader.model.identifiers import ClientOrderId
    from nautilus_trader.model.orders import LimitOrder

    from backend_nautilus.signals.exit_manager import ExitConfig, ExitSignal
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
    submit_status_unknown: bool = False
    timed_out: bool = False
    full_exit: tuple[ExitSignal, float, float] | None = None

    @property
    def alert_name(self) -> str:
        return f"limit-entry:{self.order.client_order_id}"


@dataclass
class LegacyEntryBar:
    """Extremos de la primera vela desde el fill confirmado, no desde su apertura."""

    fill_time_ns: int
    fill_price: float
    prices: tuple[float, float, float] | None = None

    def observe(self, ts_ns: int, price: float) -> None:
        if ts_ns < self.fill_time_ns:
            return
        if self.prices is None:
            self.prices = (price, price, price)
        else:
            low, high, _ = self.prices
            self.prices = (min(low, price), max(high, price), price)

    def range(self) -> tuple[float, float, float]:
        # A fill at the close need not have a later TradeTick in this bar.
        return self.prices or (self.fill_price, self.fill_price, self.fill_price)


@dataclass
class MakerDrain:
    """Orden de entrada y órdenes de reducción de un solo ciclo maker."""

    entry_id: ClientOrderId
    first_ledger_row: int
    exit_ids: set[ClientOrderId] = field(default_factory=set)
    eof_close_tag: str | None = None
    market_full_exit: tuple[ExitSignal, float, float] | None = None
    logged_issues: set[str] = field(default_factory=set)


@dataclass
class LimitEntryStats:
    submitted: int = 0
    filled: int = 0  # Orders with at least one confirmed fill.
    partially_filled: int = 0  # Orders that received a partial fill, even if later completed.
    cancelled_on_timeout: int = 0  # Confirmed cancellations, not cancel requests.
    post_only_rejected: int = 0
    ignored_signals_while_resting: int = 0
    invalid_price_rejected: int = 0  # Tick-rounded candidate outside instrument price limits.
    invalid_stop_rejected: int = 0  # Candidate rejected before order creation.
    timeout_overflow_rejected: int = 0  # Candidate rejected before order creation.


@dataclass
class LimitTifEntryStats:
    """Taker LIMIT FOK/IOC entry outcomes (killed only when unfilled)."""

    submitted: int = 0
    filled: int = 0
    killed: int = 0


def passive_price(reference: float, bps: float, tick: Decimal, *, buy: bool) -> Decimal:
    offset = Decimal(str(bps)) / 10_000
    factor = 1 - offset if buy else 1 + offset
    rounding = ROUND_FLOOR if buy else ROUND_CEILING
    return (Decimal(str(reference)) * factor / tick).to_integral_value(rounding=rounding) * tick


def worst_entry_price(reference: float, bps: float, tick: Decimal, *, buy: bool) -> Decimal:
    """Worst acceptable taker LIMIT price, tick-rounded never worse than declared.

    LONG buys move adversely up (1 + bps) and round DOWN; SHORT sells move
    adversely down (1 - bps) and round UP. A buyer therefore never pays more
    than the declared worst and a seller never receives less.
    """
    offset = Decimal(str(bps)) / 10_000
    factor = 1 + offset if buy else 1 - offset
    rounding = ROUND_FLOOR if buy else ROUND_CEILING
    return (Decimal(str(reference)) * factor / tick).to_integral_value(rounding=rounding) * tick
