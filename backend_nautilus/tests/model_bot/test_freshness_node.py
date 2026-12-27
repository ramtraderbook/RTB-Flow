"""The same invariants on the real strategy and sandbox client, scripted."""
from __future__ import annotations

import asyncio
import json

import pytest

from backend_nautilus.model_bot import session as session_module
from backend_nautilus.tests.model_bot.node import run_node
from backend_nautilus.tests.model_bot.venue import HOUR, NOW
from backend_nautilus.tests.model_bot.venue import iso
from backend_nautilus.tests.model_bot.conftest import write_decision_source

H4 = 4 * HOUR
SEEN = NOW + 720_000
NEXT = SEEN + H4


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(session_module, "default_price_provider", lambda _: None)


def _watch(rig):
    """Every submission of the node is checked against what was really delivered."""
    if getattr(rig, "seen", None) is not None:
        return
    rig.seen, rig.sent = [], []
    real_trade, strategy = rig.trade, rig.strategy
    real_limit, real_market = strategy.submit_limit, strategy.submit_market

    async def trade(at, price, size=1.0, side="S"):
        last = rig.seen[-1][0] if rig.seen else 0
        if at >= last:
            rig.seen.append((at, max(rig.clock["ms"], at), price))
        await real_trade(at, price, size, side)

    def fresh():
        ts, arrival, _price = rig.seen[-1]
        return rig.clock["ms"] - arrival <= 60_000 and rig.clock["ms"] - ts <= 65_000

    def increases(side, quantity):
        held = rig.state["position_qty"]
        after = held + (quantity if side == "BUY" else -quantity)
        return abs(after) > abs(held) + 1e-9

    def limit(**kw):
        assert rig.seen and (fresh() or not increases(kw["side"], kw["quantity"])), kw
        rig.sent.append(kw["client_order_id"])
        real_limit(**kw)

    def market(**kw):
        if "model-paper:restore" not in kw.get("tags", ()):
            assert fresh() and not increases(kw["side"], kw["quantity"]), kw
            worse = kw["price"] <= rig.seen[-1][2] if kw["side"] == "SELL" \
                else kw["price"] >= rig.seen[-1][2]
            assert worse, kw
        rig.sent.append(kw["client_order_id"])
        real_market(**kw)

    rig.trade, strategy.submit_limit, strategy.submit_market = trade, limit, market


async def _poll(rig, at):
    rig.clock["ms"] = at
    rig.strategy.poll_now()
    await asyncio.sleep(0.15)


async def _publish(rig, at, target):
    write_decision_source(rig.source, decision_ts=iso(at), generated_at=iso(at + 720_000),
                          target_exposure=target, append_history=True)
    await _poll(rig, at + 720_000)


async def _long_with_a_resting_buy(rig):
    """Long 0.04, then a buy of about 0.04 more resting at 50000."""
    _watch(rig)
    await rig.decide(NOW, 0.2)
    await rig.trade(SEEN + 1000, 49_900.0)
    await rig.trade(NEXT - 1000, 50_000.0)
    await _publish(rig, NOW + H4, 0.4)
    assert rig.state["position_qty"] == pytest.approx(0.04)
    assert rig.state["open_order"]["side"] == "BUY"


def _records(session, name):
    path = getattr(session.store.paths, f"{name}_path")
    return [json.loads(x) for x in path.read_text().splitlines()] if path.is_file() else []


def _books(session, engine_qty):
    state = session.state
    fills = [r for r in _records(session, "fills") if r["event"] == "fill"]
    held = sum(r["quantity"] * (1 if r["side"] == "BUY" else -1) for r in fills)
    assert engine_qty == pytest.approx(state["position_qty"], abs=1e-9)
    assert held == pytest.approx(state["position_qty"], abs=1e-9)
    ids = [r["id"] for name in ("events", "decisions", "orders", "fills", "equity", "limits")
           for r in _records(session, name)]
    assert len(ids) == len(set(ids))


def _run(tmp_path, script, account="A"):
    box = {}

    async def watched(rig):
        _watch(rig)
        await script(rig)
        box["sent"] = rig.sent

    session, engine_qty = run_node(tmp_path, watched, account=account, start_ms=NOW)
    assert len(box["sent"]) == len(set(box["sent"]))
    _books(session, engine_qty)
    return session


@pytest.mark.parametrize("account", ["A", "B"])
def test_outage_ended_before_the_timer_noticed(tmp_path, account):
    async def script(rig):
        await rig.decide(NOW, 0.2)
        await rig.trade(SEEN + 1000, 49_900.0)
        held = rig.state["position_qty"]
        await rig.trade(NEXT - 1000, 50_000.0)
        await _publish(rig, NOW + H4, 0.4)
        await rig.trade(NEXT + 200_000, 47_000.0)
        await rig.trade(NEXT + 201_000, 47_000.0)  # the cancel is acknowledged by now
        assert rig.state["position_qty"] == pytest.approx(held)
        assert rig.state["open_order"]["price"] == 47_000.0

    _run(tmp_path, script, account)


def test_outage_noticed_by_the_timer(tmp_path):
    async def script(rig):
        await _long_with_a_resting_buy(rig)
        await _poll(rig, NEXT + 90_000)
        assert rig.state["open_order"] is None
        await rig.trade(NEXT + 95_000, 47_000.0)
        assert rig.state["position_qty"] == pytest.approx(0.04)
        await rig.trade(NEXT + 96_000, 46_900.0)
        assert rig.state["position_qty"] == pytest.approx(0.08, abs=0.01)

    _run(tmp_path, script)


def test_buffered_trades_after_an_outage_fill_nothing(tmp_path):
    async def script(rig):
        await _long_with_a_resting_buy(rig)
        rig.clock["ms"] = NEXT + 300_000
        for i in range(3):
            await rig.trade(NEXT + 1000 + i, 45_000.0)
        assert rig.state["position_qty"] == pytest.approx(0.04)

    _run(tmp_path, script)


@pytest.mark.parametrize("price", [52_000.0, 47_000.0])
def test_a_resting_reduction_across_an_outage(tmp_path, price):
    async def script(rig):
        await rig.decide(NOW, 0.4)
        await rig.trade(SEEN + 1000, 49_900.0)
        await rig.trade(NEXT - 1000, 50_000.0)
        await _publish(rig, NOW + H4, 0.2)
        assert rig.state["open_order"]["side"] == "SELL"
        await rig.trade(NEXT + 200_000, price)
        await rig.trade(NEXT + 201_000, price, size=0.001, side="B")
        if price < 50_000:
            assert rig.state["open_order"]["price"] == price
        else:
            fill = [r for r in _records(rig.strategy.session, "fills")
                    if r["event"] == "fill"][-1]
            assert (fill["side"], fill["price"]) == ("SELL", 50_000.0)

    _run(tmp_path, script)


def test_flatten_during_an_outage_ignores_trades_from_before_it(tmp_path):
    async def script(rig):
        await _long_with_a_resting_buy(rig)
        await rig.command("flatten", NEXT + 1_800_000)
        await _poll(rig, NEXT + 1_830_000)
        await rig.trade(NEXT + 2000, 49_000.0)
        assert rig.state["position_qty"] == pytest.approx(0.04)
        assert rig.state["closing"]["waiting"] == "waiting_for_data"
        await rig.trade(NEXT + 1_840_000, 48_000.0)
        assert rig.state["position_qty"] == 0.0

    _run(tmp_path, script)


def test_loss_limit_then_silence_waits(tmp_path):
    async def script(rig):
        await rig.decide(NOW, 1.0)
        await rig.trade(SEEN + 1000, 49_900.0)
        await rig.trade(SEEN + 2000, 40_000.0)
        for after in (13_000, 59_000, 200_000):
            await _poll(rig, SEEN + 2000 + after)
        assert rig.state["status"] == "closing"
        assert rig.state["closing"]["waiting"] == "waiting_for_data"
        assert rig.state["position_qty"] > 0
        await rig.trade(SEEN + 300_000, 39_000.0, size=5.0)
        assert rig.state["position_qty"] == 0.0

    _run(tmp_path, script)


def test_the_fallback_waits_when_data_stops_during_a_close(tmp_path):
    async def script(rig):
        await _long_with_a_resting_buy(rig)
        await rig.command("flatten", NEXT + 1000)
        await rig.trade(NEXT + 2000, 50_000.0, size=0.001)
        await _poll(rig, NEXT + 80_000)
        assert rig.state["position_qty"] == pytest.approx(0.039)
        await rig.trade(NEXT + 90_000, 49_000.0, size=0.001)
        await _poll(rig, NEXT + 91_000)
        assert rig.state["position_qty"] == 0.0

    _run(tmp_path, script)


def test_a_clock_difference_posts_nothing(tmp_path):
    async def script(rig):
        rig.clock["ms"] = SEEN + 30_000  # the host runs 30 s ahead of the exchange
        write_decision_source(rig.source, decision_ts=iso(NOW), generated_at=iso(SEEN),
                              target_exposure=0.4, append_history=True)
        rig.seen.append((SEEN, rig.clock["ms"], 50_000.0))
        await type(rig).trade(rig, SEEN, 50_000.0)
        rig.strategy.poll_now()
        await asyncio.sleep(0.2)
        assert rig.state["open_order"] is None
        assert rig.state["data_safety"]["market_data_reason"] == "clock_difference"

    _run(tmp_path, script)


def test_restart_posts_nothing_before_the_first_trade(tmp_path):
    async def first(rig):
        await _long_with_a_resting_buy(rig)

    _run(tmp_path, first)

    async def second(rig):
        rig.clock["ms"] = NEXT + 600_000
        await _poll(rig, NEXT + 600_000)
        assert (rig.state["open_order"], rig.sent) == (None, [])
        await rig.trade(NEXT + 601_000, 48_000.0)
        assert rig.state["open_order"]["price"] == 48_000.0

    box = {}

    async def watched(rig):
        _watch(rig)
        await second(rig)
        box["engine"] = True

    session, engine_qty = run_node(tmp_path, watched, start_ms=NEXT + 600_000)
    _books(session, engine_qty)


def test_an_order_held_for_its_log_is_not_sent_after_an_outage(tmp_path):
    async def script(rig):
        await rig.decide(NOW, 0.2)
        await rig.trade(SEEN + 1000, 49_900.0)
        await rig.trade(NEXT - 1000, 50_000.0)
        session = rig.strategy.session
        real, locked = session.store.append, {"on": True}

        def append(kind, row):
            if kind == "orders" and locked["on"]:
                raise PermissionError("locked")
            real(kind, row)

        session.store.append = append
        await _publish(rig, NOW + H4, 0.4)
        locked["on"] = False
        await _poll(rig, NEXT + 200_000)
        assert rig.state["open_order"] is None and len(rig.sent) == 1

    _run(tmp_path, script)
