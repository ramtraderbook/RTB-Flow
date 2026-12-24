"""T5a / S6 — intrabar entry slices keep the protective stop covering the position.

The venue below is an in-process Nautilus-shaped order/position double: tests
drive the real ``YAMLSignalStrategy`` public callbacks (trade/quote ticks,
order accepted/update/cancel/fill/expire events and position events) and inspect
the orders the strategy actually submits/modifies/cancels.  This is necessary
because FOK/IOC taker orders cannot be split across slices by the Replay
SimulatedExchange, while a real venue fills them in several slices as normal.
"""
from __future__ import annotations

import itertools
import random
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend_nautilus.tests._t5k_fault_guard import (  # noqa: F401
    _t5k_no_swallowed_protection_faults,
    assert_no_swallowed_fault,
    forget_strategy,
)

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.registry.bridge import RegistryBridge
from backend_nautilus.signals.context_evaluator import ContextEvaluator
from backend_nautilus.signals.exit_manager import OpenPosition
from backend_nautilus.signals.market_mode import MarketModeClassifier
from backend_nautilus.signals.strategy_loader import load_strategies
from backend_nautilus.signals.trigger_evaluator import TriggerEvaluator
from backend_nautilus.signals.yaml_signal_strategy import (
    YAMLSignalStrategy,
    YAMLSignalStrategyConfig,
)

from backend_nautilus.live.binance_exec_client import (
    patch_stock_binance_futures_client,
)

patch_stock_binance_futures_client()
from backend_nautilus.tests.test_intrabar_evaluation import (
    _BASE_MS,
    _make_trade_tick,
    _valid_context,
    _write_yaml,
)

from nautilus_trader.core.uuid import UUID4
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.enums import (
    LiquiditySide,
    OrderSide,
    OrderStatus,
    OrderType,
    PositionSide,
    TimeInForce,
)
from nautilus_trader.model.events import (
    OrderAccepted,
    OrderCanceled,
    OrderExpired,
    OrderFilled,
    OrderModifyRejected,
    OrderRejected,
    OrderUpdated,
    PositionChanged,
    PositionClosed,
    PositionOpened,
)
from nautilus_trader.model.identifiers import (
    AccountId,
    ClientOrderId,
    PositionId,
    StrategyId,
    TradeId,
    TraderId,
    VenueOrderId,
)
from nautilus_trader.model.objects import Money, Price, Quantity


# ─────────────────────────────────────────────────────────────────────────────
# In-process venue double (real strategy callbacks; no kernel)
# ─────────────────────────────────────────────────────────────────────────────

def _cid_key(value):
    if value is None:
        return None
    if hasattr(value, "value"):
        return str(value.value)
    text = str(value)
    if text.startswith("ClientOrderId('") and text.endswith("')"):
        return text[len("ClientOrderId('"):-2]
    return text


class _FakeOrder:
    _seq = itertools.count(1)

    def __init__(self, instrument, *, order_type, side, quantity,
                 price=None, trigger_price=None, reduce_only=False,
                 post_only=False, time_in_force=TimeInForce.GTC, tags=None):
        assert isinstance(side, OrderSide), f"order double needs OrderSide, got {side!r}"
        self.client_order_id = ClientOrderId(f"O-{next(self._seq)}")
        self.venue_order_id = None
        self.order_type = order_type
        self.side = side
        self.quantity = (quantity if isinstance(quantity, Quantity)
                         else instrument.make_qty(float(quantity)))
        self.filled_qty = 0.0
        self.price = price
        self.trigger_price = trigger_price
        self.tags = list(tags or [])
        self.is_reduce_only = bool(reduce_only)
        self.is_post_only = bool(post_only)
        self.time_in_force = time_in_force
        self.status = OrderStatus.INITIALIZED
        self.is_open = True
        self.is_closed = False
        self.is_pending_update = False
        self.is_pending_cancel = False
        self._accepted = False
        self._pending_modify = None

    @property
    def leaves_qty(self):
        return max(float(self.quantity) - float(self.filled_qty), 0.0)

    def __repr__(self):
        return (f"<{self.order_type.name} {self.side.name} "
                f"q={float(self.quantity):.3f} f={float(self.filled_qty):.3f} "
                f"{self.status.name} {self.tags}>")


class _Venue:
    def __init__(self, instrument, strategy, *, base_ms=_BASE_MS,
                 taker_fee=0.00055, maker_fee=0.0002):
        self._instrument = instrument
        self.strategy = strategy
        self.base_ms = base_ms
        self.taker_fee = taker_fee
        self.maker_fee = maker_fee
        self._orders: dict[str, _FakeOrder] = {}
        self.submissions: list[_FakeOrder] = []
        self.modify_calls: list[tuple[str, float | None, float | None]] = []
        self.cancel_calls: list[str] = []
        self.accept_queue: list[_FakeOrder] = []
        self.close_orders: list[_FakeOrder] = []
        self.fills: list[dict] = []
        self.net = 0.0
        self.net_history: list[float] = []
        self.realized_pnl = 0.0
        self._avg_entry = 0.0
        self._entry_qty = 0.0
        self._entry_notional = 0.0

        # Fault/race knobs used by individual tests.
        self.fail_submit_tags_once: set[str] = set()
        self.reject_next_modify = False
        self.reject_modify_tags: set[str] = set()
        self.defer_modify = False
        self.pending_modifies: dict[str, _FakeOrder] = {}
        self.auto_cancel_ack = True
        self.pending_cancels: list[_FakeOrder] = []
        self.accept_ts_ms = 0
        # S12 replacement/reduce-only observation knobs.
        self.lifecycle: list[tuple] = []
        self.enforce_reduce_only = False
        self.event_check = None

        class _Factory:
            def __init__(self, outer, inst):
                self._outer = outer
                self._inst = inst

            @staticmethod
            def _side(order_side=None, kw=None):
                if order_side is not None:
                    return order_side
                return (kw or {}).get("side")

            def market(self, instrument_id=None, order_side=None, quantity=None,
                       reduce_only=False, tags=None, **kw):
                return _FakeOrder(
                    self._inst, order_type=OrderType.MARKET,
                    side=self._side(order_side, kw), quantity=quantity,
                    reduce_only=reduce_only, tags=tags,
                )

            def limit(self, instrument_id=None, order_side=None, quantity=None,
                      price=None, post_only=False, time_in_force=TimeInForce.GTC,
                      tags=None, **kw):
                return _FakeOrder(
                    self._inst, order_type=OrderType.LIMIT,
                    side=self._side(order_side, kw), quantity=quantity,
                    price=price, reduce_only=kw.get("reduce_only", False),
                    post_only=post_only, time_in_force=time_in_force, tags=tags,
                )

            def stop_market(self, instrument_id=None, order_side=None, quantity=None,
                            trigger_price=None, trigger_type=None,
                            reduce_only=True, tags=None, **kw):
                return _FakeOrder(
                    self._inst, order_type=OrderType.STOP_MARKET,
                    side=self._side(order_side, kw), quantity=quantity,
                    trigger_price=trigger_price, reduce_only=reduce_only, tags=tags,
                )

        self.factory = _Factory(self, instrument)
        self._trader_id = TraderId("TESTER-001")
        self._strategy_id = StrategyId("S-001")
        self._account_id = AccountId("BINANCE-001")
        self._position_entry_side = OrderSide.BUY

    def _price(self, value):
        if value is None:
            return None
        if isinstance(value, Price):
            return value
        return self._instrument.make_price(float(value))

    def _qty(self, value):
        if isinstance(value, Quantity):
            return value
        value = float(value)
        if value <= 0:
            return Quantity.from_str("0.000")
        return self._instrument.make_qty(value)

    def _notify_event(self):
        check = self.event_check
        if check is not None:
            check()

    # -- cache / portfolio surface --
    def __call__(self, cid):
        return self.order(cid)

    def order(self, cid):
        return self._orders.get(_cid_key(cid))

    def orders(self, *args, **kwargs):
        return list(self._orders.values())

    def orders_open(self, instrument_id=None, **kwargs):
        return [o for o in self._orders.values()
                if o.is_open and not o.is_closed and o.status not in (
                    OrderStatus.CANCELED, OrderStatus.REJECTED,
                    OrderStatus.EXPIRED, OrderStatus.DENIED, OrderStatus.FILLED,
                )]

    def positions_open(self, instrument_id=None, **kwargs):
        return ["POS"] if abs(self.net) > 1e-12 else []

    def instrument(self, instrument_id=None):
        return self._instrument

    @property
    def portfolio(self):
        return SimpleNamespace(net_position=lambda _iid: self.net)

    # -- order lifecycle --
    def _now_ns(self, ts_ms=None):
        if ts_ms is None:
            ts_ms = self.accept_ts_ms
        return (self.base_ms + ts_ms) * 1_000_000

    def submit_order(self, order):
        for tag in order.tags:
            if tag in self.fail_submit_tags_once:
                self.fail_submit_tags_once.discard(tag)
                order.status = OrderStatus.REJECTED
                order.is_open = False
                order.is_closed = True
                self.lifecycle.append(("submit_rejected", str(order.client_order_id), float(order.quantity)))
                self._notify_event()
                return False
        self._orders[str(order.client_order_id)] = order
        self.submissions.append(order)
        self.accept_queue.append(order)
        self.lifecycle.append(("submit", str(order.client_order_id), float(order.quantity), list(order.tags)))
        self._notify_event()
        return True

    def accept(self, order, ts_ms=None):
        if order is None or order._accepted or order.is_closed:
            return
        if order in self.accept_queue:
            self.accept_queue.remove(order)
        order._accepted = True
        order.venue_order_id = VenueOrderId("V-" + str(order.client_order_id))
        order.status = OrderStatus.ACCEPTED
        self.lifecycle.append(("accept", str(order.client_order_id)))
        ts = self._now_ns(ts_ms)
        self.strategy.on_order_accepted(OrderAccepted(
            trader_id=self._trader_id,
            strategy_id=self._strategy_id,
            instrument_id=self._instrument.id,
            client_order_id=order.client_order_id,
            venue_order_id=order.venue_order_id,
            account_id=self._account_id,
            event_id=UUID4(),
            ts_event=ts,
            ts_init=ts,
        ))
        self._notify_event()

    def accept_all(self, ts_ms=None):
        guard = 0
        while self.accept_queue and guard < 50:
            guard += 1
            order = self.accept_queue[0]
            if order.is_closed or getattr(order, "_accepted", False):
                self.accept_queue.remove(order)
                continue
            self.accept(order, ts_ms)

    def modify_order(self, order, quantity=None, trigger_price=None):
        cid = str(order.client_order_id)
        self.modify_calls.append((
            cid,
            None if quantity is None else float(quantity),
            None if trigger_price is None else float(trigger_price),
        ))
        rejects = (
            self.reject_next_modify
            or any(tag in self.reject_modify_tags for tag in order.tags)
        )
        if self.reject_next_modify:
            self.reject_next_modify = False
        if rejects:
            order.is_pending_update = False
            ts = self._now_ns()
            self.strategy.on_order_modify_rejected(OrderModifyRejected(
                trader_id=self._trader_id,
                strategy_id=self._strategy_id,
                instrument_id=self._instrument.id,
                client_order_id=order.client_order_id,
                venue_order_id=order.venue_order_id,
                account_id=self._account_id,
                reason="modify rejected",
                event_id=UUID4(),
                ts_event=ts,
                ts_init=ts,
            ))
            return
        if self.defer_modify:
            order.is_pending_update = True
            order._pending_modify = (quantity, trigger_price)
            self.pending_modifies[cid] = order
            return
        if quantity is not None:
            order.quantity = (quantity if isinstance(quantity, Quantity)
                              else self._instrument.make_qty(float(quantity)))
        if trigger_price is not None:
            order.trigger_price = trigger_price
        order.status = OrderStatus.ACCEPTED
        ts = self._now_ns()
        self.strategy.on_order_updated(OrderUpdated(
            trader_id=self._trader_id,
            strategy_id=self._strategy_id,
            instrument_id=self._instrument.id,
            client_order_id=order.client_order_id,
            venue_order_id=order.venue_order_id,
            account_id=self._account_id,
            quantity=order.quantity,
            price=self._price(order.price),
            trigger_price=self._price(order.trigger_price),
            event_id=UUID4(),
            ts_event=ts,
            ts_init=ts,
        ))
        self._notify_event()

    def complete_modify(self, order):
        quantity, trigger_price = order._pending_modify or (None, None)
        if quantity is not None:
            order.quantity = (quantity if isinstance(quantity, Quantity)
                              else self._instrument.make_qty(float(quantity)))
        if trigger_price is not None:
            order.trigger_price = trigger_price
        order.is_pending_update = False
        order._pending_modify = None
        self.pending_modifies.pop(str(order.client_order_id), None)
        ts = self._now_ns()
        self.strategy.on_order_updated(OrderUpdated(
            trader_id=self._trader_id,
            strategy_id=self._strategy_id,
            instrument_id=self._instrument.id,
            client_order_id=order.client_order_id,
            venue_order_id=order.venue_order_id,
            account_id=self._account_id,
            quantity=order.quantity,
            price=self._price(order.price),
            trigger_price=self._price(order.trigger_price),
            event_id=UUID4(),
            ts_event=ts,
            ts_init=ts,
        ))
        self._notify_event()

    def reject_pending_modify(self, order, ts_ms=0):
        order.is_pending_update = False
        order._pending_modify = None
        self.pending_modifies.pop(str(order.client_order_id), None)
        ts = self._now_ns(ts_ms)
        self.strategy.on_order_modify_rejected(OrderModifyRejected(
            trader_id=self._trader_id,
            strategy_id=self._strategy_id,
            instrument_id=self._instrument.id,
            client_order_id=order.client_order_id,
            venue_order_id=order.venue_order_id,
            account_id=self._account_id,
            reason="modify rejected",
            event_id=UUID4(),
            ts_event=ts,
            ts_init=ts,
        ))
        self._notify_event()

    def reject_order(self, order, ts_ms=0, reason="venue rejected"):
        if order.is_closed:
            return
        if order in self.accept_queue:
            self.accept_queue.remove(order)
        order.is_open = False
        order.is_closed = True
        order.status = OrderStatus.REJECTED
        self.lifecycle.append(("rejected", str(order.client_order_id)))
        ts = self._now_ns(ts_ms)
        self.strategy.on_order_rejected(OrderRejected(
            trader_id=self._trader_id,
            strategy_id=self._strategy_id,
            instrument_id=self._instrument.id,
            client_order_id=order.client_order_id,
            account_id=self._account_id,
            reason=str(reason),
            event_id=UUID4(),
            ts_event=ts,
            ts_init=ts,
            due_post_only=False,
        ))
        self._notify_event()

    def cancel_order(self, order):
        self.cancel_calls.append(str(order.client_order_id))
        self.lifecycle.append(("cancel_request", str(order.client_order_id)))
        if not self.auto_cancel_ack:
            order.is_pending_cancel = True
            self.pending_cancels.append(order)
            self._notify_event()
            return True
        self._finish_cancel(order)
        return True

    def _finish_cancel(self, order, ts_ms=None):
        order.is_pending_cancel = False
        order.is_open = False
        order.is_closed = True
        order.status = OrderStatus.CANCELED
        self.lifecycle.append(("canceled", str(order.client_order_id)))
        ts = self._now_ns(ts_ms)
        self.strategy.on_order_canceled(OrderCanceled(
            trader_id=self._trader_id,
            strategy_id=self._strategy_id,
            instrument_id=self._instrument.id,
            client_order_id=order.client_order_id,
            venue_order_id=order.venue_order_id,
            account_id=self._account_id,
            event_id=UUID4(),
            ts_event=ts,
            ts_init=ts,
        ))
        self._notify_event()

    def ack_cancel(self, order, ts_ms=None):
        if order in self.pending_cancels:
            self.pending_cancels.remove(order)
        self._finish_cancel(order, ts_ms)

    def close_all_positions(self, instrument_id=None):
        qty = abs(self.net)
        if qty <= 0.0:
            return True
        side = OrderSide.SELL if self.net > 0 else OrderSide.BUY
        order = self.factory.market(
            instrument_id=self._instrument.id, order_side=side,
            quantity=self._instrument.make_qty(qty), reduce_only=True,
            tags=["RTB-LEG:exit:close_all"],
        )
        self._orders[str(order.client_order_id)] = order
        self.submissions.append(order)
        self.close_orders.append(order)
        self.accept_queue.append(order)
        return True

    # -- fills / position events --
    def _position_event(
        self, ts_ms, position_id, quantity, last_qty, last_px, kind="opened",
    ):
        ts = (self.base_ms + ts_ms) * 1_000_000
        pid = PositionId(str(position_id))
        opening = ClientOrderId("O-OPEN")
        qty = self._qty(abs(float(quantity)))
        last_q = self._qty(abs(float(last_qty)))
        px = self._price(last_px if last_px is not None else self._avg_entry or 50_000.0)
        pnl = Money(float(self.realized_pnl or 0.0), USDT)
        entry = self._position_entry_side
        if kind == "closed":
            side = PositionSide.FLAT
            signed = 0.0
            return PositionClosed(
                trader_id=self._trader_id,
                strategy_id=self._strategy_id,
                instrument_id=self._instrument.id,
                position_id=pid,
                account_id=self._account_id,
                opening_order_id=opening,
                closing_order_id=ClientOrderId("O-CLOSE"),
                entry=entry,
                side=side,
                signed_qty=signed,
                quantity=Quantity.from_str("0.000"),
                peak_qty=qty,
                last_qty=last_q,
                last_px=px,
                currency=USDT,
                avg_px_open=float(self._avg_entry or 0.0),
                avg_px_close=float(last_px or 0.0),
                realized_return=0.0,
                realized_pnl=pnl,
                event_id=UUID4(),
                ts_opened=ts,
                ts_closed=ts,
                duration_ns=0,
                ts_init=ts,
            )
        side = PositionSide.LONG if self.net >= 0 else PositionSide.SHORT
        common = dict(
            trader_id=self._trader_id,
            strategy_id=self._strategy_id,
            instrument_id=self._instrument.id,
            position_id=pid,
            account_id=self._account_id,
            opening_order_id=opening,
            entry=entry,
            side=side,
            signed_qty=float(self.net),
            quantity=qty,
            peak_qty=qty,
            last_qty=last_q,
            last_px=px,
            currency=USDT,
            avg_px_open=float(self._avg_entry or 0.0),
            realized_pnl=pnl,
            event_id=UUID4(),
            ts_event=ts,
            ts_init=ts,
        )
        if kind == "opened":
            return PositionOpened(**common)
        return PositionChanged(
            **common,
            avg_px_close=float(last_px or 0.0),
            realized_return=0.0,
            unrealized_pnl=Money(0, USDT),
            ts_opened=ts,
        )

    def fill_order(self, order, qty, price, ts_ms, *, position_id="POS-1",
                   commission=None, trigger_position_event=True):
        if float(qty) <= 1e-12:
            self._notify_event()
            return
        self.accept_ts_ms = ts_ms
        side = order.side
        side_str = "BUY" if side == OrderSide.BUY else "SELL"
        is_entry = "RTB-LEG:entry" in order.tags
        if self.enforce_reduce_only and order.is_reduce_only and not is_entry:
            reduces = (side == OrderSide.SELL and self.net > 1e-12) or (
                side == OrderSide.BUY and self.net < -1e-12
            )
            qty = min(float(qty), abs(self.net)) if reduces else 0.0
            if qty <= 1e-12:
                self.lifecycle.append(("reduce_only_no_fill", str(order.client_order_id)))
                self._notify_event()
                return
        prev_net = self.net
        if is_entry and abs(prev_net) < 1e-12:
            self._position_entry_side = side
        signed = qty if side == OrderSide.BUY else -qty
        new_net = prev_net + signed
        if abs(new_net) < 1e-12:
            new_net = 0.0
        self.net = new_net
        self.net_history.append(self.net)

        fill_commission = (
            float(commission) if commission is not None
            else qty * price * (self.maker_fee if order.is_post_only else self.taker_fee)
        )
        if is_entry:
            self._entry_notional += qty * price
            self._entry_qty += qty
            self._avg_entry = self._entry_notional / self._entry_qty
        else:
            if prev_net > 0:
                self.realized_pnl += (price - self._avg_entry) * qty
            elif prev_net < 0:
                self.realized_pnl += (self._avg_entry - price) * qty
            if abs(self.net) < 1e-12:
                self._entry_notional = 0.0
                self._entry_qty = 0.0
                self._avg_entry = 0.0

        order.filled_qty = round(float(order.filled_qty) + qty, 12)
        if float(order.filled_qty) >= float(order.quantity) - 1e-12:
            order.filled_qty = float(order.quantity)
            order.is_open = False
            order.is_closed = True
            order.status = OrderStatus.FILLED
        else:
            order.status = OrderStatus.PARTIALLY_FILLED

        ts = (self.base_ms + ts_ms) * 1_000_000
        fill_order_side = side
        event = OrderFilled(
            trader_id=self._trader_id,
            strategy_id=self._strategy_id,
            instrument_id=self._instrument.id,
            client_order_id=order.client_order_id,
            venue_order_id=(order.venue_order_id or VenueOrderId("V-" + str(order.client_order_id))),
            account_id=self._account_id,
            trade_id=TradeId("T-%d" % (len(self.fills) + 1)),
            position_id=PositionId(str(position_id)),
            order_side=fill_order_side,
            order_type=order.order_type,
            last_qty=self._qty(qty),
            last_px=self._price(price),
            currency=USDT,
            commission=Money(float(fill_commission), USDT),
            liquidity_side=(LiquiditySide.MAKER if order.is_post_only else LiquiditySide.TAKER),
            event_id=UUID4(),
            ts_event=ts,
            ts_init=ts,
        )
        self.fills.append({
            "client_order_id": str(order.client_order_id),
            "qty": qty, "price": price, "commission": fill_commission,
            "is_entry": is_entry, "tags": list(order.tags), "ts_ms": ts_ms,
        })
        self.lifecycle.append(("fill", str(order.client_order_id), float(qty), bool(is_entry)))
        self.strategy.on_order_filled(event)
        if trigger_position_event:
            if is_entry:
                if abs(prev_net) < 1e-12:
                    self.strategy.on_position_opened(
                        self._position_event(ts_ms, position_id, abs(self.net), qty, price, "opened")
                    )
                else:
                    self.strategy.on_position_changed(
                        self._position_event(ts_ms, position_id, abs(self.net), qty, price, "changed")
                    )
            else:
                if abs(self.net) < 1e-12:
                    self.strategy.on_position_closed(
                        self._position_event(ts_ms, position_id, 0.0, qty, price, "closed")
                    )
                else:
                    self.strategy.on_position_changed(
                        self._position_event(ts_ms, position_id, abs(self.net), qty, price, "changed")
                    )
        self._notify_event()

    def expire_order(self, order, ts_ms, reason="ioc expired"):
        if order in self.accept_queue:
            self.accept_queue.remove(order)
        order.is_open = False
        order.is_closed = True
        order.status = OrderStatus.EXPIRED
        ts = (self.base_ms + ts_ms) * 1_000_000
        self.strategy.on_order_expired(OrderExpired(
            trader_id=self._trader_id,
            strategy_id=self._strategy_id,
            instrument_id=self._instrument.id,
            client_order_id=order.client_order_id,
            venue_order_id=order.venue_order_id,
            account_id=self._account_id,
            event_id=UUID4(),
            ts_event=ts,
            ts_init=ts,
        ))
        self._notify_event()

    # -- inspection helpers --
    def tagged(self, tag: str):
        return [o for o in self._orders.values() if tag in o.tags]

    def active_stops(self):
        return [o for o in self.tagged("RTB-LEG:stop_loss")
                if o.is_open and not o.is_closed]

    def active_tps(self):
        return [o for o in self._orders.values()
                if o.is_open and not o.is_closed and any(
                    tag in ("RTB-LEG:take_profit_1", "RTB-LEG:take_profit_2")
                    for tag in o.tags
                )]

    def stop_trigger(self):
        stops = self.tagged("RTB-LEG:stop_loss")
        assert stops, "no stop order submitted"
        return float(stops[-1].trigger_price)


class _HarnessStrategy(YAMLSignalStrategy):
    @property
    def cache(self):
        return self._venue

    @property
    def order_factory(self):
        return self._venue.factory

    @property
    def portfolio(self):
        return self._venue.portfolio


def _build(tmp_path: Path, name: str, *, entry_order="market", direction="LONG",
           mode="on_change", live=False, tp1_close_pct=50.0,
           stop_loss=None, take_profit_2=True, position_size=None,
           entry_qty_override=None):
    evaluation = (
        {"mode": "interval", "interval_seconds": 1}
        if mode == "interval"
        else ... if mode == "bar_close"
        else {"mode": "on_change"}
    )
    extra = {
        "direction": direction,
        "cooldown_seconds": 3600,
        "max_daily_trades": 10,
        "required_conditions": [{
            "module": "general", "indicator": "ohlcv_close",
            "operator": ">", "value": 0, "description": "always true",
        }],
        "stop_loss": stop_loss if stop_loss is not None else {
            "type": "fixed_pct", "value": 0.5,
        },
        "take_profit": {"type": "rr_ratio", "value": 2.0},
        "position_size": position_size or {
            "sizing_mode": "fixed_usd", "fixed_usd_amount": 1000.0,
        },
        "exit_config": {
            "trailing": {"enabled": False},
            "tp1_close_pct": tp1_close_pct,
            "context_invalidation": False,
            "max_hold_seconds": 0,
        },
    }
    if take_profit_2:
        extra["take_profit_2"] = {"type": "rr_ratio", "value": 3.0}
    if entry_order != "market":
        extra["execution"] = {
            "entry_order": entry_order, "max_slippage_bps": 10,
        }
    _write_yaml(tmp_path, name, evaluation=evaluation, extra=extra)
    instrument = make_instrument(taker_fee=0.00055, maker_fee=0.0002)
    adapter = RegistryAdapter()
    cfg = YAMLSignalStrategyConfig(
        strategies_dir=str(tmp_path),
        registry=adapter,
        backtest_mode="precise",
        backtest_config=BacktestConfig(
            strategy_file=str(tmp_path), strategy_name=name,
            execution_mode="nautilus_trade_fill", initial_capital=100_000.0,
            leverage=5, native_bracket_exits=True,
            liquidation_halt_enabled=False, funding_settlement_enabled=False,
        ),
        strategy_name=name, execution_mode="nautilus_trade_fill",
        live_mode=False,
    )
    strat = _HarnessStrategy(cfg)
    venue = _Venue(instrument, strat)
    strat._venue = venue
    strat._sim = None
    strat._native_bracket_exits = True
    strat._instrument_id = instrument.id
    strat._intrabar_replay_quotes_loaded = True
    if entry_qty_override is not None:
        strat._native_entry_quantity = lambda sig, price: float(entry_qty_override)
    strat.submit_order = venue.submit_order
    strat.modify_order = venue.modify_order
    strat.cancel_order = venue.cancel_order
    strat.close_all_positions = venue.close_all_positions
    strat._strategies = load_strategies(
        str(tmp_path), strategy_name=name, strict=True,
    )
    strat._evaluation_config_cache = None
    strat._bridge = RegistryBridge(adapter, mode="precise")
    mm = MarketModeClassifier(strat._bridge)
    mm._backtest_mode = True
    strat._market_mode = mm
    ce = ContextEvaluator(strat._bridge, mm)
    ce._backtest_mode = True
    strat._context_evaluator = ce
    te = TriggerEvaluator(strat._bridge, freshness_tracker=None)
    te._backtest_mode = True
    te._backtest_mode_str = "precise"
    strat._trigger_evaluator = te
    strat._freshness_tracker = None
    strat._context = _valid_context(_BASE_MS)
    if live:
        strat._config.live_mode = True
        strat._native_bracket_exits = True
    from backend_nautilus.tests._t5k_fault_guard import track_strategy
    track_strategy(strat)
    return strat, venue, instrument


def _settle_deferred_targets(venue, strat, ts_ms: int = 2100,
                             price: float = 50_000.0):
    """Advance past the request-budget slot that defers the second target."""
    strat.on_trade_tick(_trade_tick(ts_ms, price))
    venue.accept_all(ts_ms + 10)


def _trade_tick(ts_ms: int, price: float):
    return _make_trade_tick((_BASE_MS + ts_ms) * 1_000_000, price)


def _quote(ts_ms: int, price: float):
    ns = (_BASE_MS + ts_ms) * 1_000_000
    return SimpleNamespace(
        ts_event=ns, bid_price=price, ask_price=price,
        bid_size=1.0, ask_size=1.0,
    )


def _place_entry(strat, venue, *, entry_order="market", price=50000.0,
                 decision_ms=1000, flush_ms=1010):
    strat._bridge._adapter.set("ohlcv_close", price)
    strat.on_trade_tick(_trade_tick(decision_ms, price))
    if entry_order == "market":
        strat.on_trade_tick(_trade_tick(flush_ms, price))
    else:
        strat.on_quote_tick(_quote(flush_ms, price))
    entries = venue.tagged("RTB-LEG:entry")
    assert len(entries) == 1, entries
    entry = entries[0]
    venue.accept(entry, flush_ms)
    return entry


def _slice_plan(total: float, n: int, *, same_ts: bool, base_ts: int = 1500,
                prices=None, step: int = 10):
    qty = round(total / n, 3)
    slices = []
    remaining = total
    for i in range(n):
        q = qty if i < n - 1 else round(remaining, 3)
        remaining = round(remaining - q, 6)
        price = prices[i] if prices is not None else 50000.0
        ts = base_ts if same_ts else base_ts + i * step
        slices.append((q, price, ts))
    assert abs(sum(s[0] for s in slices) - total) < 1e-9
    return slices


def _assert_final_flat_once(strat, venue, instrument, *, total_qty,
                            entry_fee_expected, entry_vwap):
    assert venue.net == pytest.approx(0.0, abs=1e-9)
    assert strat._current_position is None
    assert strat._native_open_trade is None
    assert strat._pending_intrabar_protection is None
    assert strat._pending_intrabar_stop_exit is None
    assert strat._pending_native_exit is None
    assert len(strat.signals) == 1
    name = strat.signals[0].strategy_name
    assert strat._daily_count.get(name, 0) == 1
    closed = [t for t in strat.native_trade_history if t.get("status") == "CLOSED"]
    assert closed
    assert sum(float(t["entry_quantity"]) for t in closed) == pytest.approx(total_qty, abs=1e-9)
    assert sum(float(t["entry_fee"]) for t in closed) == pytest.approx(entry_fee_expected, abs=1e-8)
    for t in closed:
        assert float(t["entry_price"]) == pytest.approx(entry_vwap, abs=1e-8)
        assert t.get("exit_reason") in ("stop_loss", "trailing_stop")
    assert sum(float(t.get("exit_fill_quantity") or 0.0) for t in closed) == pytest.approx(
        total_qty, abs=1e-9
    )


# ─────────────────────────────────────────────────────────────────────────────
# S6 — every filled slice keeps SL/TP sized to the opened quantity
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("mode", ["on_change", "interval"])
@pytest.mark.parametrize("entry_order", ["market", "limit_fok", "limit_ioc"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("n_slices", [2, 5])
@pytest.mark.parametrize("same_ts", [True, False])
def test_entry_slices_after_stop_accepted_keep_stop_and_targets_sized(
    tmp_path, mode, entry_order, direction, n_slices, same_ts,
):
    name = f"after_accept_{mode}_{entry_order}_{direction}_{n_slices}_{int(same_ts)}"
    strat, venue, instrument = _build(
        tmp_path, name, entry_order=entry_order, direction=direction,
        mode=mode, live=False,
    )
    entry = _place_entry(strat, venue, entry_order=entry_order)
    total = float(entry.quantity)
    assert total == pytest.approx(0.1)
    expected_stop = (
        50_000.0 * 0.995 if direction == "LONG" else 50_000.0 * 1.005
    )
    prices = [50_000.0 + (i * 0.5 if direction == "LONG" else -i * 0.5)
              for i in range(n_slices)]
    slices = _slice_plan(total, n_slices, same_ts=same_ts, prices=prices)

    filled = 0.0
    for idx, (qty, price, ts) in enumerate(slices):
        venue.fill_order(entry, qty, price, ts)
        filled += qty
        if idx == 0:
            stops = venue.active_stops()
            assert len(stops) == 1
            stop = stops[0]
            # Market entries initially size the stop to the full intended order
            # quantity (pre-existing behavior); taker LIMIT starts at the first fill.
            if entry_order == "market":
                assert float(stop.quantity) >= filled - 1e-9
            else:
                assert float(stop.quantity) == pytest.approx(filled, abs=1e-9)
            venue.accept_all(ts)
        else:
            venue.accept_all(ts)
        active_stops = venue.active_stops()
        assert len(active_stops) == 1, [o for o in venue.tagged("RTB-LEG:stop_loss")]
        if entry_order != "market" or idx >= 1:
            assert float(active_stops[0].quantity) == pytest.approx(filled, abs=1e-9), (
                name, idx, filled, active_stops[0]
            )
        else:
            assert float(active_stops[0].quantity) >= filled - 1e-9
        assert float(active_stops[0].trigger_price) == pytest.approx(expected_stop, abs=1e-6)
        tps = venue.active_tps()
        if tps:
            assert sum(float(o.quantity) for o in tps) <= filled + 1e-9

    # TP1/TP2 split over the final filled quantity.
    tps = venue.active_tps()
    assert len(tps) == 2
    by_tag = {o.tags[0]: o for o in tps}
    assert float(by_tag["RTB-LEG:take_profit_1"].quantity) == pytest.approx(total * 0.5, abs=1e-9)
    assert float(by_tag["RTB-LEG:take_profit_2"].quantity) == pytest.approx(total * 0.5, abs=1e-9)
    assert (float(by_tag["RTB-LEG:take_profit_1"].quantity)
            + float(by_tag["RTB-LEG:take_profit_2"].quantity)) == pytest.approx(total, abs=1e-9)

    stop = venue.active_stops()[0]
    venue.fill_order(stop, total, expected_stop, 3000)
    entry_fills = [f for f in venue.fills if f["is_entry"]]
    fee_expected = sum(f["commission"] for f in entry_fills)
    vwap = sum(f["qty"] * f["price"] for f in entry_fills) / sum(f["qty"] for f in entry_fills)
    _assert_final_flat_once(
        strat, venue, instrument, total_qty=total,
        entry_fee_expected=fee_expected, entry_vwap=vwap,
    )


@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize("entry_order", ["market", "limit_fok", "limit_ioc"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_entry_slices_between_submission_and_acceptance_resize_stop(
    tmp_path, live, entry_order, direction,
):
    name = f"in_flight_{int(live)}_{entry_order}_{direction}"
    strat, venue, instrument = _build(
        tmp_path, name, entry_order=entry_order, direction=direction,
        live=live,
    )
    entry = _place_entry(strat, venue, entry_order=entry_order)
    total = float(entry.quantity)
    slices = _slice_plan(total, 5, same_ts=False,
                         prices=[49_990.0 + i * 2.0 for i in range(5)])
    stop_accepted = False
    filled = 0.0
    for idx, (qty, price, ts) in enumerate(slices):
        venue.fill_order(entry, qty, price, ts)
        filled += qty
        if not stop_accepted:
            # Stop has been submitted but not yet accepted while later slices arrive.
            assert len(venue.tagged("RTB-LEG:stop_loss")) >= 1
            if idx == 4:
                venue.accept_all(ts)
                stop_accepted = True
        else:
            venue.accept_all(ts)
    venue.accept_all(3500)
    _settle_deferred_targets(venue, strat, 3600)
    stops = venue.active_stops()
    assert len(stops) == 1, [o for o in venue.tagged("RTB-LEG:stop_loss")]
    assert float(stops[0].quantity) == pytest.approx(total, abs=1e-9)
    tps = venue.active_tps()
    assert len(tps) == 2
    assert sum(float(o.quantity) for o in tps) == pytest.approx(total, abs=1e-9)
    stop_candidates = [o for o in venue.tagged("RTB-LEG:stop_loss") if o.is_open]
    assert len(stop_candidates) == 1
    stop_price = float(stop_candidates[0].trigger_price)
    venue.fill_order(stop_candidates[0], total, stop_price, 4000)
    entry_fills = [f for f in venue.fills if f["is_entry"]]
    fee_expected = sum(f["commission"] for f in entry_fills)
    vwap = sum(f["qty"] * f["price"] for f in entry_fills) / sum(f["qty"] for f in entry_fills)
    _assert_final_flat_once(
        strat, venue, instrument, total_qty=total,
        entry_fee_expected=fee_expected, entry_vwap=vwap,
    )


@pytest.mark.parametrize("entry_order", ["market", "limit_fok", "limit_ioc"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_entry_slices_before_stop_submission_use_final_filled_quantity(
    tmp_path, entry_order, direction,
):
    name = f"before_sub_{entry_order}_{direction}"
    strat, venue, instrument = _build(tmp_path, name, entry_order=entry_order,
                                      direction=direction)
    venue.fail_submit_tags_once.add("RTB-LEG:stop_loss")
    entry = _place_entry(strat, venue, entry_order=entry_order)
    total = float(entry.quantity)
    slices = _slice_plan(total, 5, same_ts=False)
    for idx, (qty, price, ts) in enumerate(slices):
        venue.fill_order(entry, qty, price, ts)
        if idx == 0:
            assert venue.tagged("RTB-LEG:stop_loss") == []
            assert strat._pending_intrabar_protection is not None
    # Next trade retries the waiting stop submission with the full filled qty.
    strat.on_trade_tick(_trade_tick(2500, 50_000.0))
    venue.accept_all(2510)
    stops = venue.active_stops()
    assert len(stops) == 1
    assert float(stops[0].quantity) == pytest.approx(total, abs=1e-9)
    tps = venue.active_tps()
    assert len(tps) == 2
    assert sum(float(o.quantity) for o in tps) == pytest.approx(total, abs=1e-9)
    stop_price = float(stops[0].trigger_price)
    venue.fill_order(stops[0], total, stop_price, 3000)
    entry_fills = [f for f in venue.fills if f["is_entry"]]
    vwap = sum(f["qty"] * f["price"] for f in entry_fills) / sum(f["qty"] for f in entry_fills)
    _assert_final_flat_once(
        strat, venue, instrument, total_qty=total,
        entry_fee_expected=sum(f["commission"] for f in entry_fills),
        entry_vwap=vwap,
    )


# ─────────────────────────────────────────────────────────────────────────────
# T5b — TP1 partial resizes the live intrabar stop for every entry order type
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("entry_order", ["market", "limit_fok", "limit_ioc"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_live_tp1_partial_resizes_stop_to_remaining_for_all_entry_orders(
    tmp_path, entry_order, direction,
):
    name = f"live_tp1_resize_{entry_order}_{direction}"
    strat, venue, instrument = _build(
        tmp_path, name, entry_order=entry_order, direction=direction,
        mode="on_change", live=True, tp1_close_pct=50.0,
    )
    entry = _place_entry(strat, venue, entry_order=entry_order)
    total = float(entry.quantity)
    assert total == pytest.approx(0.1)
    venue.fill_order(entry, total, 50_000.0, 1500)
    venue.accept_all(1500)
    stops = venue.active_stops()
    assert len(stops) == 1
    assert float(stops[0].quantity) == pytest.approx(total, abs=1e-9)
    tp1 = [o for o in venue.active_tps() if o.tags[0] == "RTB-LEG:take_profit_1"][0]
    tp1_px = float(tp1.price)
    half = total * 0.5
    venue.fill_order(tp1, half, tp1_px, 2000)
    venue.accept_all(2000)
    # The live stop must be reduced to the venue-confirmed remainder (0.05), so
    # the venue's reduce-only clamp never refills a surviving full-size order.
    stops = venue.active_stops()
    assert len(stops) == 1, [o for o in venue.tagged("RTB-LEG:stop_loss")]
    assert float(stops[0].quantity) == pytest.approx(half, abs=1e-9), (
        entry_order, float(stops[0].quantity), venue.modify_calls,
        venue.cancel_calls,
    )
    stop_px = float(stops[0].trigger_price)
    venue.fill_order(stops[0], half, stop_px, 3000)
    venue.accept_all(3000)
    assert venue.net == pytest.approx(0.0, abs=1e-9)
    assert strat._current_position is None
    assert strat._native_open_trade is None
    assert all(
        float(o.filled_qty) <= float(o.quantity) + 1e-9
        for o in venue.tagged("RTB-LEG:stop_loss")
    )


# ─────────────────────────────────────────────────────────────────────────────
# Partial IOC -> expired, and modify rejected/racing
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_ioc_partial_then_expired_keeps_confirmed_fill_once(tmp_path, direction):
    name = f"ioc_expired_{direction}"
    strat, venue, instrument = _build(tmp_path, name, entry_order="limit_ioc",
                                      direction=direction)
    entry = _place_entry(strat, venue, entry_order="limit_ioc")
    venue.fill_order(entry, 0.02, 50_000.0, 1500)
    venue.accept_all(1501)
    stops = venue.active_stops()
    assert len(stops) == 1
    assert float(stops[0].quantity) == pytest.approx(0.02, abs=1e-9)
    venue.expire_order(entry, 1600)
    assert len(strat.signals) == 1
    assert strat._daily_count.get(name, 0) == 1
    assert strat._current_position is not None
    stops = venue.active_stops()
    assert len(stops) == 1
    assert float(stops[0].quantity) == pytest.approx(0.02, abs=1e-9)
    assert venue.net == pytest.approx(0.02 if direction == "LONG" else -0.02)
    stop_price = float(stops[0].trigger_price)
    venue.fill_order(stops[0], 0.02, stop_price, 3000)
    entry_fills = [f for f in venue.fills if f["is_entry"]]
    vwap = sum(f["qty"] * f["price"] for f in entry_fills) / sum(f["qty"] for f in entry_fills)
    _assert_final_flat_once(
        strat, venue, instrument, total_qty=0.02,
        entry_fee_expected=sum(f["commission"] for f in entry_fills),
        entry_vwap=vwap,
    )


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_modify_rejected_on_stop_growth_recovers_without_naked_remainder(
    tmp_path, direction,
):
    name = f"mod_reject_{direction}"
    strat, venue, instrument = _build(tmp_path, name, entry_order="limit_ioc",
                                      direction=direction, live=False)
    entry = _place_entry(strat, venue, entry_order="limit_ioc")
    venue.fill_order(entry, 0.02, 50_000.0, 1500)
    venue.accept_all(1501)
    stop = venue.active_stops()[0]
    assert float(stop.quantity) == pytest.approx(0.02, abs=1e-9)

    venue.reject_next_modify = True
    venue.fill_order(entry, 0.03, 50_010.0, 2000)
    venue.accept_all(2010)
    # The rejected amend must not leave only 0.02 protected out of 0.05.
    stops = venue.active_stops()
    assert len(stops) == 1
    assert float(stops[0].quantity) == pytest.approx(0.05, abs=1e-9)
    venue.fill_order(entry, 0.05, 50_020.0, 2200)
    venue.accept_all(2210)
    stops = venue.active_stops()
    assert len(stops) == 1
    assert float(stops[0].quantity) == pytest.approx(0.10, abs=1e-9)
    stop_price = float(stops[0].trigger_price)
    venue.fill_order(stops[0], 0.10, stop_price, 3000)
    entry_fills = [f for f in venue.fills if f["is_entry"]]
    vwap = sum(f["qty"] * f["price"] for f in entry_fills) / sum(f["qty"] for f in entry_fills)
    _assert_final_flat_once(
        strat, venue, instrument, total_qty=0.10,
        entry_fee_expected=sum(f["commission"] for f in entry_fills),
        entry_vwap=vwap,
    )


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_modify_racing_with_stop_fill_closes_remainder_no_reversal(
    tmp_path, direction,
):
    name = f"mod_race_{direction}"
    strat, venue, instrument = _build(tmp_path, name, entry_order="limit_ioc",
                                      direction=direction, live=False)
    entry = _place_entry(strat, venue, entry_order="limit_ioc")
    venue.fill_order(entry, 0.02, 50_000.0, 1500)
    venue.accept_all(1501)
    stop = venue.active_stops()[0]
    venue.defer_modify = True
    venue.fill_order(entry, 0.03, 50_010.0, 2000)
    # Growth modify is queued, not applied, when the old stop fills first.
    assert str(stop.client_order_id) in {c[0] for c in venue.modify_calls}
    stop_price = float(stop.trigger_price)
    venue.fill_order(stop, 0.02, stop_price, 2100)
    # A late entry slice can still arrive while the close of the remainder is pending.
    venue.reject_pending_modify(stop, 2150)
    venue.fill_order(entry, 0.05, 50_020.0, 2200)
    # Flush/next-trade close + fill any close orders until flat.
    for step in range(6):
        if venue.net == 0.0:
            break
        strat.on_trade_tick(_trade_tick(2300 + step * 20, stop_price))
        venue.accept_all(2300 + step * 20)
        for close in list(venue.close_orders):
            if close.is_open and not close.is_closed:
                venue.fill_order(close, min(close.leaves_qty, abs(venue.net)),
                                 stop_price, 2350 + step * 20)
    assert all(n >= -1e-9 for n in venue.net_history) if direction == "LONG" else all(
        n <= 1e-9 for n in venue.net_history
    )
    assert venue.net == pytest.approx(0.0, abs=1e-9)
    assert strat._current_position is None
    assert strat._native_open_trade is None
    assert len(strat.signals) == 1
    closed = [t for t in strat.native_trade_history if t.get("status") == "CLOSED"]
    assert sum(float(t["entry_quantity"]) for t in closed) == pytest.approx(0.10, abs=1e-9)
    assert sum(float(t.get("exit_fill_quantity") or 0.0) for t in closed) == pytest.approx(0.10, abs=1e-9)


# ─────────────────────────────────────────────────────────────────────────────
# Stop triggered while slices still arrive
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_stop_triggered_while_slices_arrive_closes_late_slice(tmp_path, live, direction):
    name = f"stop_late_{int(live)}_{direction}"
    strat, venue, instrument = _build(tmp_path, name, entry_order="limit_ioc",
                                      direction=direction, live=live)
    entry = _place_entry(strat, venue, entry_order="limit_ioc")
    total = float(entry.quantity)
    entry_price = 50_000.0
    venue.fill_order(entry, 0.02, entry_price, 1500)
    # Stop submitted but not accepted; stop price crosses before remaining slices fill.
    stop = venue.tagged("RTB-LEG:stop_loss")[0]
    stop_price = float(stop.trigger_price)
    strat.on_trade_tick(_trade_tick(1600, stop_price))
    if not live:
        # Backtest schedules the close and submits it on the next processed trade.
        strat.on_trade_tick(_trade_tick(1610, stop_price))
    venue.accept_all(1610)
    assert venue.close_orders, "close not submitted after stop passed"
    close_order = venue.close_orders[-1]
    # Remaining entry slices fill after the stop was triggered/close submitted.
    venue.fill_order(entry, 0.03, entry_price, 1700)
    venue.fill_order(entry, 0.05, entry_price, 1710)
    # Let any replacement/follow-up closes flush, then fill them.
    for step in range(8):
        if venue.net == 0.0:
            break
        for close in list(venue.close_orders):
            if close.is_open and not close.is_closed:
                venue.fill_order(close, min(float(close.quantity), abs(venue.net)),
                                 stop_price, 1800 + step * 10)
        if venue.net == 0.0:
            break
        strat.on_trade_tick(_trade_tick(1900 + step * 20, stop_price))
        venue.accept_all(1900 + step * 20)
    assert all(n >= -1e-9 for n in venue.net_history) if direction == "LONG" else all(
        n <= 1e-9 for n in venue.net_history
    )
    assert venue.net == pytest.approx(0.0, abs=1e-9)
    assert strat._current_position is None
    assert strat._native_open_trade is None
    assert len(strat.signals) == 1
    assert strat._daily_count.get(name, 0) == 1
    closed = [t for t in strat.native_trade_history if t.get("status") == "CLOSED"]
    assert sum(float(t["entry_quantity"]) for t in closed) == pytest.approx(total, abs=1e-9)
    assert sum(float(t.get("exit_fill_quantity") or 0.0) for t in closed) == pytest.approx(
        total, abs=1e-9
    )
    entry_fills = [f for f in venue.fills if f["is_entry"]]
    assert sum(float(t["entry_fee"]) for t in closed) == pytest.approx(
        sum(f["commission"] for f in entry_fills), abs=1e-8
    )


# ─────────────────────────────────────────────────────────────────────────────
# TP split and tiny remainders under minimum quantity
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("live", [False, True])
def test_tp_split_over_final_quantity_and_tiny_remainder(tmp_path, live):
    name = f"tiny_tp_{int(live)}"
    strat, venue, instrument = _build(
        tmp_path, name, entry_order="limit_ioc", live=live,
        tp1_close_pct=10.0, position_size={
            "sizing_mode": "fixed_usd", "fixed_usd_amount": 40.0,
        },
    )
    entry = _place_entry(strat, venue, entry_order="limit_ioc")
    total = float(entry.quantity)
    assert total == pytest.approx(0.004, abs=1e-9)
    # Two slices whose TP1 allocation (10%) rounds below the instrument step.
    venue.fill_order(entry, 0.002, 50_000.0, 1500)
    venue.accept_all(1501)
    venue.fill_order(entry, 0.002, 50_000.0, 1600)
    venue.accept_all(1601)
    stops = venue.active_stops()
    assert len(stops) == 1
    assert float(stops[0].quantity) == pytest.approx(0.004, abs=1e-9)
    # No zero-quantity order may exist; TP2 covers the whole remainder and
    # TP1+TP2 never exceed the final quantity.
    for order in venue.tagged("RTB-LEG:take_profit_1") + venue.tagged("RTB-LEG:take_profit_2"):
        assert float(order.quantity) > 0.0
    tps = venue.active_tps()
    assert sum(float(o.quantity) for o in tps) <= 0.004 + 1e-9
    tp2 = [o for o in tps if o.tags[0] == "RTB-LEG:take_profit_2"]
    if tp2:
        assert float(tp2[0].quantity) == pytest.approx(0.004, abs=1e-9)
    stop_price = float(stops[0].trigger_price)
    venue.fill_order(stops[0], 0.004, stop_price, 2500)
    entry_fills = [f for f in venue.fills if f["is_entry"]]
    _assert_final_flat_once(
        strat, venue, instrument, total_qty=0.004,
        entry_fee_expected=sum(f["commission"] for f in entry_fills),
        entry_vwap=sum(f["qty"] * f["price"] for f in entry_fills) / 0.004,
    )


def test_non_intrabar_live_native_brackets_market_slices_are_covered(tmp_path):
    """Pre-existing bar_close --native-brackets live market entry check (T5a).

    It sizes the first native stop to the FULL intended entry quantity, so the
    later slices of the same market order never leave part of the position
    without a stop even though the intrabar growth branch does not run here.
    """
    name = "bar_close_live_mkt"
    strat, venue, instrument = _build(
        tmp_path, name, entry_order="market", direction="LONG",
        mode="bar_close", live=True,
    )
    strat._bridge._adapter.set("ohlcv_close", 50_000.0)
    strat._evaluate(_BASE_MS + 1000)
    entries = venue.tagged("RTB-LEG:entry")
    assert len(entries) == 1
    entry = entries[0]
    venue.accept(entry, 1000)
    total = float(entry.quantity)
    for idx, (qty, ts) in enumerate([(0.02, 1500), (0.03, 1600), (0.05, 1700)]):
        venue.fill_order(entry, qty, 50_000.0, ts)
        venue.accept_all(ts)
        stops = venue.active_stops()
        assert len(stops) == 1
        assert float(stops[0].quantity) >= abs(venue.net) - 1e-9
        assert float(stops[0].quantity) == pytest.approx(total, abs=1e-9)
    # Confirm the intended full-quantity stop closes the whole position on fill.
    stop = venue.active_stops()[0]
    venue.fill_order(stop, total, float(stop.trigger_price), 2500)
    assert venue.net == pytest.approx(0.0, abs=1e-9)
    assert strat._current_position is None


# ─────────────────────────────────────────────────────────────────────────────
# Seeded randomized slice/acceptance sweep
# ─────────────────────────────────────────────────────────────────────────────

def _protection_quantity(strat, venue):
    accepted_qty = sum(float(o.quantity) for o in venue.active_stops())
    pending_intent = 0.0
    if strat._pending_intrabar_protection is not None:
        pending_intent = float(strat._pending_intrabar_protection.get("intended_qty") or 0.0)
    pending_totals = getattr(strat, "_limit_pending_bracket_totals", {}) or {}
    pending_total = max([float(v) for v in pending_totals.values()] or [0.0])
    return max(accepted_qty, pending_intent, pending_total)


def test_seeded_randomized_slice_sequences_and_acceptance_delays(tmp_path):
    for seed in range(16):
        rng = random.Random(9100 + seed)
        direction = rng.choice(["LONG", "SHORT"])
        entry_order = rng.choice(["market", "limit_ioc", "limit_fok"])
        live = bool(seed % 2)
        file_name = f"rand_slices_{seed}"
        name = file_name
        strat, venue, instrument = _build(
            tmp_path, file_name, entry_order=entry_order,
            direction=direction, live=live, tp1_close_pct=50.0,
        )
        entry = _place_entry(strat, venue, entry_order=entry_order)
        total = float(entry.quantity)
        n_slices = rng.choice([2, 3, 5])
        # Random partition of the intended quantity in 0.001 increments.
        steps = int(round(total * 1000))
        cuts = sorted(rng.sample(range(1, steps), n_slices - 1))
        bounds = [0, *cuts, steps]
        quantities = [(bounds[i + 1] - bounds[i]) / 1000.0 for i in range(n_slices)]
        accept_after = rng.randrange(0, n_slices)
        base_price = 50_000.0
        sign = 1 if direction == "LONG" else -1
        fill_idx = 0
        stop_accepted = False
        for idx, qty in enumerate(quantities):
            price = base_price + sign * rng.choice([0.0, 0.5, 1.0, 2.0])
            same_ts = rng.random() < 0.35
            ts = 1500 if same_ts else 1500 + idx * rng.choice([5, 10, 20])
            venue.fill_order(entry, qty, price, ts)
            fill_idx += 1
            if (not stop_accepted) and idx >= accept_after:
                venue.accept_all(ts)
                stop_accepted = True
            elif stop_accepted:
                venue.accept_all(ts)
            # Invariant at every step: open exposure covered by stop/pending intent/exit.
            open_qty = abs(venue.net)
            exit_in_flight = bool(
                strat._pending_native_exit is not None
                or strat._pending_intrabar_stop_exit is not None
                or venue.close_orders
                and any(o.is_open for o in venue.close_orders)
            )
            if open_qty > 1e-9:
                assert open_qty <= _protection_quantity(strat, venue) + 1e-9 or exit_in_flight, (
                    seed, idx, open_qty, _protection_quantity(strat, venue)
                )
            if direction == "LONG":
                assert venue.net >= -1e-9, (seed, idx, venue.net_history)
            else:
                assert venue.net <= 1e-9, (seed, idx, venue.net_history)
        venue.accept_all(3000)
        if not stop_accepted:
            venue.accept_all(3000)
        stops = venue.active_stops()
        assert len(stops) == 1, (seed, [o for o in venue.tagged("RTB-LEG:stop_loss")])
        assert float(stops[0].quantity) == pytest.approx(total, abs=1e-9), seed
        stop_price = float(stops[0].trigger_price)
        venue.fill_order(stops[0], total, stop_price, 4000)
        for step in range(4):
            if venue.net == 0.0:
                break
            for close in list(venue.close_orders):
                if close.is_open and not close.is_closed:
                    venue.fill_order(close, min(float(close.quantity), abs(venue.net)),
                                     stop_price, 4100 + step * 10)
            if venue.net != 0.0:
                strat.on_trade_tick(_trade_tick(4200 + step * 20, stop_price))
                venue.accept_all(4200 + step * 20)
        assert venue.net == pytest.approx(0.0, abs=1e-9), (seed, venue.net_history)
        assert strat._current_position is None
        assert strat._native_open_trade is None
        entry_fills = [f for f in venue.fills if f["is_entry"]]
        assert sum(f["qty"] for f in entry_fills) == pytest.approx(total, abs=1e-9)
        closed = [t for t in strat.native_trade_history if t.get("status") == "CLOSED"]
        assert sum(float(t["entry_quantity"]) for t in closed) == pytest.approx(total, abs=1e-9)
        assert sum(float(t["entry_fee"]) for t in closed) == pytest.approx(
            sum(f["commission"] for f in entry_fills), abs=1e-8
        )
        assert len(strat.signals) == 1
        assert strat._daily_count.get(name, 0) == 1


def _accepted_stop_quantity(venue):
    """Working stop leaves whose submission the venue has ACCEPTED."""
    total = 0.0
    for order in venue.tagged("RTB-LEG:stop_loss"):
        if order._accepted and not order.is_closed:
            total += float(order.leaves_qty)
    return total


def test_seeded_randomized_stop_replacement_delays_and_rejections(tmp_path):
    """Seeded live resize sweep: replacements delayed/rejected, no coverage gap."""
    for seed in range(8):
        rng = random.Random(12_100 + seed)
        direction = rng.choice(["LONG", "SHORT"])
        entry_order = rng.choice(["market", "limit_ioc", "limit_fok"])
        name = f"rand_resize_{seed}"
        strat, venue, instrument = _build(
            tmp_path, name, entry_order=entry_order, direction=direction,
            live=True, tp1_close_pct=50.0,
        )
        venue.enforce_reduce_only = True
        first_stop_accepted = [False]
        violations = []

        def check_invariant():
            open_qty = abs(venue.net)
            if open_qty <= 1e-9:
                return
            accepted = _accepted_stop_quantity(venue)
            exit_in_flight = bool(
                strat._pending_native_exit is not None
                or strat._pending_intrabar_stop_exit is not None
                or any(o.is_open and not o.is_closed for o in venue.close_orders)
            )
            if first_stop_accepted[0] and open_qty > accepted + 1e-9 and not exit_in_flight:
                violations.append((
                    seed, open_qty, accepted,
                    [(o.client_order_id, o.status.name, float(o.quantity),
                      float(o.leaves_qty), o._accepted, o.is_closed)
                     for o in venue.tagged("RTB-LEG:stop_loss")],
                ))

        venue.event_check = check_invariant
        entry = _place_entry(strat, venue, entry_order=entry_order)
        total = float(entry.quantity)
        # Fill every entry slice before the first stop acceptance, so the
        # accepted stop is sized to the full filled quantity. Limit entries
        # fill in one slice here (the mid-slice growth path is covered by the
        # existing seeded sweep above).
        n_entry_slices = rng.choice([1, 2, 4]) if entry_order == "market" else 1
        steps = int(round(total * 1000))
        cuts = sorted(rng.sample(range(1, steps), n_entry_slices - 1)) if n_entry_slices > 1 else []
        bounds = [0, *cuts, steps]
        sign = 1 if direction == "LONG" else -1
        for idx in range(len(bounds) - 1):
            qty = (bounds[idx + 1] - bounds[idx]) / 1000.0
            venue.fill_order(entry, qty, 50_000.0 + sign * rng.choice([0.0, 0.5, 1.0]), 1500 + idx * 10)
        stops = venue.tagged("RTB-LEG:stop_loss")
        assert stops, seed
        venue.accept(stops[0], 1700)
        first_stop_accepted[0] = True
        assert float(stops[0].quantity) == pytest.approx(total, abs=1e-9)

        tp1 = [o for o in venue.active_tps() if o.tags[0] == "RTB-LEG:take_profit_1"][0]
        tp1_px = float(tp1.price)
        tp1_total = float(tp1.quantity)
        n_tp_slices = rng.choice([1, 2])
        tp_qtys = ([tp1_total] if n_tp_slices == 1
                   else [round(tp1_total / 2, 3), round(tp1_total - round(tp1_total / 2, 3), 3)])
        ts = 3000
        for idx, qty in enumerate(tp_qtys):
            venue.fill_order(tp1, qty, tp1_px, ts)
            ts += 50
            pending_new = [
                o for o in venue.tagged("RTB-LEG:stop_loss")
                if not o.is_closed and not o._accepted
            ]
            # Optionally reject the replacement: the old accepted stop stays.
            if pending_new and rng.random() < 0.35:
                venue.reject_order(pending_new[-1], ts, "rejected replacement")
                ts += 20
                assert any(o._accepted and not o.is_closed for o in venue.tagged("RTB-LEG:stop_loss"))
            if idx < len(tp_qtys) - 1 and rng.random() < 0.6:
                # Keep the replacement pending across the second resize.
                continue
            for _ in range(6):
                pending_new = [
                    o for o in venue.tagged("RTB-LEG:stop_loss")
                    if not o.is_closed and not o._accepted
                ]
                if not pending_new:
                    break
                policy = rng.random()
                if policy < 0.30:
                    venue.reject_order(pending_new[-1], ts, "rejected replacement")
                else:
                    venue.accept(pending_new[-1], ts)
                ts += 20
        # Drain any remaining pending replacement (accept or reject it).
        for _ in range(8):
            pending_new = [
                o for o in venue.tagged("RTB-LEG:stop_loss")
                if not o.is_closed and not o._accepted
            ]
            if not pending_new:
                break
            if rng.random() < 0.25:
                venue.reject_order(pending_new[-1], ts, "rejected replacement")
            else:
                venue.accept(pending_new[-1], ts)
            ts += 20
        assert violations == [], violations
        active = venue.active_stops()
        assert active, (seed, [(o.status.name, float(o.quantity)) for o in venue.tagged("RTB-LEG:stop_loss")])
        # Fill one accepted stop; enforce_reduce_only caps it to open exposure.
        stop = active[-1]
        venue.fill_order(stop, float(stop.leaves_qty), float(stop.trigger_price), 5000)
        for step in range(4):
            if venue.net == 0.0:
                break
            for close in list(venue.close_orders):
                if close.is_open and not close.is_closed:
                    venue.fill_order(close, float(close.leaves_qty),
                                     float(stop.trigger_price), 5100 + step * 10)
            if venue.net != 0.0:
                strat.on_trade_tick(_trade_tick(5200 + step * 20, float(stop.trigger_price)))
                venue.accept_all(5200 + step * 20)
        assert venue.net == pytest.approx(0.0, abs=1e-9), (seed, venue.net_history)
        assert all(n >= -1e-9 for n in venue.net_history) if direction == "LONG" else all(
            n <= 1e-9 for n in venue.net_history
        )
        assert len(strat.signals) == 1
        assert strat._daily_count.get(name, 0) == 1
        closed = [t for t in strat.native_trade_history if t.get("status") == "CLOSED"]
        assert closed and sum(float(t["entry_quantity"]) for t in closed) == pytest.approx(total, abs=1e-9)
        assert sum(float(t.get("exit_fill_quantity") or 0.0) for t in closed) == pytest.approx(
            total, abs=1e-9
        )


def test_late_trade_older_than_entry_fill_does_not_trigger_stop(tmp_path):
    """A3-007: a trade delivered late from before the entry fill is ignored."""
    strat, venue, instrument = _build(
        tmp_path, "late_prefill_trade", entry_order="market",
        direction="LONG", live=True,
    )
    entry = _place_entry(strat, venue, entry_order="market")
    total = float(entry.quantity)
    venue.fill_order(entry, total, 50_000.0, 1500)
    sl = strat._current_position.current_sl
    assert sl is not None
    strat.on_trade_tick(_trade_tick(1400, sl - 10.0))
    assert venue.close_orders == []
    assert strat._pending_native_exit is None
    assert strat._pending_intrabar_stop_exit is None


def test_live_scheduled_stop_close_dispatch_exception_retried_next_trade(tmp_path):
    """A3-008/S36: a failed scheduled stop close is retried on the next trade."""
    strat, venue, instrument = _build(
        tmp_path, "live_sched_stop_retry", entry_order="market",
        direction="LONG", live=True,
    )
    entry = _place_entry(strat, venue, entry_order="market")
    total = float(entry.quantity)
    venue.fill_order(entry, total, 50_000.0, 1500)
    stop = venue.tagged("RTB-LEG:stop_loss")[0]
    trigger = float(stop.trigger_price)
    original_close = venue.close_all_positions
    attempts = []

    def flaky_close(instrument_id=None):
        attempts.append((instrument_id, strat._pending_intrabar_stop_exit is not None))
        if len(attempts) == 1:
            raise RuntimeError("transient close dispatch failure")
        return original_close(instrument_id)

    strat.close_all_positions = flaky_close
    for i in range(8):
        ts = 1600 + i * 100
        strat.on_trade_tick(_trade_tick(ts, trigger - 10.0))
        strat.on_quote_tick(_quote(ts + 50, trigger - 10.0))
    assert len(attempts) >= 2, attempts
    assert len(venue.close_orders) == 1
    assert venue.close_orders[0].tags[0] == "RTB-LEG:exit:close_all"
    assert strat._pending_intrabar_stop_exit is None


def test_live_full_exit_dispatch_exception_retried_next_event(tmp_path):
    """A3-008/S36: a full close whose dispatch raises is retried in live."""
    from backend_nautilus.signals.exit_manager import ExitSignal

    strat, venue, instrument = _build(
        tmp_path, "live_full_exit_retry", entry_order="market",
        direction="LONG", live=True,
    )
    entry = _place_entry(strat, venue, entry_order="market")
    total = float(entry.quantity)
    venue.fill_order(entry, total, 50_000.0, 1500)
    venue.accept_all(1500)
    original_close = venue.close_all_positions
    calls = []

    def flaky_close(instrument_id=None):
        calls.append(instrument_id)
        if len(calls) == 1:
            raise RuntimeError("dispatch failed")
        return original_close(instrument_id)

    strat.close_all_positions = flaky_close
    submitted = strat._submit_native_exit(
        ExitSignal("max_hold_time", 50_000.0), 50_000.0, _BASE_MS + 2_000,
    )
    assert submitted is False
    for k in range(4):
        ts = 3000 + k * 100
        strat.on_trade_tick(_trade_tick(ts, 49_000.0))
        strat.on_quote_tick(_quote(ts + 50, 49_000.0))
    assert len(calls) == 2, calls
    assert len(venue.close_orders) == 1
    assert venue.close_orders[0].tags[0] == "RTB-LEG:exit:close_all"


def test_entry_slice_after_earlier_exit_slice_is_not_booked_as_exit(tmp_path):
    """B3-009: a late entry slice after an exit slice stays an entry slice."""
    strat, venue, instrument = _build(
        tmp_path, "entry_after_exit_slice", entry_order="limit_fok",
        direction="LONG", live=True, tp1_close_pct=50.0,
    )
    entry = _place_entry(strat, venue, entry_order="limit_fok")
    total = float(entry.quantity)
    venue.fill_order(entry, 0.04, 50_000.0, 1500)
    venue.accept_all(1500)
    tp1 = [
        o for o in venue.active_tps() if o.tags[0] == "RTB-LEG:take_profit_1"
    ][0]
    # A partial exit SLICE leaves the TP1 order open and the row carrying the
    # exit identity before the later entry slice arrives.
    venue.fill_order(tp1, 0.01, float(tp1.price), 1600)
    trade = strat._native_open_trade
    assert trade is not None
    assert float(trade["exit_fill_quantity"]) == pytest.approx(0.01, abs=1e-9)
    assert trade.get("exit_order_id") is not None
    # Later slice of the SAME entry order arrives after the exit slice.
    venue.fill_order(entry, round(total - 0.04, 3), 50_000.0, 1700)
    venue.accept_all(1700)
    assert trade is strat._native_open_trade
    assert float(trade["entry_quantity"]) == pytest.approx(total, abs=1e-9)
    assert float(trade.get("exit_fill_quantity") or 0.0) == pytest.approx(0.01, abs=1e-9)
    assert str(trade.get("exit_client_order_id")) == str(tp1.client_order_id)
    assert venue.net == pytest.approx(total - 0.01, abs=1e-9)


def test_seeded_randomized_partial_target_fills_with_stop_growth_and_rejections(tmp_path):
    """Partial target fills mixed with stop growth, delayed accepts/rejections."""
    for seed in range(12):
        rng = random.Random(20_000 + seed)
        direction = rng.choice(["LONG", "SHORT"])
        entry_order = rng.choice(["market", "limit_ioc", "limit_fok"])
        tp1_close_pct = rng.choice([50.0, 100.0])
        target_tags = (
            ["RTB-LEG:take_profit_1"]
            if tp1_close_pct == 100.0
            else ["RTB-LEG:take_profit_1", "RTB-LEG:take_profit_2"]
        )
        target_tag = rng.choice(target_tags)
        name = f"rand_partial_target_{seed}"
        strat, venue, instrument = _build(
            tmp_path, name, entry_order=entry_order, direction=direction,
            live=True, tp1_close_pct=tp1_close_pct,
        )
        venue.enforce_reduce_only = True
        entry = _place_entry(strat, venue, entry_order=entry_order)
        total = float(entry.quantity)
        sign = 1.0 if direction == "LONG" else -1.0
        first_qty = rng.choice([0.03, 0.04, 0.05])
        venue.fill_order(entry, first_qty, 50_000.0 + sign * rng.choice([0.0, 0.5]), 1500)
        venue.accept_all(1500)
        # Every live entry sizes its first stop to the full intended quantity.
        assert _accepted_stop_quantity(venue) == pytest.approx(total, abs=1e-9)
        venue.fill_order(entry, round(total - first_qty, 3), 50_000.0, 1510)
        pending = [
            o for o in venue.tagged("RTB-LEG:stop_loss")
            if not o.is_closed and not o._accepted
        ]
        assert pending == []
        _settle_deferred_targets(venue, strat, 2100)
        target = [
            o for o in venue.active_tps() if o.tags[0] == target_tag
        ][0]
        ts = 2200
        if pending and rng.random() < 0.5:
            venue.reject_order(pending[0], ts, "growth rejected")
            ts += 50
        # Partial target fill (0.01) while a growth replacement may be pending.
        venue.fill_order(target, 0.01, float(target.price), ts)
        ts += 50
        rejects_in_row = 0
        for stage in range(4):
            pending = [
                o for o in venue.tagged("RTB-LEG:stop_loss")
                if not o.is_closed and not o._accepted
            ]
            if pending:
                for _ in range(rng.choice([0, 1, 2])):
                    ts += 10
                    strat.on_trade_tick(_trade_tick(ts, 50_000.0))
                if rng.random() < 0.35 and rejects_in_row < 2:
                    venue.reject_order(pending[-1], ts, "rejected replacement")
                    rejects_in_row += 1
                else:
                    venue.accept(pending[-1], ts)
                    rejects_in_row = 0
                ts += 20
            if (
                stage < 2
                and abs(venue.net) > 0.03
                and target.is_open and not target.is_closed
                and float(target.quantity) - float(target.filled_qty) >= 0.01 - 1e-9
                and rng.random() < 0.6
            ):
                venue.fill_order(target, 0.01, float(target.price), ts)
                ts += 30
        # Exchange-time advance: retries and delayed decisions must cover again.
        for _ in range(40):
            ts += 100
            strat.on_trade_tick(_trade_tick(ts, 50_000.0))
            strat.on_quote_tick(_quote(ts + 5, 50_000.0))
            pending = [
                o for o in venue.tagged("RTB-LEG:stop_loss")
                if not o.is_closed and not o._accepted
            ]
            if pending and rng.random() < 0.5:
                if rng.random() < 0.35 and rejects_in_row < 2:
                    venue.reject_order(pending[-1], ts, "rejected replacement")
                    rejects_in_row += 1
                else:
                    venue.accept(pending[-1], ts)
                    rejects_in_row = 0
        for _ in range(8):
            pending = [
                o for o in venue.tagged("RTB-LEG:stop_loss")
                if not o.is_closed and not o._accepted
            ]
            if not pending:
                break
            venue.accept(pending[-1], ts + 20)
            ts += 20
        open_qty = abs(venue.net)
        assert open_qty > 1e-9, (seed, venue.net_history)
        accepted = _accepted_stop_quantity(venue)
        assert accepted + 1e-9 >= open_qty, (
            seed, direction, entry_order, tp1_close_pct, target_tag,
            open_qty, accepted,
            [(o.status.name, float(o.quantity), float(o.leaves_qty), o._accepted)
             for o in venue.tagged("RTB-LEG:stop_loss")],
        )
        if direction == "LONG":
            assert all(n >= -1e-9 for n in venue.net_history), seed
        else:
            assert all(n <= 1e-9 for n in venue.net_history), seed
        active = [o for o in venue.active_stops() if o._accepted]
        assert active, (seed, venue.lifecycle)
        stop = active[-1]
        venue.fill_order(stop, min(open_qty, float(stop.leaves_qty)),
                         float(stop.trigger_price), ts + 100)
        assert venue.net == pytest.approx(0.0, abs=1e-9), (seed, venue.net_history)
        if direction == "LONG":
            assert all(n >= -1e-9 for n in venue.net_history), seed
        else:
            assert all(n <= 1e-9 for n in venue.net_history), seed
        closed = [t for t in strat.native_trade_history if t.get("status") == "CLOSED"]
        assert closed, seed
        assert sum(float(t["entry_quantity"]) for t in closed) == pytest.approx(
            total, abs=1e-9
        )
        assert sum(float(t.get("exit_fill_quantity") or 0.0) for t in closed) == pytest.approx(
            total, abs=1e-9
        )
        assert len(strat.signals) == 1
        assert strat._daily_count.get(name, 0) == 1
