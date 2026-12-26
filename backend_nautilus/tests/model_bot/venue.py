"""A fake execution port that fills, so whole account lives can be driven without a node."""
from __future__ import annotations

from datetime import datetime, timezone

from backend_nautilus.tests.model_bot.conftest import make_session, valid_check

HOUR = 3_600_000


def ms(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


def iso(value: int) -> str:
    return datetime.fromtimestamp(value / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


NOW = ms("2026-12-26T12:00:00Z")


class Venue:
    """Records orders; ``deliver`` hands the queued fills and cancel acks to the session."""

    def __init__(self) -> None:
        self.limit_orders: list[dict] = []
        self.market_orders: list[dict] = []
        self.cancels: list[str] = []
        self.queue: list[tuple] = []

    def submit_limit(self, *, client_order_id, side, quantity, price, tags=()):
        self.limit_orders.append({"client_order_id": client_order_id, "side": side,
                                  "quantity": float(quantity), "price": float(price)})

    def submit_market(self, *, client_order_id, side, quantity, tags=(), price=None):
        order = {"client_order_id": client_order_id, "side": side, "quantity": float(quantity),
                 "price": price, "tags": tuple(tags)}
        self.market_orders.append(order)
        self.queue.append(("fill", order))

    def cancel(self, client_order_id):
        self.cancels.append(client_order_id)
        self.queue.append(("cancel", client_order_id))

    def adjust_cash(self, delta_usdt, ts_ms=None):
        pass

    def prepare_restore(self, price, quantity):
        pass

    def closes(self) -> list[dict]:
        return [o for o in self.market_orders if "model-paper:restore" not in o["tags"]]


def fill(session, order, at, *, quantity=None, price=None, rate=0.0005):
    quantity = order["quantity"] if quantity is None else quantity
    price = order["price"] if price is None else price
    session.on_order_filled({
        "client_order_id": order["client_order_id"], "side": order["side"], "quantity": quantity,
        "price": price, "commission": quantity * price * rate, "ts_ms": at,
    }, at)


def deliver(session, venue, at):
    while venue.queue:
        kind, item = venue.queue.pop(0)
        if kind == "cancel":
            session.on_order_canceled(item, at)
        else:
            price = item["price"] if item["price"] is not None else session.state["last_price"]
            fill(session, item, at, price=price)


def decide(session, tmp_path, at, target, price=50000.0):
    """A decision stamped ``at``, published 12 minutes later, seen after a trade at ``price``."""
    seen = at + 720_000
    session.on_tick(price, seen, seen)
    return session.process_decision(valid_check(
        tmp_path / "live", seen, decision_ts=iso(at), generated_at=iso(seen),
        target_exposure=target, append_history=True), seen)


def open_position(tmp_path, target=0.8, account="A"):
    venue = Venue()
    session, venue, cfg, acc = make_session(tmp_path, account=account, port=venue)
    session.funding_provider = lambda ts: 0.0
    session.start(NOW)
    decide(session, tmp_path, NOW, target)
    fill(session, venue.limit_orders[0], NOW + 721_000, rate=0.0002)
    return session, venue, cfg, acc


def restart(session, cfg, acc, at):
    from backend_nautilus.model_bot.session import PaperSession

    venue = Venue()
    fresh = PaperSession(cfg, acc, session.store, venue, funding_provider=lambda ts: 0.0)
    fresh.start(at)
    deliver(fresh, venue, at)
    return fresh, venue
