"""The one place that answers whether market data is current enough to act on.

Every trade and quote enters here with its exchange event time and its arrival
time. Orders are submitted, and resting orders filled, only through here. All
times given to it come from one clock that the runner keeps step-free.

Rules (all limits inclusive):
* fresh: the newest accepted trade arrived at most 60,000 ms ago, its exchange
  time is at most 60,000 ms old, and the clock relation is trusted;
* each exchange trade counts once (by trade id, else time, price, size, side);
* a trade older than the last accepted one is ignored;
* clock relation: ``arrival - exchange time``, the smallest of the last 60 s.
  It is trusted when within 5 s of the host clock, or after three trades that
  agree over at least 10 s (a wrong host clock). Once trusted, data more than
  5 s later than it is unsafe (``clock_difference``). A clock that goes
  backwards is a step: unsafe until a trade agrees again;
* quotes are used only if at most 10 s old by exchange time and by arrival;
* a gap over 60,000 ms between accepted trades, or a trade that is not current,
  breaks the feed: an order posted before that moment may only reduce, and an
  increase can never fill.
"""
from __future__ import annotations

from collections import deque
import time
from typing import Any, Callable, NamedTuple

from .rules import is_reduction, through_price_reached

STALE_MS = 60_000
QUOTE_MAX_AGE_MS = 10_000
CLOCK_TOLERANCE_MS = 5_000


class Trade(NamedTuple):
    accepted: bool
    fresh: bool


class SteadyClock:
    """Milliseconds from the wall clock at start, advanced only by monotonic time."""

    def __init__(self, wall: Callable[[], float] = time.time,
                 mono: Callable[[], float] = time.monotonic) -> None:
        self._mono = mono
        self._start = int(wall() * 1000) - int(mono() * 1000)

    def __call__(self) -> int:
        return self._start + int(self._mono() * 1000)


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
        self._base: int | None = None  # the trusted arrival - exchange time
        self._run: tuple | None = None  # (delay, since, count) towards trusting one
        self._latest = 0
        self._stepped = False
        self.steps = 0
        self._quote: tuple | None = None
        self._broken_ex = 0
        self._at_ts: tuple[int, dict] = (0, {})  # identities seen at the newest time
        self._orders: dict[str, tuple[int, bool]] = {}  # cid -> (posted, reduces only)
        self._revoked: set[str] = set()
        self.seen_fresh = False

    def see(self, now_ms: int) -> None:
        """Notice a clock that went backwards."""
        if int(now_ms) < self._latest - CLOCK_TOLERANCE_MS:
            self.steps += 1
            self._stepped = True
            self._delays.clear()
            self._run = None
            self._arrival = None if self._arrival is None else int(now_ms)
            self._latest = int(now_ms)
        self._latest = max(self._latest, int(now_ms))

    # ── incoming data ────────────────────────────────────────────────────

    def observe_trade(self, price: float, size: float | None, ts_ms: int,
                      arrival_ms: int, *, trade_id: str | None = None,
                      side: str | None = None, consumer: str = "session") -> Trade:
        """Each consumer (session, venue) gets every exchange trade at most once."""
        ts, arrival = int(ts_ms), int(arrival_ms)
        previous = self.data.get("last_trade_ts")
        if previous is not None and ts < int(previous):
            return Trade(False, False)
        key = str(trade_id) if trade_id else (float(price), size, side)
        newest, seen = self._at_ts
        if ts != newest:
            seen = {}
            self._at_ts = (ts, seen)
        if key in seen:
            verdict, consumers = seen[key]
            if consumer in consumers:
                return Trade(False, False)  # repeated: its volume was used
            consumers.add(consumer)
            return verdict
        self.see(arrival)
        gap = previous is not None and ts - int(previous) > self.stale_ms
        gap = gap or (self._arrival is not None and arrival - self._arrival > self.stale_ms)
        self._relate(arrival, arrival - ts)
        self._arrival = arrival
        self.data["last_price"] = float(price)
        self.data["last_price_ts"] = ts
        self.data["last_trade_ts"] = ts
        fresh = self.status(arrival)[0]
        if gap or not fresh:
            self._broken_ex = ts
        self.seen_fresh = self.seen_fresh or fresh
        seen[key] = (Trade(True, fresh), {consumer})
        return seen[key][0]

    def _relate(self, arrival: int, delay: int) -> None:
        """Keep the recent smallest delay and decide which one is trusted."""
        while self._delays and self._delays[-1][1] >= delay:
            self._delays.pop()
        self._delays.append((arrival, delay))
        while self._delays[0][0] < arrival - self.stale_ms:
            self._delays.popleft()
        least = self._delays[0][1]
        if self._base is None:
            if abs(least) <= CLOCK_TOLERANCE_MS:
                self._base, self._stepped = least, False
        elif self._stepped:
            if abs(least - self._base) <= CLOCK_TOLERANCE_MS:
                self._base, self._stepped = least, False
        elif least - self._base <= CLOCK_TOLERANCE_MS:
            self._base = least
        if self._base is not None and not self._stepped:
            self._run = None
            return
        if self._run is None or abs(delay - self._run[0]) > CLOCK_TOLERANCE_MS:
            self._run = (delay, arrival, 1)
            return
        agreed, since, count = min(delay, self._run[0]), self._run[1], self._run[2] + 1
        self._run = (agreed, since, count)
        if count >= 3 and arrival - since >= 10_000:
            self._base, self._stepped, self._run = agreed, False, None

    def observe_quote(self, bid: float | None, ask: float | None, ts_ms: int,
                      arrival_ms: int) -> None:
        self._quote = (bid, ask, int(ts_ms), int(arrival_ms))
        self.data["best_bid"] = float(bid) if bid is not None else None
        self.data["best_ask"] = float(ask) if ask is not None else None
        self.data["best_quote_ts"] = int(ts_ms)

    # ── answers ──────────────────────────────────────────────────────────

    def offset(self) -> int:
        if self._base is not None:
            return self._base
        return self._delays[0][1] if self._delays else 0

    def status(self, now_ms: int) -> tuple[bool, str | None]:
        self.see(now_ms)
        if self._arrival is None or int(now_ms) - self._arrival > self.stale_ms:
            return False, "no_recent_trade"
        late = self._delays and self._delays[0][1] - self.offset() > CLOCK_TOLERANCE_MS
        if self._base is None or self._stepped or late:
            return False, "clock_difference"
        if int(now_ms) - self.offset() - int(self.data["last_trade_ts"]) > self.stale_ms:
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
        """Exchange time of ``now``."""
        if self._base is None:
            return int(now_ms)
        newest = int(self.data.get("last_trade_ts") or 0) if self._arrival is not None else 0
        return max(int(now_ms) - self._base, newest)

    def to_exchange(self, moment_ms: int) -> int:
        """Exchange time of a past moment of the same clock."""
        return int(moment_ms) - (self._base or 0)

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

    def untrusted(self, now_ms: int) -> bool:
        """Trades are arriving but their clock relation is not settled yet."""
        return (self._arrival is not None and (self._base is None or self._stepped)
                and int(now_ms) - self._arrival <= self.stale_ms)

    def newest_ts(self) -> int:
        return int(self.data.get("last_trade_ts") or 0)

    def revoke(self, client_order_id: str) -> None:
        """A withdrawn increase cannot fill while its cancel is on the way."""
        self._revoked.add(str(client_order_id))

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
        return posted[1] or (str(client_order_id) not in self._revoked
                             and posted[0] >= self._broken_ex and self.fresh(now_ms))
