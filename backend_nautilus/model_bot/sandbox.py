"""Paper-only Nautilus sandbox client for the model paper bot.

Why this small local client exists
----------------------------------
The shared ``SandboxExecutionClient`` in Nautilus matches a resting LIMIT
order on a trade tick as soon as the trade price *touches* the limit price
(the L1 book is set to the trade price). The maker study
(``scripts/research/btc_multi_signal/maker``) requires the trade to go
*through* the limit by at least 0.5 bps before a fill, and treats a touch as
no fill. The shared client also has no configuration knob for that rule, and
its exchange ``trade_execution`` flag is read-only after construction.

This subclass is still a real ``SandboxExecutionClient`` (sandbox account,
real maker/taker fee model, real SimulatedExchange accounting). It is built
with ``trade_execution=False`` so trade ticks update the L1 market state
without matching resting orders. Then:
  * a resting post-only LIMIT is accepted against a synthetic passive quote
    around its limit price;
  * on every real trade tick we check the 0.5 bps penetration rule ourselves;
  * when a trade goes through, we inject a synthetic QuoteTick at the order's
    limit price with the trade size, producing an honest maker fill at the
    limit price, capped by trade size (partial fills supported).
No other execution client class is importable from this package.
"""
from __future__ import annotations

from decimal import Decimal
import time
from typing import Any

from nautilus_trader.adapters.sandbox.config import SandboxExecutionClientConfig
from nautilus_trader.adapters.sandbox.execution import SandboxExecutionClient
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.live.config import LiveRiskEngineConfig, TradingNodeConfig
from nautilus_trader.live.factories import LiveExecClientFactory
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import QuoteTick, TradeTick
from nautilus_trader.model.enums import OrderSide, OrderType
from nautilus_trader.model.identifiers import TraderId
from nautilus_trader.model.objects import Money

from .config import AccountConfig, BotConfig, PENETRATION_BPS
from .freshness import MarketGate

_ACTIVE_CLIENT: "ModelPaperExecutionClient | None" = None


def set_active_client(client: "ModelPaperExecutionClient | None") -> None:
    global _ACTIVE_CLIENT
    _ACTIVE_CLIENT = client


def get_active_client() -> "ModelPaperExecutionClient | None":
    return _ACTIVE_CLIENT


def build_sandbox_client_config(
    account: AccountConfig,
    *,
    starting_balance: float,
) -> SandboxExecutionClientConfig:
    """The only execution client configuration this program can build."""
    return SandboxExecutionClientConfig(
        venue="BINANCE",
        oms_type="NETTING",
        account_type="MARGIN",
        base_currency="USDT",
        starting_balances=[f"{float(starting_balance):.8f} USDT"],
        default_leverage=Decimal(str(int(account.leverage))),
        bar_execution=False,
        trade_execution=False,
    )


def build_node_config(trader_id: str, exec_config: SandboxExecutionClientConfig, *,
                      data_clients: dict, log_level: str) -> TradingNodeConfig:
    """Node around the sandbox account.

    The risk engine is bypassed: it would apply the instrument's 100 USDT minimum
    to every order, while the bot's own rule is 50 USDT on opens and increases only.
    """
    return TradingNodeConfig(
        trader_id=TraderId(trader_id),
        data_clients=data_clients,
        exec_clients={"BINANCE": exec_config},
        risk_engine=LiveRiskEngineConfig(bypass=True),
        logging=LoggingConfig(log_level=log_level),
        timeout_connection=30.0,
        timeout_disconnection=10.0,
        timeout_post_stop=0.5,
    )


class ModelPaperExecutionClient(SandboxExecutionClient):
    """Sandbox execution client with honest through-only limit matching."""

    def __init__(self, *args: Any, penetration_bps: float = PENETRATION_BPS, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._penetration_bps = float(penetration_bps)
        self._last_data_ts_ns = 1
        self._own_gate: tuple[int, float] | None = None  # (last trade ts, monotonic)
        self.gate = MarketGate(now_fn=self._standalone_now)  # replaced by the session's
        self._take_prices: dict[str, float] = {}

    def set_take_price(self, client_order_id: str, price: float) -> None:
        """The price the next market order with this id fills at, in full."""
        self._take_prices[str(client_order_id)] = float(price)

    def _instrument(self, instrument_id):
        # The cache holds the latest definition; the exchange dict keeps the first one.
        inst = self.exchange.cache.instrument(instrument_id)
        if inst is None:
            inst = self.exchange.instruments.get(instrument_id)
        return inst

    def _inject_quote(self, instrument_id, *, bid: float, ask: float,
                      bid_size: float, ask_size: float, ts_ns: int) -> None:
        inst = self._instrument(instrument_id)
        if inst is None:
            return
        quote = QuoteTick(
            instrument_id=instrument_id,
            bid_price=inst.make_price(float(bid)),
            ask_price=inst.make_price(float(ask)),
            bid_size=inst.make_qty(float(bid_size)),
            ask_size=inst.make_qty(float(ask_size)),
            ts_event=int(ts_ns),
            ts_init=int(ts_ns),
        )
        self.exchange.process_quote_tick(quote)
        self.exchange.process(int(ts_ns))

    def _prepare_passive_book(self, order, ts_ns: int) -> None:
        inst = self._instrument(order.instrument_id)
        if inst is None:
            return
        price = float(order.price)
        inc = float(inst.price_increment)
        self._inject_quote(
            order.instrument_id,
            bid=round(price - inc, 10),
            ask=round(price + inc, 10),
            bid_size=1.0,
            ask_size=1.0,
            ts_ns=ts_ns,
        )

    def prepare_restore_book(self, price: float, quantity: float, *, ts_ns: int | None = None) -> int:
        """Make the sandbox book bid=ask=price so a restore market order fills at price."""
        ts = int(ts_ns if ts_ns is not None else max(self._last_data_ts_ns, 1))
        self._last_data_ts_ns = max(self._last_data_ts_ns, ts)
        # Use the instrument from any open engine; caller guarantees one instrument.
        for iid in self.exchange.instruments:
            size = max(abs(float(quantity)), 1.0) * 10.0
            self._inject_quote(
                iid,
                bid=float(price),
                ask=float(price),
                bid_size=size,
                ask_size=size,
                ts_ns=ts,
            )
            break
        return ts

    def _standalone_now(self) -> int:
        """Without a session: exchange time of the last trade plus the time since."""
        if self._own_gate is None:
            return 0
        ts_ms, seen = self._own_gate
        return ts_ms + int((time.monotonic() - seen) * 1000)

    def _register(self, order) -> None:
        cid = str(order.client_order_id)
        if not self.gate.knows(cid):
            self.gate.register(cid, self.gate.now_fn())

    def submit_order(self, command) -> None:
        order = getattr(command, "order", None)
        if order is not None and order.order_type == OrderType.LIMIT:
            ts = max(self._last_data_ts_ns, 1)
            self._prepare_passive_book(order, ts)
            self._register(order)
        elif order is not None:
            price = self._take_prices.pop(str(order.client_order_id), None)
            if price is not None:
                size = float(order.quantity)
                self._inject_quote(order.instrument_id, bid=price, ask=price, bid_size=size,
                                   ask_size=size, ts_ns=max(self._last_data_ts_ns, 1))
        super().submit_order(command)

    def submit_order_list(self, command) -> None:
        for order in getattr(getattr(command, "order_list", None), "orders", ()):
            if order.order_type == OrderType.LIMIT:
                self._prepare_passive_book(order, max(self._last_data_ts_ns, 1))
                self._register(order)
        super().submit_order_list(command)

    def on_data(self, data) -> None:
        if isinstance(data, QuoteTick):
            # Real quotes are used only by the strategy for post-only crossing
            # checks; they must not trigger touch fills in the sandbox.
            return
        if isinstance(data, TradeTick):
            ts = int(data.ts_event)
            ts_ms = ts // 1_000_000
            standalone = self.gate.now_fn == self._standalone_now
            arrival = ts_ms if standalone else self.gate.now_fn()
            if not self.gate.observe_trade(
                    float(data.price), float(data.size), ts_ms, arrival,
                    trade_id=str(data.trade_id), side=str(data.aggressor_side),
                    consumer="venue").accepted:
                return  # an older or repeated trade can neither fill nor move the book
            self._own_gate = (ts_ms, time.monotonic())
            self._last_data_ts_ns = max(self._last_data_ts_ns, ts)
            # trade_execution=False updates L1 book/last without matching.
            self.exchange.process_trade_tick(data)
            self.exchange.process(data.ts_init)
            self._maybe_fill_resting_limits(data)
            return
        super().on_data(data)

    def _maybe_fill_resting_limits(self, tick: TradeTick) -> None:
        orders = list(self.exchange.get_open_orders(tick.instrument_id))
        for order in orders:
            if getattr(order, "order_type", None) != OrderType.LIMIT:
                continue
            side = "BUY" if order.side == OrderSide.BUY else "SELL"
            limit = float(order.price)
            if not self.gate.may_fill(
                    str(order.client_order_id), side, limit, float(tick.price),
                    int(tick.ts_event) // 1_000_000, self.gate.now_fn(), self._penetration_bps):
                continue
            inst = self._instrument(order.instrument_id)
            if inst is None:
                continue
            inc = float(inst.price_increment)
            ts = max(int(tick.ts_event), self._last_data_ts_ns, 1)
            self._last_data_ts_ns = max(self._last_data_ts_ns, ts)
            size = float(tick.size)
            if side == "BUY":
                self._inject_quote(
                    order.instrument_id,
                    bid=round(limit - inc, 10),
                    ask=limit,
                    bid_size=1.0,
                    ask_size=size,
                    ts_ns=ts,
                )
            else:
                self._inject_quote(
                    order.instrument_id,
                    bid=limit,
                    ask=round(limit + inc, 10),
                    bid_size=size,
                    ask_size=1.0,
                    ts_ns=ts,
                )

    def adjust_cash(self, adjustment_usdt: float) -> None:
        """Adjust the sandbox cash balance (funding settlement)."""
        self.exchange.adjust_account(Money(float(adjustment_usdt), USDT))


class SandboxLiveExecClientFactory(LiveExecClientFactory):
    """Exact class name required for TradingNodeBuilder portfolio injection."""

    @staticmethod
    def create(loop, name, config, msgbus, cache, clock, portfolio=None):
        client = ModelPaperExecutionClient(
            loop=loop,
            portfolio=portfolio,
            msgbus=msgbus,
            cache=cache,
            clock=clock,
            config=config,
        )
        set_active_client(client)
        return client
