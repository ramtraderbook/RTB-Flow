"""SandboxLiveExecClientFactory — TradingNode factory for SandboxExecutionClient.

WHY THE EXACT NAME MATTERS
---------------------------
TradingNodeBuilder.build_exec_clients() has a hardcoded portfolio injection hook:

    if factory.__name__ == 'SandboxLiveExecClientFactory':
        factory_kws['portfolio'] = self._portfolio

Without the exact class name 'SandboxLiveExecClientFactory', the portfolio argument
is not forwarded to the factory.create() call, and SandboxExecutionClient cannot
initialise its inner SimulatedExchange or emit account-state events correctly.

The library (nautilus_trader 1.227) does NOT ship SandboxLiveExecClientFactory, so
we create our own with the required name here.

Spike-validated: backend_nautilus/tests/spike_sandbox_exec.py — Phase 0 GO
Design reference: sdd/nautilus-paper-live-same-path/design — ADR-001, G1/G2
"""
from __future__ import annotations

from nautilus_trader.adapters.sandbox.execution import SandboxExecutionClient
from nautilus_trader.core.uuid import UUID4
from nautilus_trader.live.factories import LiveExecClientFactory
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import OrderStatus, OrderType, TimeInForce
from nautilus_trader.model.events import OrderAccepted, OrderFilled


class SandboxLiveExecutionClient(SandboxExecutionClient):
    """Sandbox client whose L1 book can be fed by the real quote stream only.

    Nautilus 1.231's ``SimulatedExchange.process_trade_tick`` updates the L1
    book and its stale-guard clock even when ``trade_execution=False``. In
    live paper the quote and trade streams carry independent exchange
    timestamps; a trade that is a few milliseconds newer therefore makes the
    venue drop subsequent real quotes as stale, leaving paper fills on an old
    book. With ``trade_execution=False`` (intrabar paper: real quote book,
    trades still drive the strategy) this client does not forward TradeTicks to
    the simulated venue at all; QuoteTicks keep feeding the book and matching.
    Bar-close paper keeps ``trade_execution=True`` and forwards both streams as
    before.
    """

    def connect(self):
        super().connect()
        self._msgbus.subscribe("events.order.*", handler=self._end_market_remainder)

    def _end_market_remainder(self, event) -> None:
        """End what a MARKET order could not fill, as the venue does.

        With fill events still queued, the matching engine sees the order as not
        open, skips its next-level fill and never touches it again: it would stay
        PARTIALLY_FILLED in the cache for ever.
        """
        if not isinstance(event, OrderFilled):
            return
        order = self._cache.order(event.client_order_id)
        if (
            order is None or order.instrument_id.venue != self.venue
            or order.order_type != OrderType.MARKET or order.is_closed
        ):
            return
        self.generate_order_canceled(
            order.strategy_id, order.instrument_id, order.client_order_id,
            order.venue_order_id, event.ts_event,
        )

    def on_data(self, data):
        if isinstance(data, TradeTick) and not self.exchange.trade_execution:
            return
        super().on_data(data)

    def submit_order(self, command):
        super().submit_order(command)
        self._settle_taker_tif_order(getattr(command, "order", None))

    def submit_order_list(self, command):
        super().submit_order_list(command)
        for order in getattr(getattr(command, "order_list", None), "orders", ()):
            self._settle_taker_tif_order(order)

    def _settle_taker_tif_order(self, order) -> None:
        """Never leave an unfilled FOK/IOC order resting in the sandbox book.

        Nautilus' LiveExecutionEngine applies OrderAccepted asynchronously on
        its event queue.  The matching engine matches/cancels a taker LIMIT
        synchronously right after emitting OrderAccepted, so its internal
        cancel sees the order still INITIALIZED, refuses it and leaves the
        order in the core book to fill on a later quote (S15).  After the
        synchronous submission pass, cancel any such remaining FOK/IOC order:
        apply the already-emitted acceptance to the local order object first
        only so the matching engine's cancel precondition is met.  The queued
        OrderAccepted then OrderCanceled events still reach the strategy in
        order (the duplicate local transition is ignored as a debug no-op).
        """
        if order is None or getattr(order, "time_in_force", None) not in (
            TimeInForce.FOK, TimeInForce.IOC,
        ):
            return
        instrument_id = getattr(order, "instrument_id", None)
        if instrument_id is None:
            return
        matching_engine = self.exchange.get_matching_engine(instrument_id)
        if matching_engine is None:
            return
        cid = order.client_order_id
        try:
            if not matching_engine.order_exists(cid):
                return
        except Exception:
            return
        if getattr(order, "status", None) in (
            OrderStatus.INITIALIZED, OrderStatus.SUBMITTED,
        ):
            venue_order_id = None
            try:
                venue_order_id = self.exchange.cache.venue_order_id(cid)
            except Exception:
                venue_order_id = None
            if venue_order_id is None:
                venue_order_id = getattr(order, "venue_order_id", None)
            account_id = getattr(order, "account_id", None)
            if account_id is None:
                account_id = getattr(self._client, "account_id", None)
            if venue_order_id is not None and account_id is not None:
                try:
                    ts_now = int(self._clock.timestamp_ns())
                except Exception:
                    ts_now = int(getattr(order, "ts_init", 0) or 0)
                event = OrderAccepted(
                    trader_id=order.trader_id,
                    strategy_id=order.strategy_id,
                    instrument_id=instrument_id,
                    client_order_id=cid,
                    venue_order_id=venue_order_id,
                    account_id=account_id,
                    event_id=UUID4(),
                    ts_event=ts_now,
                    ts_init=ts_now,
                )
                try:
                    order.apply(event)
                except Exception:
                    pass
        try:
            matching_engine.cancel_order(order)
        except Exception:
            pass


class SandboxLiveExecClientFactory(LiveExecClientFactory):
    """Factory that wires SandboxExecutionClient into a live TradingNode.

    The class __name__ == 'SandboxLiveExecClientFactory' is required by
    TradingNodeBuilder to inject the portfolio. Do NOT rename this class
    without also patching TradingNodeBuilder upstream.

    Invariant (ADR-005): _disconnect() on SandboxExecutionClient MUST NOT
    close open positions. This factory does not add any disconnect logic;
    position lifecycle is governed solely by strategy-level exit conditions.
    """

    @staticmethod
    def create(
        loop,
        name: str,
        config,
        msgbus,
        cache,
        clock,
        portfolio=None,
    ) -> SandboxExecutionClient:
        """Create a SandboxExecutionClient for paper trading via the Sandbox exchange.

        The portfolio kwarg is injected by TradingNodeBuilder only because this
        factory's __name__ matches the hardcoded string check. Without portfolio,
        SandboxExecutionClient cannot register account state or route fills.
        """
        return SandboxLiveExecutionClient(
            loop=loop,
            portfolio=portfolio,
            msgbus=msgbus,
            cache=cache,
            clock=clock,
            config=config,
        )
