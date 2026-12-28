"""S30: one `closePosition` STOP_MARKET per episode, outside Nautilus orders.

Binance sizes it when it fires and allows one per direction (-4130).  It is sent
through the HTTP account of the execution client, as a task nothing waits for:
it never affects the working stop, the entries or the closes.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Iterable

logger = logging.getLogger(__name__)

NET_PREFIX = "RTBNET-"
# Beyond the initial stop so that the working stop fires first: about 190 USDT
# at 95,000, far more than the spread and a normal tick jump, and small against
# the initial stops in use.
NET_MARGIN_BPS = 20
NET_TAG = "RTB-LEG:exit:position_net"


def is_net_cid(value: Any) -> bool:
    return str(value or "").startswith(NET_PREFIX)


def _code(exc: BaseException) -> Any:
    message = getattr(exc, "message", None)
    return message.get("code") if isinstance(message, dict) else None


class PositionNet:
    def __init__(self, strategy: Any, client: Any, loop: Any) -> None:
        self.strategy = strategy
        self.client = client
        self.loop = loop
        self.state = "none"  # none | working | refused
        self.cid: str | None = None
        self.order_ids: set[str] = set()  # venue order ids of nets that fired
        self._entry: str | None = None
        self._retired: set[str] = set()  # old nets: never adopted, cancelled first
        self._tasks: set = set()
        self._lock: Any = None
        self.last_algo_update: tuple[str, str] | None = None

    @property
    def account(self) -> Any:
        return (getattr(self.client, "_futures_http_account", None)
                or getattr(self.client, "_http_account", None))

    @property
    def instrument_id(self) -> Any:
        return self.strategy._instrument_id  # set by the strategy's on_start

    def _write_allowed(self) -> bool:
        """Same dry-run / kill-switch gate as the strategy's protection writes."""
        gate = getattr(getattr(self.strategy, "_config", None), "execution_gate", None)
        if gate is None:
            return True
        if getattr(gate, "dry_run", True):
            return False
        return bool(getattr(gate, "enabled", False) or getattr(gate, "_tripped", False))

    def _spawn(self, coro: Any) -> None:
        try:
            task = self.loop.create_task(coro)
        except Exception as exc:
            coro.close()
            logger.warning("[live] position net task not started: %s", exc)
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def on_fill(self, client_order_id: Any) -> None:
        """A fill: the first one of an own entry places the net of its episode."""
        try:
            self._on_fill(str(client_order_id or ""))
        except Exception as exc:
            logger.warning("[live] position net not placed: %s: %s", type(exc).__name__, exc)

    def _on_fill(self, cid: str) -> None:
        strategy = self.strategy
        if not cid or cid == self._entry or not getattr(strategy, "_native_bracket_exits", False):
            return
        if not self._write_allowed():
            logger.warning(
                "[live] position net not placed: protection writes blocked by "
                "the execution gate (dry run or gate disabled)",
            )
            return
        from nautilus_trader.model.identifiers import ClientOrderId

        order = strategy.cache.order(ClientOrderId(cid))
        position = getattr(strategy, "_current_position", None)
        if (
            order is None or position is None or order.is_reduce_only
            or str(order.strategy_id) != str(strategy.id)
        ):
            return
        side = "SELL" if order.side.name == "BUY" else "BUY"
        margin = NET_MARGIN_BPS / 10_000.0
        trigger = float(position.initial_sl) * (1 - margin if side == "SELL" else 1 + margin)
        price = str(strategy.cache.instrument(self.instrument_id).make_price(trigger))
        self._entry = cid
        if self.cid:
            # The previous episode's net (its flat may have been missed): it is
            # retired, cancelled before the new one, never adopted.
            self._retired.add(self.cid)
        self.cid = NET_PREFIX + uuid.uuid4().hex[:24]
        self.state = "none"
        self._spawn(self._place(self.cid, side, price))

    def on_algo_update(self, order_data: Any, ts_event: int | None = None) -> bool:
        """Our closePosition net's ALGO_UPDATE: never goes to the base parser.

        The stock adapter parses it as an OrderStatusReport and fails on the
        zero quantity of a closePosition order.  Here it only feeds what the
        net has use for: a fired net's actual order id (for its episode trades)
        and the last status seen; other statuses are ignored.
        """
        caid = str(getattr(order_data, "caid", "") or "")
        if not is_net_cid(caid):
            return False
        status = getattr(order_data, "X", None)
        value = str(getattr(status, "value", status) or "")
        self.last_algo_update = (caid, value)
        actual = str(getattr(order_data, "ai", "") or "")
        if value == "FINISHED":
            if actual:
                self.order_ids.add(actual)
                self.strategy.__dict__["_episode_state_dirty"] = True
        if (value in ("CANCELED", "EXPIRED") or (value == "FINISHED" and not actual)) and self.cid == caid:
            req = getattr(self.client, "rtb_request_read", None)
            if callable(req):
                try: req()
                except Exception: pass
        return True

    async def _place(self, cid: str, side: str, price: str) -> None:
        from nautilus_trader.adapters.binance.common.enums import (
            BinanceOrderSide, BinanceOrderType,
        )
        if not self._write_allowed():
            logger.warning(
                "[live] position net %s not sent: protection writes blocked by "
                "the execution gate (dry run or gate disabled)", cid,
            )
            if self.cid == cid:
                self.cid = self._entry = None
                self.state = "none"
            return

        for old in list(self._retired):  # an old net is gone before the new POST
            if not self._write_allowed():
                return
            await self._cancel(old)
        error: BaseException | None = None
        retry = True
        wait_until = None
        while True:
            if self.cid != cid:
                return  # flat or a later episode before it was sent
            if not self._write_allowed():
                if self.cid == cid:
                    self.cid = self._entry = None
                    self.state = "none"
                return
            try:
                await self.account.new_algo_order(
                    symbol=self.instrument_id.symbol.value,
                    side=BinanceOrderSide(side),
                    order_type=BinanceOrderType.STOP_MARKET,
                    trigger_price=price,
                    working_type="CONTRACT_PRICE",  # LAST_PRICE, as the working stop
                    close_position="true",
                    client_algo_id=cid,
                )
            except Exception as exc:
                error = exc
                code = _code(exc)
                if code == -4509:  # flat: the position closed before it arrived
                    if self.cid == cid:
                        self.cid = self._entry = None
                        self.state = "none"
                    return
                if code == -4130:
                    # One exists: ours from an unknown answer, unless retired.
                    adopted, retiring = await self._resting(side)
                    if adopted is not None:
                        if self.cid == cid:
                            self.cid = cid = adopted
                    else:
                        now = asyncio.get_running_loop().time()
                        if wait_until is None:
                            wait_until = now + 2.0
                        if not retiring or now >= wait_until:
                            break  # nothing to adopt or only a retiring net rests
                        await asyncio.sleep(0.2)
                        continue
                elif retry:
                    retry = False
                    continue
                else:
                    break
            if self.cid != cid:
                await self._cancel(cid)  # flat while it was on its way
                return
            self.state = "working"
            logger.info("[live] position net %s %s closePosition at %s", cid, side, price)
            return
        if self.cid == cid:
            self.state = "refused"
            logger.warning(
                "[live] position net refused or unanswered (%s at %s): %s; the "
                "working stop is not affected", side, price, error,
            )

    async def _resting(self, side: str) -> tuple[str | None, bool]:
        """(a net to adopt, whether an old retiring net still rests)."""
        try:
            rows = await self.account.query_open_algo_orders(
                symbol=self.instrument_id.symbol.value,
            )
        except Exception:
            return None, False
        adopted, retiring = None, False
        listed: set[str] = set()
        for row in rows:
            cid = str(row.clientAlgoId or "")
            if not is_net_cid(cid):
                continue
            listed.add(cid)
            if str(getattr(row.side, "value", row.side)) != side:
                continue
            if cid in self._retired:
                retiring = True
            elif adopted is None:
                adopted = cid
        self._retired &= listed  # the venue said the rest are gone
        return adopted, retiring

    async def _cancel(self, cid: str) -> None:
        if not self._write_allowed():
            logger.warning(
                "[live] position net %s not cancelled: protection writes blocked "
                "by the execution gate (dry run or gate disabled)", cid,
            )
            return
        try:
            await self.account.cancel_algo_order(client_algo_id=cid)
        except Exception as exc:
            if _code(exc) not in (-2011, -2013):  # already gone
                logger.warning("[live] position net %s not cancelled: %s", cid, exc)
                return
        self._retired.discard(cid)  # the venue said it is gone


    def on_flat(self) -> None:
        """The position is flat: cancel the net and end the episode."""
        if self.cid and float(self.strategy.portfolio.net_position(self.instrument_id)):
            return  # a stale close: the position of this net is still open
        cid, self.cid, self._entry = self.cid, None, None
        self.state = "none"
        if cid:
            self._retired.add(cid)
            self._spawn(self._settle(cid))

    def on_stop(self) -> None:
        """Ordered end of the session: cancel once its close has left it flat."""
        if self.cid and self._write_allowed():
            self._spawn(self._cancel_when_flat())

    async def _cancel_when_flat(self) -> None:
        # Bounded by the node's own post-stop wait; a position left open keeps it.
        for _ in range(100):
            if self.cid is None:
                return
            if float(self.strategy.portfolio.net_position(self.instrument_id)) == 0.0:
                self.on_flat()
                return
            await asyncio.sleep(0.1)

    async def _learn(self, cid: str) -> Any:
        """The algo order; if it fired, book its trades (they carry the order id)."""
        try:
            row = await self.account.query_algo_order(client_algo_id=cid)
        except Exception:
            return None
        order_id = str(row.actualOrderId or "")
        if order_id:
            self.order_ids.add(order_id)
            self.strategy.__dict__["_episode_state_dirty"] = True
            for trade in getattr(self.strategy, "native_trade_history", None) or []:
                if str(trade.get("exit_order_id")) == order_id:
                    trade["exit_reason"] = "position_net"
        return row

    async def _settle(self, cid: str) -> None:
        await self._cancel(cid)  # first: it must not fire on a hand position
        await self._learn(cid)  # then book its fill if it had already fired

    async def _check(self, cid: str) -> None:
        """A read did not list it (it may predate it): ask, never cancel."""
        row = await self._learn(cid)
        status = str(getattr(getattr(row, "algoStatus", None), "value",
                             getattr(row, "algoStatus", "")))
        if row is not None and status != "NEW" and self.cid == cid and self.state == "working":
            self.state = "none"
            logger.warning("[live] position net %s is no longer at the venue (%s)", cid, status)

    def on_venue_read(self, open_algo: Iterable[Any], venue_flat: bool) -> None:
        """A read: a flat episode ends; a vanished net is not replaced."""
        ids = {str(getattr(row, "clientAlgoId", "") or "") for row in open_algo}
        strategy = self.strategy
        if (
            venue_flat
            and getattr(strategy, "_current_position", None) is None
            and getattr(strategy, "_pending_native_entry", None) is None
        ):
            for cid in ids:
                if is_net_cid(cid) and cid != self.cid:
                    self._retired.add(cid)
                    self._spawn(self._cancel(cid))
            self.on_flat()
        elif self.state == "working" and self.cid not in ids:
            self._spawn(self._check(self.cid))


def mark_net_trades(strategy: Any, trades: list[dict]) -> None:
    """A fill of the net is an own exit of the episode, never a hand order."""
    net = strategy.__dict__.get("_live_position_net")
    order_ids = set(net.order_ids) if net is not None else set()
    order_ids |= {str(t.get("order_id")) for t in trades if is_net_cid(t.get("cid"))}
    order_ids.discard("")
    for trade in trades:
        if is_net_cid(trade.get("cid")) or str(trade.get("order_id")) in order_ids:
            trade["own"] = True
            trade["tags"] = [NET_TAG]


def install_position_net(strategy: Any, client: Any, loop: Any) -> None:
    """Real-venue execution clients only: a Sandbox client has no HTTP account."""
    net = PositionNet(strategy, client, loop)
    if loop is not None and net.account is not None:
        strategy._live_position_net = net
        try:
            setattr(client, "rtb_position_net", net)
        except Exception:
            pass
