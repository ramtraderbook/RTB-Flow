"""B1, H2, M4 on the real sandbox node."""
from __future__ import annotations

import json
import math

import pytest

from backend_nautilus.tests.model_bot.node import run_node
from backend_nautilus.tests.model_bot.venue import NOW

SEEN = NOW + 720_000


def _fills(session):
    rows = [json.loads(x) for x in session.store.paths.fills_path.read_text().splitlines()]
    return [r for r in rows if r.get("event") == "fill"]


def test_thin_market_close_completes_at_the_traded_prices(tmp_path):
    prices = [49900.0, 49800.0, 49950.0, 49700.0]

    async def script(rig):
        await rig.decide(NOW, 0.2)  # 0.04 BTC at 50000
        await rig.trade(SEEN + 1000, 49970.0)
        assert rig.state["position_qty"] == pytest.approx(0.04)
        await rig.command("flatten", SEEN + 2000)
        for i, price in enumerate(prices):
            await rig.trade(SEEN + 3000 + i * 100, price, size=0.01)

    session, engine_qty = run_node(tmp_path, script, start_ms=NOW)
    closes = _fills(session)[1:]
    assert [(f["side"], f["quantity"], f["price"]) for f in closes] == [
        ("SELL", 0.01, math.floor(p * 0.99985 * 10 + 1e-9) / 10) for p in prices]
    assert (session.state["position_qty"], engine_qty, session.state["status"]) == (0.0, 0.0, "running")


def test_close_never_fills_at_the_old_limit(tmp_path):
    async def script(rig):
        await rig.decide(NOW, 0.2)
        await rig.trade(SEEN + 1000, 49970.0, size=0.02)  # half filled, the rest rests at 50000
        await rig.command("flatten", SEEN + 2000)
        await rig.trade(SEEN + 3000, 45000.0, size=5.0)  # through the old limit

    session, engine_qty = run_node(tmp_path, script, start_ms=NOW)
    last = _fills(session)[-1]
    assert (last["side"], last["quantity"]) == ("SELL", 0.02)
    assert last["price"] <= 45000.0
    assert (session.state["position_qty"], engine_qty) == (0.0, 0.0)


def test_a_trade_older_than_the_last_one_cannot_fill(tmp_path):
    async def script(rig):
        await rig.decide(NOW, 0.2)
        await rig.trade(SEEN + 60_000, 50010.0, side="B")
        await rig.trade(SEEN + 30_000, 49000.0)

    session, engine_qty = run_node(tmp_path, script, start_ms=NOW)
    assert (session.state["position_qty"], engine_qty) == (0.0, 0.0)
