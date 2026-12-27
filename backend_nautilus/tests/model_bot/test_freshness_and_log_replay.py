import asyncio
import json

import pytest

from backend_nautilus.model_bot import session
from backend_nautilus.model_bot.state import PaperStateStore
from backend_nautilus.tests.model_bot.conftest import make_session
from backend_nautilus.tests.model_bot.node import run_node
from backend_nautilus.tests.model_bot.venue import HOUR, NOW, Venue, decide

P = NOW + 720_000


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(session, "default_price_provider", lambda _: None)
    monkeypatch.setattr(session, "default_funding_provider", lambda _: 0.0)


@pytest.mark.parametrize("case", ["outage", "buffered_flatten"])
def test_stale_data_cannot_fill(tmp_path, case):  # S3, S5, S6
    async def drive(r):
        await r.decide(NOW, .3)
        await r.trade(P + 1500, 49_900)
        assert r.state["position_qty"] == pytest.approx(.06)
        if case == "outage":
            await r.decide(NOW + 4 * HOUR, .5)
            t = P + 4 * HOUR + 180_000
            r.clock["ms"] = t
            r.strategy.poll_now()
            await asyncio.sleep(.15)
            await r.trade(t + 2000, 47_000)
        else:
            t = P + 1_800_000
            await r.command("flatten", t)
            r.clock["ms"] = t + 30_000
            r.strategy.poll_now()
            await asyncio.sleep(.2)
            assert r.state["closing"]["waiting"] == "waiting_for_data"
            await r.trade(P + 4000, 49_000)

    _, qty = run_node(tmp_path, drive, start_ms=NOW)
    assert qty == pytest.approx(.06)


@pytest.mark.parametrize("case", ["quote", "rejection", "restart"])
def test_limit_submission_requires_fresh_inputs(tmp_path, case):  # S3, S5, S8
    s, v, cfg, acc = make_session(tmp_path, port=Venue())
    s.now_fn = lambda: P + 180_000
    s.start(NOW)
    if case == "quote":
        s.on_quote(47_999, 48_000, P - 120_000, P)
        decide(s, tmp_path, NOW, .4)
        assert v.limit_orders[0]["price"] == 50_000
    else:
        decide(s, tmp_path, NOW, .55)
        if case == "rejection":
            cid = v.limit_orders[0]["client_order_id"]
            s.on_order_rejected(cid, "POST_ONLY would cross", P + 180_000)
            assert len(v.limit_orders) == 1
        else:
            port = Venue()
            restarted = session.PaperSession(
                cfg, acc, PaperStateStore(s.store.paths), port
            )
            restarted.start(P + 6 * HOUR)
            assert port.limit_orders == []


def test_replay_does_not_duplicate_durable_intent(tmp_path):  # S8
    class PowerLoss(BaseException):
        pass

    s, v, cfg, acc = make_session(tmp_path, port=Venue())
    s.now_fn = lambda: P
    s.start(NOW)
    append = s.store.append

    def locked(kind, row):
        if kind == "orders":
            raise PermissionError("sharing violation")
        append(kind, row)

    s.store.append = locked
    decide(s, tmp_path, NOW, .45)
    assert not v.limit_orders

    def append_then_die(kind, row):
        append(kind, row)
        if kind == "orders" and row["event"] == "intent":
            raise PowerLoss()

    s.store.append = append_then_die
    with pytest.raises(PowerLoss):
        s.flush_logs(P + 100)

    restarted = session.PaperSession(
        cfg, acc, PaperStateStore(s.store.paths), Venue(), now_fn=lambda: P + 100
    )
    restarted.start(P + 100)
    restarted.maintain(P + 100)
    rows = [json.loads(line) for line in s.store.paths.orders_path.read_text().splitlines()]
    assert len([row for row in rows if row["event"] == "intent"]) == 1
