#!/usr/bin/env python
"""Operator probe, Binance Futures TESTNET only: how a `closePosition` stop behaves.

Needs a flat BTCUSDT account without orders and no bot session on it.  Places
small real testnet orders, prints one line per question, always ends flat and
without orders, and saves the raw answers (never a key) as JSON.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import signal
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from nautilus_trader.adapters.binance.common.enums import (  # noqa: E402
    BinanceAccountType, BinanceEnvironment,
)
from nautilus_trader.adapters.binance.common.urls import get_http_base_url  # noqa: E402
from nautilus_trader.adapters.binance.http.client import BinanceHttpClient  # noqa: E402
from nautilus_trader.common.component import LiveClock  # noqa: E402
from nautilus_trader.core.nautilus_pyo3 import HttpMethod  # noqa: E402

from backend_nautilus.live import venue_flatten as VF  # noqa: E402

TESTNET_URL = get_http_base_url(BinanceAccountType.USDT_FUTURES, BinanceEnvironment.TESTNET, False)
SYMBOL = "BTCUSDT"
ALGO, ORDER = "/fapi/v1/algoOrder", "/fapi/v1/order"


class Venue:
    def __init__(self, key: str, secret: str, base_url: str) -> None:
        self.clock = LiveClock()
        self.http = BinanceHttpClient(
            clock=self.clock, api_key=key, api_secret=secret, base_url=base_url,
        )
        self.raw: list[dict] = []

    async def call(self, method, path: str, **params):
        """(answer, error code); every raw answer is kept."""
        params = {"symbol": SYMBOL, **{k: str(v) for k, v in params.items()}}
        sent = dict(params)
        params.update(timestamp=str(self.clock.timestamp_ms()), recvWindow="5000")
        entry = {"ms": self.clock.timestamp_ms(), "method": str(method), "path": path,
                 "params": sent}
        self.raw.append(entry)
        try:
            body = await self.http.sign_request(method, path, payload=params)
        except Exception as exc:
            message = getattr(exc, "message", None)
            code = message.get("code") if isinstance(message, dict) else type(exc).__name__
            entry["error"] = message if isinstance(message, dict) else code
            return None, code
        entry["answer"] = json.loads(body)
        return entry["answer"], None

    async def must(self, method, path: str, **params):
        answer, code = await self.call(method, path, **params)
        if code is not None:
            raise RuntimeError(f"{path} refused: {code}")
        return answer

    async def position(self) -> float:
        rows = await self.must(HttpMethod.GET, "/fapi/v2/positionRisk")
        return sum(float(r["positionAmt"]) for r in rows)

    async def algos(self) -> list:
        return await self.must(HttpMethod.GET, "/fapi/v1/openAlgoOrders")

    async def orders(self) -> list:
        return await self.must(HttpMethod.GET, "/fapi/v1/openOrders")

    async def price(self) -> float:
        answer = await self.must(HttpMethod.GET, "/fapi/v1/ticker/price")
        return float(answer["price"])

    async def market(self, side: str, qty: float, reduce: bool = False):
        extra = {"reduceOnly": "true"} if reduce else {}
        return await self.must(HttpMethod.POST, ORDER, side=side, type="MARKET",
                               quantity=f"{qty:.3f}", **extra)

    async def stop(self, trigger: float, qty: float | None = None):
        """A SELL stop: closePosition without `qty`, else reduce-only."""
        cid = "RTBNET-" + uuid.uuid4().hex[:20]
        size = ({"closePosition": "true"} if qty is None
                else {"quantity": f"{qty:.3f}", "reduceOnly": "true"})
        _, code = await self.call(
            HttpMethod.POST, ALGO, algoType="CONDITIONAL", side="SELL", type="STOP_MARKET",
            triggerPrice=f"{trigger:.1f}", workingType="CONTRACT_PRICE",
            clientAlgoId=cid, **size,
        )
        return cid, code

    async def algo(self, cid: str) -> dict:
        answer, code = await self.call(HttpMethod.GET, ALGO, clientAlgoId=cid)
        return answer or {"algoStatus": f"query refused {code}"}

    async def resting(self, cid: str) -> bool:
        return any(r.get("clientAlgoId") == cid for r in await self.algos())

    async def clean(self) -> str:
        """Cancel everything and close the position; returns what is left."""
        left = "unknown"
        for _ in range(3):
            try:
                for row in await self.algos():
                    await self.call(HttpMethod.DELETE, ALGO, clientAlgoId=row["clientAlgoId"])
                await self.call(HttpMethod.DELETE, "/fapi/v1/allOpenOrders")
                amount = await self.position()
                if amount:
                    await self.market("SELL" if amount > 0 else "BUY", abs(amount), True)
                    await asyncio.sleep(1.0)
                left = (f"position {await self.position()}, {len(await self.orders())} orders, "
                        f"{len(await self.algos())} algo orders")
                if left == "position 0.0, 0 orders, 0 algo orders":
                    break
            except Exception as exc:
                left = f"unknown ({exc})"
        return left


async def _questions(v: Venue, say, fire_wait: float) -> None:
    price = await v.price()
    qty = max(0.002, math.ceil(110.0 / price * 1000) / 1000)  # two targets, min notional
    half = math.floor(qty * 500) / 1000

    cid, code = await v.stop(price * 0.9)
    say("Q3 closePosition stop while flat", "accepted" if code is None else f"refused {code}")
    if code is None:
        await v.call(HttpMethod.DELETE, ALGO, clientAlgoId=cid)

    await v.market("BUY", qty)
    net, net_code = await v.stop(price * 0.9)
    stop, stop_code = await v.stop(price * 0.92, qty)
    targets = []
    for factor, size in ((1.05, half), (1.06, qty - half)):
        _, code = await v.call(
            HttpMethod.POST, ORDER, side="SELL", type="LIMIT", timeInForce="GTC",
            quantity=f"{size:.3f}", price=f"{price * factor:.1f}", reduceOnly="true",
        )
        targets.append(code)
    say("Q1 closePosition + reduce-only stop + two reduce-only targets rest together",
        f"net={net_code or await v.resting(net)} stop={stop_code or await v.resting(stop)} "
        f"targets_refused={targets} open_limits={len(await v.orders())}")
    _, code = await v.stop(price * 0.89)
    say("Q2 second closePosition stop", "accepted" if code is None else f"refused {code}")

    await v.market("BUY", qty)
    say("Q4 closePosition stop after a manual add", "stays" if await v.resting(net) else "gone")

    await v.call(HttpMethod.DELETE, ALGO, clientAlgoId=stop)
    await v.call(HttpMethod.DELETE, "/fapi/v1/allOpenOrders")
    await v.market("SELL", await v.position(), True)
    closed = time.monotonic()
    while (status := (await v.algo(net)).get("algoStatus")) == "NEW" and time.monotonic() - closed < 10:
        await asyncio.sleep(0.05)
    ms = int((time.monotonic() - closed) * 1000)
    say("Q5/Q6 cancelled by Binance when flat",
        f"no, still NEW after {ms} ms" if status == "NEW" else f"yes, status {status} within {ms} ms")
    await v.call(HttpMethod.DELETE, ALGO, clientAlgoId=net)

    await v.market("BUY", qty)
    for offset in (0.0003, 0.001):  # a second, lower try if it would trigger at once
        net, code = await v.stop((await v.price()) * (1 - offset))
        if code is None:
            break
    if code is not None:
        say("Q7 fires after an add", f"not placed: {code}")
        return
    await v.market("BUY", qty)
    start = time.monotonic()
    while (row := await v.algo(net)).get("algoStatus") == "NEW" and time.monotonic() - start < fire_wait:
        await asyncio.sleep(0.5)
    if row.get("algoStatus") == "NEW":
        say("Q7 fires after an add", f"did not fire in {fire_wait:.0f} s; run again")
        return
    await asyncio.sleep(2.0)
    row = await v.algo(net)
    say("Q7 fires after an add", f"position left {await v.position()} (bought {2 * qty:.3f})")
    order_id = row.get("actualOrderId")
    say("Q8 algo query after firing", json.dumps(
        {k: row.get(k) for k in ("algoStatus", "clientAlgoId", "actualOrderId", "quantity")}))
    if order_id:
        order, _ = await v.call(HttpMethod.GET, ORDER, orderId=order_id)
        trades, _ = await v.call(HttpMethod.GET, "/fapi/v1/userTrades", orderId=order_id)
        order = order or {}
        say("Q8 order", json.dumps({k: order.get(k) for k in (
            "orderId", "clientOrderId", "type", "origType", "status", "closePosition",
            "reduceOnly", "origQty", "executedQty")}))
        say("Q8 trades", f"{len(trades or [])} with order id {order_id}; "
            f"fields {sorted(trades[0]) if trades else []}")


async def probe(v: Venue, out: Path, *, fire_wait: float = 300.0, say=None) -> int:
    say = say or (lambda question, answer: print(f"{question}: {answer}", flush=True))
    previous = None
    try:
        hedge = await v.must(HttpMethod.GET, "/fapi/v1/positionSide/dual")
        if hedge.get("dualSidePosition") or await v.position() or await v.orders() or await v.algos():
            say("refused", "needs a one-way, flat BTCUSDT account without orders; nothing sent")
            return 2
        try:
            await _questions(v, say, fire_wait)
            return 0
        finally:
            # A second Ctrl+C must not leave the account open.
            try:
                previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
            except ValueError:
                pass
            left = await v.clean()
            say("end", left)
    finally:
        if previous is not None:
            signal.signal(signal.SIGINT, previous)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(v.raw, indent=1), encoding="utf-8")
        say("raw answers", str(out))


def main(argv=None, environ=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", default=TESTNET_URL)
    parser.add_argument("--fire-wait", type=float, default=300.0)
    parser.add_argument("--out", type=Path, default=ROOT / "logs" / f"probe_close_position_{int(time.time())}.json")
    args = parser.parse_args(argv)
    if args.base_url.rstrip("/") != TESTNET_URL:
        print(f"refused: this probe runs on testnet only ({TESTNET_URL})", file=sys.stderr)
        return 2
    env = VF.resolve_environment(ROOT) if environ is None else environ
    try:
        key, secret = VF.load_credentials(VF.LANE_TESTNET, env)
    except VF.CredentialsError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        return asyncio.run(probe(Venue(key, secret, TESTNET_URL), args.out, fire_wait=args.fire_wait))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"probe failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
