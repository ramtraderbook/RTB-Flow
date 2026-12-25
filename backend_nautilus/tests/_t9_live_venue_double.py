"""Compact live-venue double used by the T9 suite (real Binance adapter + live engines).

No network: HTTP methods and raw user-stream JSON are served by ``Venue``.
"""
from __future__ import annotations

import asyncio
import heapq
import itertools
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

from nautilus_trader.adapters.binance.common.enums import (
    BinanceAccountType,
    BinanceEnvironment,
    BinanceKeyType,
)
from nautilus_trader.adapters.binance.config import BinanceExecClientConfig
from backend_nautilus.live.binance_exec_client import (
    RTBBinanceFuturesExecutionClient as BinanceFuturesExecutionClient,
    patch_stock_binance_futures_client,
)

# Older external doubles bind the stock class directly; the repository double
# itself always uses the RTB subclass above. The compatibility patch lives here
# (with the double), never as an import-time side effect of a test module.
patch_stock_binance_futures_client()
from nautilus_trader.adapters.binance.http.error import BinanceClientError
from nautilus_trader.cache.cache import Cache
from nautilus_trader.common.component import MessageBus, TestClock
from nautilus_trader.common.providers import InstrumentProvider
from nautilus_trader.live.config import LiveRiskEngineConfig
from nautilus_trader.live.execution_engine import LiveExecutionEngine
from nautilus_trader.live.risk_engine import LiveRiskEngine
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.identifiers import TraderId
from nautilus_trader.model.objects import AccountBalance, MarginBalance, Money
from nautilus_trader.portfolio.portfolio import Portfolio

import msgspec

import nautilus_trader.adapters.binance.execution as _BX
from nautilus_trader.adapters.binance.common.schemas.account import (
    BinanceOrder,
    BinanceUserTrade,
)
from nautilus_trader.adapters.binance.futures.schemas.account import (
    BinanceFuturesAlgoOrder,
    BinanceFuturesPositionRisk,
)
from backend_nautilus.signals.exit_manager import ExitSignal
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
from backend_nautilus.tests import test_intrabar_partial_entries as H

_BX.BinanceUserDataWebSocketClient = MagicMock

B = H._BASE_MS
EXQ: list[str] = []


def err(code, msg="x"):
    return BinanceClientError(400, {"code": code, "msg": msg}, {})


class Venue:
    def __init__(self, **k):
        self.t = 0
        self.q = []
        self.n = itertools.count()
        self.pos = 0.0
        self.px = 50000.0
        self.o = {}
        self.oid = itertools.count(9000001)
        self.aid = itertools.count(5001)
        self.tid = itertools.count(1)
        self.log = []
        self.fail = {}
        self.lat = k.get("lat", 20)
        self.ack = k.get("ack", 20)
        self.trig_order = k.get("trig", "normal")
        self.entry_plan = k.get("entry", None)
        self.close_plan = k.get("close", None)
        self.stop_plan = k.get("stop", None)
        self.maxalgo = k.get("maxalgo", 200)
        self.dup = k.get("dup", False)
        self.req = Counter()
        self.reqt = []
        self.hist = []
        self.fill_log = []
        self.trades = []
        self.exc = []
        self.drop = None
        self.fees = 0.0

    def at(self, dt, f):
        heapq.heappush(self.q, (self.t + max(0, dt), next(self.n), f))

    def ws(self, m, dt=1):
        def go():
            if self.drop and self.drop(m):
                return
            self.client._handle_user_ws_message(json.dumps(m).encode())
            self.pump()
        self.at(dt, go)
        if self.dup:
            self.at(dt + 7, go)

    def pump(self):
        for _ in range(20):
            self.loop.run_until_complete(asyncio.sleep(0))

    def otu(self, o, x, X, l=0.0, L=0.0, t=0, dt=1):
        T = B + self.t + dt
        self.ws(dict(
            e="ORDER_TRADE_UPDATE", E=T, T=T,
            o=dict(
                s="BTCUSDT", c=o["c"], S=o["S"], o=o["k"], f=o.get("f", "GTC"),
                q="%.3f" % o["q"], p="%.1f" % (o.get("p") or 0),
                ap="%.1f" % L, sp="%.1f" % (o.get("sp") or 0), x=x, X=X,
                i=o["oid"], l="%.3f" % l, z="%.3f" % o["z"], L="%.1f" % L,
                N="USDT" if l else None,
                n="%.6f" % (l * L * .0005) if l else None,
                T=T, t=t, b="0", a="0", m=False, R=o["r"],
                wt="CONTRACT_PRICE", ot=o["k"], ps="BOTH", cp=False, pP=False,
                si=0, ss=0, rp="0", gtd=0,
            ),
        ), dt)

    def algo(self, o, X, dt=1):
        T = B + self.t + dt
        self.ws(dict(
            e="ALGO_UPDATE", E=T, T=T,
            o=dict(
                caid=o["c"], aid=o["aid"], at="CONDITIONAL", o="STOP_MARKET",
                s="BTCUSDT", S=o["S"], ps="BOTH", f="GTC", q="%.3f" % o["q0"],
                X=X, tp="%.1f" % o["sp"], p="0", wt="CONTRACT_PRICE", pm="NONE",
                cp=False, pP=False, R=True, tt=0, gtd=0,
                ai=str(o["oid"]) if o.get("oid") else "",
                ap="%.1f" % (o.get("avg") or 0), aq="%.3f" % o["z"], act="MARKET",
            ),
        ), dt)

    async def call(self, kind, c, f):
        self.req[kind] += 1
        self.reqt.append((self.t, kind, c))
        fut = self.loop.create_future()

        def go():
            e = self.fail.get(kind)
            e = e(c) if callable(e) else e
            if e is not None:
                fut.set_exception(e)
                self.pump()
                return
            try:
                res = f()
            except Exception as x:
                fut.set_exception(x)
                self.pump()
                return
            late = self.fail.get(kind + ":after")
            late = late(c) if callable(late) else late
            if late is not None:
                self.at(self.ack, lambda: (fut.set_exception(late), self.pump()))
                return
            self.at(self.ack, lambda: (fut.set_result(res), self.pump()))
        self.at(self.lat, go)
        return await fut

    async def new_order(self, **k):
        o = dict(
            c=k["new_client_order_id"], S=k["side"].value, k=k["order_type"].value,
            q=float(k["quantity"]), r=k.get("reduce_only") == "True",
            p=float(k["price"]) if k.get("price") else None,
            f=k["time_in_force"].value if k.get("time_in_force") else "GTC", z=0.0,
        )
        kind = "close" if o["k"] == "MARKET" and o["r"] else (
            "entry" if not o["r"] else "target")

        def f():
            avail = self.pos if o["S"] == "SELL" else -self.pos
            if o["r"] and avail <= 1e-9:
                raise err(-2022, "ReduceOnly Order is rejected.")
            if o["r"]:
                o["q"] = round(min(o["q"], avail), 3)
            o["oid"] = next(self.oid)
            self.o[o["c"]] = o
            o["live"] = True
            self.otu(o, "NEW", "NEW")
            if kind == "entry":
                self.fills(o, self.entry_plan or [(5, o["q"])], True)
            if kind == "close":
                self.fills(o, self.close_plan or [(3, o["q"])], True)
            return NS(orderId=o["oid"])
        return await self.call(kind, o["c"], f)

    def fills(self, o, plan, finish):
        for d, q in plan:
            self.at(d, lambda q=q: self.fill(o, q))
        if finish:
            self.at(plan[-1][0] + 1, lambda: self.end(o, "EXPIRED"))

    def end(self, o, X):
        if o.get("live"):
            o["live"] = False
            self.otu(o, X, X)

    def fill(self, o, q):
        if not o.get("live"):
            return
        q = min(q, o["q"] - o["z"])
        if o["r"]:
            avail = max(self.pos if o["S"] == "SELL" else -self.pos, 0)
            q = min(q, avail)
        q = round(q, 3)
        if q <= 0:
            return
        self.pos = round(self.pos + (q if o["S"] == "BUY" else -q), 3)
        o["z"] = round(o["z"] + q, 3)
        o["avg"] = self.px
        self.hist.append((self.t, o["k"], q, self.pos))
        self.fill_log.append({
            "qty": q, "is_entry": not o["r"], "price": self.px,
            "commission": q * self.px * .0005,
        })
        self.fees += q * self.px * .0005
        done = o["z"] >= o["q"] - 1e-9
        if done:
            o["live"] = False
        trade_id = next(self.tid)
        self.trades.append((trade_id, self.t, o, q, self.px))
        self.otu(o, "TRADE", "FILLED" if done else "PARTIALLY_FILLED", q, self.px, trade_id)

    def beyond(self, o):
        return self.px <= o["sp"] if o["S"] == "SELL" else self.px >= o["sp"]

    async def new_algo_order(self, **k):
        o = dict(
            c=k["client_algo_id"], S=k["side"].value, k="STOP_MARKET",
            q=float(k["quantity"]), q0=float(k["quantity"]), r=True,
            sp=float(k["trigger_price"]), z=0.0, algo=True,
        )

        def f():
            if self.beyond(o):
                raise err(-2021, "Order would immediately trigger.")
            if sum(1 for x in self.o.values() if x.get("algo") and x["live"] and not x.get("oid")) >= self.maxalgo:
                raise err(-4045, "Reach max stop order limit.")
            o["aid"] = next(self.aid)
            o["live"] = True
            self.o[o["c"]] = o
            self.algo(o, "NEW")
            return NS(algoId=o["aid"])
        return await self.call("stop", o["c"], f)

    async def cancel_algo_order(self, algo_id=None, client_algo_id=None, **k):
        def f():
            o = self.o.get(client_algo_id)
            if o is None or not o["live"] or o.get("oid"):
                raise err(-2011, "Unknown order sent.")
            o["live"] = False
            self.algo(o, "CANCELED")
            return NS(algoId=algo_id, code="200", msg="success")
        return await self.call("cancel_stop", client_algo_id, f)

    async def cancel_order(self, symbol=None, order_id=None, orig_client_order_id=None, **k):
        def f():
            o = self.o.get(orig_client_order_id)
            if o is None or not o["live"]:
                raise err(-2011, "Unknown order sent.")
            self.end(o, "CANCELED")
        return await self.call("cancel", orig_client_order_id, f)

    async def modify_order(self, symbol=None, order_id=None, side=None, quantity=None, price=None, **k):
        o = next((x for x in self.o.values() if x.get("oid") == order_id), None)

        def f():
            if o is None or not o["live"]:
                raise err(-2013, "Order does not exist.")
            o["q"] = float(quantity)
            self.otu(o, "AMENDMENT", "NEW")
        return await self.call("modify", o and o["c"], f)

    # -- REST queries used by the adapter's reconciliation --
    def _order_report(self, o):
        if o["live"]:
            status = "PARTIALLY_FILLED" if o["z"] else "NEW"
        else:
            status = "FILLED" if o["z"] >= o["q"] - 1e-9 else "CANCELED"
        return msgspec.convert(dict(
            symbol="BTCUSDT", orderId=o["oid"], clientOrderId=o["c"],
            price="%.1f" % (o.get("p") or 0), origQty="%.3f" % o["q"],
            executedQty="%.3f" % o["z"], status=status, timeInForce=o.get("f", "GTC"),
            type="MARKET" if o.get("algo") else o["k"], origType=o["k"], side=o["S"],
            stopPrice="0", time=B + 1000, updateTime=B + self.t,
            avgPrice="%.1f" % (o.get("avg") or 0), reduceOnly=o["r"],
            positionSide="BOTH", closePosition=False, workingType="CONTRACT_PRICE",
            priceProtect=False,
        ), BinanceOrder)

    def _algo_report(self, o):
        status = "NEW" if o["live"] else ("FINISHED" if o.get("oid") else "CANCELED")
        return msgspec.convert(dict(
            algoId=o["aid"], clientAlgoId=o["c"], algoType="CONDITIONAL",
            orderType="STOP_MARKET", symbol="BTCUSDT", side=o["S"],
            positionSide="BOTH", timeInForce="GTC", quantity="%.3f" % o["q0"],
            algoStatus=status, triggerPrice="%.1f" % o["sp"], price="0",
            workingType="CONTRACT_PRICE", reduceOnly=True, createTime=B + 1000,
            updateTime=B + self.t,
            actualOrderId=str(o["oid"]) if o.get("oid") else "",
        ), BinanceFuturesAlgoOrder)

    async def query_order(self, symbol=None, order_id=None, orig_client_order_id=None, **k):
        o = next((
            x for x in self.o.values()
            if x.get("oid") and (
                x["oid"] == order_id
                or (order_id is None and x["c"] == orig_client_order_id)
            )
        ), None)
        if o is None:
            raise err(-2013, "Order does not exist.")
        return self._order_report(o)

    async def query_algo_order(self, algo_id=None, client_algo_id=None, **k):
        o = next((
            x for x in self.o.values()
            if x.get("aid") and (
                x["aid"] == algo_id or x["c"] == client_algo_id
            )
        ), None)
        if o is None:
            raise err(-2013, "Order does not exist.")
        return self._algo_report(o)

    async def query_open_orders(self, symbol=None, **k):
        return [self._order_report(o) for o in self.o.values() if o.get("oid") and o["live"]]

    async def query_all_orders(self, symbol=None, **k):
        return [self._order_report(o) for o in self.o.values() if o.get("oid")]

    async def query_futures_position_risk(self, symbol=None, **k):
        return [msgspec.convert(dict(
            symbol="BTCUSDT", positionSide="BOTH", positionAmt="%.3f" % self.pos,
            entryPrice="50000", markPrice="50000", unRealizedProfit="0",
            liquidationPrice="0", isolatedMargin="0", updateTime=B + self.t,
        ), BinanceFuturesPositionRisk)]

    async def query_open_algo_orders(self, symbol=None, **k):
        return [
            self._algo_report(o) for o in self.o.values()
            if o.get("algo") and o["live"] and not o.get("oid")
        ]

    async def query_all_algo_orders(self, symbol=None, **k):
        return [self._algo_report(o) for o in self.o.values() if o.get("algo") and o.get("aid")]

    async def query_user_trades(self, symbol=None, **k):
        return [
            msgspec.convert(dict(
                symbol="BTCUSDT", id=tid, orderId=o["oid"],
                commission="%.6f" % (q * px * .0005), commissionAsset="USDT",
                price="%.1f" % px, qty="%.3f" % q, time=B + t,
                buyer=o["S"] == "BUY", maker=False, side=o["S"], positionSide="BOTH",
            ), BinanceUserTrade)
            for tid, t, o, q, px in self.trades
        ]

    def reconnect(self):
        """The adapter's own reconciliation after a user-stream resubscribe."""
        task = self.loop.create_task(self.client._reconcile_after_resubscribe())
        guard = 0
        while not task.done() and guard < 100_000:
            guard += 1
            self.pump()
            if task.done():
                break
            if self.q:
                # Slow-query doubles await futures scheduled on the simulation
                # queue; advance the queue instead of deadlocking the loop.
                self.run_to(max(self.t, self.q[0][0]))
            else:
                break
        self.loop.run_until_complete(task)
        for _ in range(5):
            self.pump()

    def price(self, p):
        self.px = p
        for o in list(self.o.values()):
            if not o.get("live"):
                continue
            if o.get("algo") and not o.get("oid") and self.beyond(o):
                self.trigger(o)
            elif o["k"] == "LIMIT" and o["r"] and (p >= o["p"] if o["S"] == "SELL" else p <= o["p"]):
                self.fill(o, o["q"] - o["z"])

    def trigger(self, o):
        avail = max(self.pos if o["S"] == "SELL" else -self.pos, 0)
        if avail <= 1e-9:
            o["live"] = False
            self.algo(o, "EXPIRED")
            return
        o["oid"] = next(self.oid)
        o["q"] = round(min(o["q"], avail), 3)
        plan = self.stop_plan(o["q"]) if self.stop_plan else [(4, o["q"])]
        end = plan[-1][0]

        def fin():
            o["live"] = False
            self.algo(o, "FINISHED")
        if self.trig_order == "normal":
            self.algo(o, "TRIGGERING", 1)
            self.algo(o, "TRIGGERED", 2)
            self.otu(o, "NEW", "NEW", dt=3)
            self.fills(o, plan, False)
            self.at(end + 3, fin)
        elif self.trig_order == "rejected":
            o["live"] = False
            o["oid"] = None
            self.algo(o, "REJECTED", 2)
        elif self.trig_order == "expired":
            o["live"] = False
            o["oid"] = None
            self.algo(o, "EXPIRED", 2)
        elif self.trig_order == "trades_first":
            self.otu(o, "NEW", "NEW", dt=1)
            self.fills(o, plan, False)
            self.at(end + 3, lambda: (
                self.algo(o, "TRIGGERING"), self.algo(o, "TRIGGERED", 2),
            ))
            self.at(end + 8, fin)
        elif self.trig_order == "finished_first":
            # FINISHED overtakes the real trades (they arrive 200 ms later).
            original_otu = self.otu
            self.otu = lambda *a, dt=1, **k: original_otu(*a, dt=dt + 200, **k)
            self.algo(o, "TRIGGERED", 2)
            self.fills(o, plan, False)
            self.at(end + 3, fin)
            self.at(end + 4, lambda: setattr(self, "otu", original_otu))
        else:
            self.otu(o, "NEW", "NEW", dt=1)
            self.fills(o, plan, False)
            self.at(end + 3, fin)

    def adv(self, t):
        for h in self.clock.advance_time(int((B + t) * 10**6), set_time=True):
            h.handle()

    def run_to(self, t):
        while self.q and self.q[0][0] <= t:
            self.t, _, f = heapq.heappop(self.q)
            self.adv(self.t)
            try:
                f()
            except Exception as x:
                self.exc.append(repr(x)[:200])
        self.t = t
        self.adv(t)

    def stops(self):
        return sum(o["q"] - o["z"] for o in self.o.values() if o.get("algo") and o["live"])

    def closes(self):
        return sum(o["q"] - o["z"] for o in self.o.values() if o["k"] == "MARKET" and o["r"] and o["live"])


def make(tmp, direction="LONG", eo="limit_ioc", tp=50.0, cool=3600, **k):
    tmp = Path(tmp)
    tmp.mkdir(parents=True, exist_ok=True)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    clock = TestClock()
    clock.set_time(B * 10**6)
    tid = TraderId("TESTNET-EXEC-001")
    bus = MessageBus(trader_id=tid, clock=clock)
    cache = Cache()
    pf = Portfolio(msgbus=bus, cache=cache, clock=clock)
    ee = LiveExecutionEngine(loop=loop, msgbus=bus, cache=cache, clock=clock)
    ee._handle_queue_exception = lambda e, q: EXQ.append(repr(e)[:200])
    re_ = LiveRiskEngine(
        loop=loop, portfolio=pf, msgbus=bus, cache=cache, clock=clock,
        config=LiveRiskEngineConfig(max_order_submit_rate="5/00:00:01"),
    )
    # The real kernel needs the unwrapped strategy class; restore the harness.
    harness, H._HarnessStrategy = H._HarnessStrategy, YAMLSignalStrategy
    try:
        s, _, inst = H._build(tmp, "bd", entry_order=eo, direction=direction, live=True, tp1_close_pct=tp)
    finally:
        H._HarnessStrategy = harness
    for a in ("submit_order", "modify_order", "cancel_order", "close_all_positions", "_venue"):
        s.__dict__.pop(a, None)
    cache.add_instrument(inst)
    v = Venue(**k)
    v.loop, v.clock = loop, clock
    for x in s._strategies.values():
        try:
            x.cooldown_seconds = cool
        except Exception:
            object.__setattr__(x, "cooldown_seconds", cool)
    ip = InstrumentProvider()
    ip.add(inst)
    cl = BinanceFuturesExecutionClient(
        loop=loop, client=MagicMock(), msgbus=bus, cache=cache, clock=clock,
        instrument_provider=ip, base_url_ws="ws://x",
        config=BinanceExecClientConfig(
            account_type=BinanceAccountType.USDT_FUTURES,
            key_type=BinanceKeyType.ED25519,
        ),
        account_type=BinanceAccountType.USDT_FUTURES,
        environment=BinanceEnvironment.TESTNET,
        api_key="x", api_secret="x",
    )
    cl._http_account = v
    cl._futures_http_account = v
    cl._is_dual_side_position = False
    v.client = cl
    ee.register_client(cl)
    cl.generate_account_state(
        balances=[AccountBalance(Money(100000, USDT), Money(0, USDT), Money(100000, USDT))],
        margins=[], reported=True, ts_event=B * 10**6,
    )
    s.on_start = lambda: None
    s.register(trader_id=tid, portfolio=pf, msgbus=bus, cache=cache, clock=clock)
    ee.register_oms_type(s)
    ee.start()
    re_.start()
    s.start()
    s._ee = ee
    v.s, v.cache, v.pf, v.inst, v.ee = s, cache, pf, inst, ee
    # T10 (S6/S12): mirror main()'s wiring for intrabar sessions on a real
    # venue — periodic full execution mass status (exchange-time driven by
    # the strategy's tick handlers, serialized with the adapter's reconnect).
    from backend_nautilus.live.mass_status import install_periodic_mass_status

    install_periodic_mass_status(s, ee, cl, loop=loop, instrument_id=inst.id)
    return s, v


def tick(s, v, t, px=None):
    v.run_to(t)
    if px is not None:
        v.price(px)
    p = v.px
    try:
        s.on_trade_tick(H._trade_tick(t, p))
        v.pump()
        s.on_quote_tick(H._quote(t, p))
        v.pump()
    except Exception as x:
        v.exc.append("CALLBACK " + repr(x)[:200])


def enter(s, v, t0=1000):
    s._bridge._adapter.set("ohlcv_close", 50000.0 + (t0 % 7))
    tick(s, v, t0, 50000.0)
    tick(s, v, t0 + 10, 50000.0)


def run(s, v, t0, t1, px=None, dt=20, cb=None):
    t = t0
    un = mx = 0
    while t < t1:
        t += dt
        tick(s, v, t, px(t) if callable(px) else px)
        if cb:
            cb(t)
        if abs(v.pos) > 1e-9 and v.stops() + v.closes() + 1e-9 < abs(v.pos):
            un += dt
            mx = max(mx, un)
        else:
            un = 0
    v.mx = max(getattr(v, "mx", 0), mx)
    return t


def problems(s, v):
    net = float(v.pf.net_position(v.inst.id))
    ow = s._protection_owner()
    live = [(o["k"][:4], round(o["q"] - o["z"], 3)) for o in v.o.values() if o["live"]]
    tr = s.native_trade_history
    ent = sum(float(x["entry_quantity"]) for x in tr)
    ex = sum(float(x.get("exit_fill_quantity") or 0) for x in tr)
    bad = []
    if abs(v.pos) > 1e-9 and v.stops() + v.closes() + 1e-9 < abs(v.pos):
        bad.append("NAKED")
    if abs(net - v.pos) > 1e-9:
        bad.append("NET")
    if abs(v.pos) < 1e-9 and s._current_position is not None:
        bad.append("STRATEGY_OPEN")
    if abs(v.pos) < 1e-9 and live:
        bad.append("ORPHAN %s" % (live,))
    if v.exc:
        bad.append("EXC %s" % (v.exc[:2],))
    if EXQ:
        bad.append("EXQ %s" % (EXQ[:2],))
        EXQ.clear()
    if ow.fault_count:
        bad.append("FAULT %s" % (ow.last_fault,))
    if abs(v.pos) < 1e-9:
        venue_entry = sum(f["qty"] for f in v.fill_log if f["is_entry"])
        venue_exit = sum(f["qty"] for f in v.fill_log if not f["is_entry"])
        if abs(ent - venue_entry) > 1e-9 or abs(ex - venue_exit) > 1e-9:
            bad.append("LEDGER")
    return bad
