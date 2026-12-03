"""Pinned NautilusTrader L2 adapter for deterministic replay events."""
from __future__ import annotations

import inspect
from itertools import groupby
from typing import Iterable, Iterator

import nautilus_trader
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.model.data import BookOrder, OrderBookDelta, OrderBookDeltas
from nautilus_trader.model.enums import BookAction, BookType, OrderSide, RecordFlag
from nautilus_trader.model.objects import Price, Quantity

from backend_nautilus.backtest.l2_replay import L2Delta


_PINNED_VERSION = "1.231.0"
_REQUIRED_VENUE_PARAMETERS = {"book_type", "liquidity_consumption", "queue_position"}
_ACTION = {
    "ADD": BookAction.ADD, "UPDATE": BookAction.UPDATE,
    "DELETE": BookAction.DELETE, "CLEAR": BookAction.CLEAR,
}
_SIDE = {"bid": OrderSide.BUY, "ask": OrderSide.SELL}


def _require_native_l2_support(version: str, parameters: set[str]) -> None:
    """Pure guard seam for safe version/signature failure tests."""
    if version != _PINNED_VERSION:
        raise RuntimeError(f"nautilus_l2_fill requires NautilusTrader {_PINNED_VERSION}, found {version}")
    missing = _REQUIRED_VENUE_PARAMETERS - parameters
    if missing:
        raise RuntimeError(f"Nautilus add_venue lacks required L2 parameters: {', '.join(sorted(missing))}")


def require_native_l2_support() -> None:
    """Reject unsupported Nautilus installations before consuming any source data."""
    _require_native_l2_support(
        nautilus_trader.__version__,
        set(inspect.signature(BacktestEngine.add_venue).parameters),
    )


def add_l2_venue(engine: BacktestEngine, **kwargs) -> None:
    """Configure the native matcher; no custom matcher or fallback exists here."""
    require_native_l2_support()
    engine.add_venue(**kwargs, book_type=BookType.L2_MBP, liquidity_consumption=True, queue_position=True)


def _order(event: L2Delta, sequence: int) -> BookOrder | None:
    if event.action == "CLEAR":
        if any(value is not None for value in (event.side, event.price, event.quantity)):
            raise ValueError("CLEAR must not carry an order")
        return None
    if event.action not in _ACTION or event.side not in _SIDE or event.price is None or event.quantity is None:
        raise ValueError(f"invalid native L2 event: {event!r}")
    quantity = float(event.quantity)
    if event.action in {"ADD", "UPDATE"} and quantity <= 0:
        raise ValueError(f"{event.action} requires positive quantity")
    if event.action == "DELETE" and quantity != 0:
        raise ValueError("DELETE requires zero quantity")
    return BookOrder(_SIDE[event.side], Price.from_str(f"{float(event.price):.1f}"), Quantity.from_str(f"{quantity:.3f}"), sequence)


def iter_native_l2_batches(instrument_id, events: Iterable[L2Delta]) -> Iterator[OrderBookDeltas]:
    """Yield one deterministic native timestamp batch without retaining raw input."""
    sequence = 0
    previous = None
    for timestamp, group in groupby(events, key=lambda event: event.ts_ns):
        if previous is not None and timestamp < previous:
            raise ValueError("native L2 events must be timestamp ordered")
        previous = timestamp
        grouped = list(group)
        native: list[OrderBookDelta] = []
        for index, event in enumerate(grouped):
            sequence += 1
            flags = int(RecordFlag.F_LAST) if index == len(grouped) - 1 else 0
            native.append(OrderBookDelta(
                instrument_id, _ACTION.get(event.action), _order(event, sequence),
                flags, sequence, timestamp, timestamp,
            ))
        if native:
            yield OrderBookDeltas(instrument_id, native)


def native_l2_batches(instrument_id, events: list[L2Delta]) -> list[OrderBookDeltas]:
    """Compatibility wrapper for callers that intentionally need a small list."""
    return list(iter_native_l2_batches(instrument_id, events))
