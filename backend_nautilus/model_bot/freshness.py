"""The one place that answers whether market data is current enough to act on.

Every trade and quote enters here with its exchange event time and its arrival
(host) time. Orders are submitted, and resting orders filled, only through here.

Rules:
* fresh: the newest accepted trade arrived within 60 s, its exchange time is
  within 60 s of now, and the clock difference is tolerable;
* a trade older than the last accepted one is ignored;
* clock difference: the smallest ``arrival - exchange time`` of the trades that
  arrived in the last 60 s. Up to 5 s either way is tolerated; more is unsafe
  (``clock_difference``), whether the host clock or the feed is late;
* quotes are used only if at most 10 s old by exchange time and by arrival;
* a gap over 60 s between accepted trades, or a trade that is not current,
  breaks the feed: an order posted before that moment may only reduce, and an
  increase can never fill.
"""
from __future__ import annotations

from collections import deque
from typing import Any, Callable, NamedTuple

from .rules import is_reduction, through_price_reached

STALE_MS = 60_000
QUOTE_MAX_AGE_MS = 10_000
CLOCK_TOLERANCE_MS = 5_000


class Trade(NamedTuple):
    accepted: bool
    fresh: bool


def persisted_mark(state: dict[str, Any]) -> float:
    """Last recorded trade price, for valuing a position; never for ordering."""
    return float(state.get("last_price") or state.get("avg_entry_price") or 0.0)


class MarketGate:
    def __init__(self, stale_ms: int = STALE_MS,
                 now_fn: Callable[[], int] | None = None) -> None:
        self.stale_ms = int(stale_ms)
        self.now_fn = now_fn
        self.bind({})

    def bind(self, state: dict[str, Any]) -> None:
        """Start a run: the recorded values are marks only until a trade arrives."""
        self.data = state
        self._arrival: int | None = None
        self._delays: deque = deque()  # (arrival, delay), delays increasing
        self._quote: tuple | None = None
        self._broken_ex = 0
        self._last_key: tuple | None = None
        self._last = Trade(False, False)
        self._orders: dict[str, tuple[int, bool]] = {}  # cid -> (posted, reduces only)
        self.seen_fresh = False

    # ── incoming data ────────────────────────────────────────────────────

    def observe_trade(self, price: float, size: float | None, ts_ms: int,
                      arrival_ms: int) -> Trade:
        key = (int(ts_ms), float(price), size)
        if key == self._last_key:
            return self._last  # the same trade, seen by the other consumer
        ts, arrival = int(ts_ms), int(arrival_ms)
        previous = self.data.get("last_trade_ts")
        if previous is not None and ts < int(previous):
            return Trade(False, False)
        gap = previous is not None and ts - int(previous) > self.stale_ms
        gap = gap or (self._arrival is not None and arrival - self._arrival > self.stale_ms)
        delay = arrival - ts
        while self._delays and self._delays[-1][1] >= delay:
            self._delays.pop()
        self._delays.append((arrival, delay))
        while self._delays[0][0] < arrival - self.stale_ms:
            self._delays.popleft()
        self._arrival = arrival
        self.data["last_price"] = float(price)
        self.data["last_price_ts"] = ts
        self.data["last_trade_ts"] = ts
        fresh = self.status(arrival)[0]
        if gap or not fresh:
            self._broken_ex = ts
        self.seen_fresh = self.seen_fresh or fresh
        self._last_key, self._last = key, Trade(True, fresh)
        return self._last

    def observe_quote(self, bid: float | None, ask: float | None, ts_ms: int,
                      arrival_ms: int) -> None:
        self._quote = (bid, ask, int(ts_ms), int(arrival_ms))
        self.data["best_bid"] = float(bid) if bid is not None else None
        self.data["best_ask"] = float(ask) if ask is not None else None
        self.data["best_quote_ts"] = int(ts_ms)

    # ── answers ──────────────────────────────────────────────────────────

    def offset(self) -> int:
        return self._delays[0][1] if self._delays else 0

    def status(self, now_ms: int) -> tuple[bool, str | None]:
        if self._arrival is None or int(now_ms) - self._arrival > self.stale_ms:
            return False, "no_recent_trade"
        if abs(self.offset()) > CLOCK_TOLERANCE_MS:
            return False, "clock_difference"
        if int(now_ms) - int(self.data["last_trade_ts"]) > self.stale_ms:
            return False, "no_recent_trade"
        return True, None

    def fresh(self, now_ms: int) -> bool:
        return self.status(now_ms)[0]

    def price(self, now_ms: int) -> float | None:
        """The price now, only while the market is fresh."""
        return float(self.data["last_price"]) if self.fresh(now_ms) else None

    def reference_price(self) -> float | None:
        """Last price of this run; enough to reduce, never to open or increase."""
        return float(self.data["last_price"]) if self.seen_fresh else None

    def seen_price(self) -> float | None:
        """Last price received in this run, for records."""
        return float(self.data["last_price"]) if self._arrival is not None else None

    def mark(self) -> float:
        return persisted_mark(self.data)

    def report(self, now_ms: int) -> dict[str, Any]:
        fresh, reason = self.status(now_ms)
        return {"market_data_status": "fresh" if fresh else "stale",
                "market_data_reason": reason,
                "last_market_ts": self.data.get("last_trade_ts")}

    def quote(self, now_ms: int) -> tuple[float | None, float | None]:
        if self._quote is None:
            return None, None
        bid, ask, ts, arrival = self._quote
        if (int(now_ms) - arrival > QUOTE_MAX_AGE_MS
                or int(now_ms) - self.offset() - ts > QUOTE_MAX_AGE_MS):
            return None, None
        return bid, ask

    def quoted(self) -> dict[str, Any]:
        return {"best_bid": self.data.get("best_bid"), "best_ask": self.data.get("best_ask")}

    def exchange_time(self, now_ms: int) -> int:
        """Exchange time of ``now``, never earlier than it can be."""
        if self._arrival is None:
            return int(now_ms)
        return max(int(now_ms) - min(self.offset(), 0), int(self.data["last_trade_ts"]))

    def after(self, moment_ex: int) -> bool:
        """Did the last trade of this run happen after ``moment_ex``?"""
        return self._arrival is not None and int(self.data["last_trade_ts"]) > int(moment_ex)

    # ── submissions ──────────────────────────────────────────────────────

    def may_submit(self, now_ms: int, current_qty: float, after_qty: float) -> bool:
        """Nothing before a fresh trade; without one now, reductions only."""
        return self.seen_fresh and (self.fresh(now_ms) or is_reduction(current_qty, after_qty))

    def register(self, client_order_id: str, now_ms: int, *, reduces: bool = False) -> None:
        posted = self.exchange_time(now_ms) if self._arrival is not None else 0
        self._orders[str(client_order_id)] = (posted, bool(reduces))

    def knows(self, client_order_id: str) -> bool:
        return str(client_order_id) in self._orders

    def lived_through_a_break(self, client_order_id: str) -> bool:
        posted = self._orders.get(str(client_order_id))
        return posted is not None and posted[0] < self._broken_ex

    def submit_limit(self, port: Any, now_ms: int, position: float, order: dict,
                     quantity: float) -> bool:
        after = position + (quantity if order["side"] == "BUY" else -quantity)
        if not self.may_submit(now_ms, position, after):
            return False
        self.register(order["client_order_id"], now_ms, reduces=is_reduction(position, after))
        port.submit_limit(
            client_order_id=order["client_order_id"], side=order["side"], quantity=quantity,
            price=float(order["price"]), tags=tuple(order.get("tags") or ()))
        return True

    def submit_close(self, port: Any, now_ms: int, requested_ex: int, order: dict) -> bool:
        """A taker close: fresh market and a trade from after the request."""
        if not (self.fresh(now_ms) and self.after(requested_ex)):
            return False
        port.submit_market(
            client_order_id=order["client_order_id"], side=order["side"],
            quantity=float(order["quantity"]), tags=tuple(order["tags"]),
            price=float(order["price"]))
        return True

    def submit_restore(self, port: Any, client_order_id: str, position: float,
                       price: float) -> None:
        """Re-create the already held simulated position in a new engine.

        Not a market action: nothing is opened, and the ledger does not change.
        """
        port.prepare_restore(price, abs(position))
        port.submit_market(
            client_order_id=client_order_id, side="BUY" if position > 0 else "SELL",
            quantity=abs(position), tags=("model-paper:restore",), price=price)

    # ── fills ────────────────────────────────────────────────────────────

    def may_fill(self, client_order_id: str, side: str, limit: float, trade_price: float,
                 ts_ms: int, now_ms: int, penetration_bps: float) -> bool:
        posted = self._orders.get(str(client_order_id))
        if posted is None or int(ts_ms) <= posted[0]:
            return False
        if int(ts_ms) != self.data.get("last_trade_ts"):
            return False  # not the accepted trade
        # Through the limit: the fill is never better than the trade itself.
        if not through_price_reached(side, limit, trade_price, penetration_bps):
            return False
        return posted[1] or (posted[0] >= self._broken_ex and self.fresh(now_ms))
