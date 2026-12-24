"""Entry-only taker-limit liquidity model for Replay FOK/IOC entries.

Replay's paired synthetic quotes carry the real trade size at the trade price.
FOK/IOC limit entries assume the full order is available at the touch (S5), but
stops, targets and market exits must keep seeing the real sheet size (A3-009).
This FillModel grants simulated full liquidity only to a marketable taker
LIMIT entry order tagged ``RTB-LEG:entry``; every other order delegates to the
default FillModel path (None = standard book matching).
"""
from __future__ import annotations

from nautilus_trader.backtest.models import FillModel
from nautilus_trader.model.book import OrderBook
from nautilus_trader.model.data import BookOrder
from nautilus_trader.model.enums import BookType, OrderSide, OrderType, TimeInForce


class EntryOnlyTakerFillModel(FillModel):
    """FillModel that enlarges liquidity only for FOK/IOC entry LIMIT orders."""

    def get_orderbook_for_fill_simulation(
        self, instrument, order, best_bid, best_ask,
    ):
        tags = [str(tag) for tag in (getattr(order, "tags", None) or ())]
        if (
            getattr(order, "order_type", None) != OrderType.LIMIT
            or getattr(order, "time_in_force", None) not in (
                TimeInForce.FOK, TimeInForce.IOC,
            )
            or "RTB-LEG:entry" not in tags
        ):
            return super().get_orderbook_for_fill_simulation(
                instrument, order, best_bid, best_ask,
            )
        side = getattr(order, "side", None)
        price = getattr(order, "price", None)
        if side == OrderSide.BUY:
            if best_ask is None or price is None or price < best_ask:
                return None
        elif side == OrderSide.SELL:
            if best_bid is None or price is None or price > best_bid:
                return None
        else:
            return None
        size = getattr(order, "quantity", None)
        if size is None or float(size) <= 0.0:
            return None
        book = OrderBook(
            instrument_id=instrument.id,
            book_type=BookType.L2_MBP,
        )
        if best_bid is not None:
            book.add(BookOrder(
                side=OrderSide.BUY, price=best_bid, size=size, order_id=1,
            ), 0, 0)
        if best_ask is not None:
            book.add(BookOrder(
                side=OrderSide.SELL, price=best_ask, size=size, order_id=2,
            ), 0, 0)
        return book
