import json

import pytest

from backend_nautilus.model_bot import session as mod
from backend_nautilus.tests.model_bot.conftest import make_session
from backend_nautilus.tests.model_bot.node import run_node
from backend_nautilus.tests.model_bot.venue import HOUR, NOW, Venue

P = NOW + 720_000


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(mod, "default_price_provider", lambda _: None)
    monkeypatch.setattr(mod, "default_funding_provider", lambda _: 0.0)


def test_invalid_scored_return_no_second_order(tmp_path):  # S3, S5
    async def drive(r):
        await r.decide(NOW, .4)
        first = r.state["open_order"]["client_order_id"]
        score = r.source / "score.json"
        data = json.loads(score.read_text())
        score.unlink()
        r.strategy.poll_now()
        await r.trade(P + 1000, 50000)
        assert r.state["open_order"] is None

        data["decision_status"] = "held_no_data"
        score.write_text(json.dumps(data))
        r.strategy.poll_now()
        await r.trade(P + 2000, 50000)
        second = r.state["open_order"]
        await r.trade(P + 3000, 49900, .02)
        assert r.state["position_qty"] == 0, (first, second, r.state["position_qty"])

    run_node(tmp_path, drive, start_ms=NOW)


def test_future_host_day_is_not_persisted(tmp_path):  # S6
    s, _, _, _ = make_session(tmp_path, port=Venue())
    exchange = NOW + 12 * HOUR - 90_000
    host = exchange + 120_000
    s.start(host)
    for i in (0, 5_000, 10_000):
        s.on_tick(50000, exchange + i, host + i, size=1)
    assert s.state["data_safety"]["market_data_status"] == "fresh"
    assert s.state["day_date"] == "2026-12-26"
