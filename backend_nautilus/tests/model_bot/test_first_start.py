"""An account's test begins at its first ever start."""
from __future__ import annotations

import json

import pytest

from backend_nautilus.hourly_flow.paper import load_paper_status
from backend_nautilus.hourly_flow.paper_records import published
from backend_nautilus.model_bot import session as session_module
from backend_nautilus.model_bot.decisions import read_decision_source
from backend_nautilus.tests.model_bot.conftest import make_session, write_decision_source
from backend_nautilus.tests.model_bot.venue import HOUR, NOW, Venue, fill, iso

H4 = 4 * HOUR
FIRST_START = NOW + 2 * HOUR  # 14:00, between the 12:00 and 16:00 decisions


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(session_module, "default_price_provider", lambda _: None)
    monkeypatch.setattr(session_module, "default_funding_provider", lambda _: 0.0)


class Bot:
    def __init__(self, tmp_path, account):
        self.source = tmp_path / "live"
        self.session, self.venue, self.cfg, self.acc = make_session(
            tmp_path, account=account, port=Venue())
        self.now = FIRST_START
        self.publish(0, 0.2)  # out at 12:12, long before the first start
        self.boot(FIRST_START)

    def boot(self, at):
        self.now = at
        self.venue = Venue()
        self.session = session_module.PaperSession(
            self.cfg, self.acc, self.session.store, self.venue, now_fn=lambda: self.now,
            funding_provider=lambda ts: 0.0)
        self.session.start(at)
        while self.venue.queue:  # the restore of a held position
            _, item = self.venue.queue.pop(0)
            fill(self.session, item, at)
        self.read()

    def publish(self, number, target):
        at = NOW + number * H4
        write_decision_source(self.source, decision_ts=iso(at), generated_at=iso(at + 720_000),
                              target_exposure=target, append_history=True)

    def tick(self, at):
        self.now = at
        self.session.on_tick(50000.0, at, at)

    def read(self):
        return self.session.consume_source(read_decision_source(self.source), self.now)

    def normal(self, number):
        """One published decision, taken and filled."""
        self.publish(number, 0.2 if number % 2 else 0.4)
        self.tick(NOW + number * H4 + 721_000)
        self.read()
        for order in self.venue.limit_orders:
            fill(self.session, order, self.now + 1000, rate=0.0002)
        self.venue.limit_orders.clear()

    def verdict(self):
        status = load_paper_status(self.cfg.state_root, self.now)
        return status["accounts"][self.acc.account_id]["s10"]

    def rows(self):
        text = self.session.store.paths.decisions_path.read_text()
        return [json.loads(line) for line in text.splitlines()]


@pytest.mark.parametrize("account", ["A", "B"])
def test_a_decision_out_before_the_first_start_is_neither_received_nor_missed(tmp_path, account):
    bot = Bot(tmp_path, account)
    bot.tick(FIRST_START + 1000)
    bot.read()
    bot.read()
    state = bot.session.state
    assert (state["counters"]["decisions_received"], state["counters"]["decisions_missed"]) == (0, 0)
    assert [r["event"] for r in bot.rows()] == ["before_first_start"]
    safety = state["data_safety"]
    assert (safety["decision_status"], safety["decision_reason"]) == (
        "waiting_first_decision", "waiting_first_decision")
    assert bot.venue.limit_orders == []


@pytest.mark.parametrize("account", ["A", "B"])
def test_restart_then_25_decisions_pass_and_a_later_miss_fails(tmp_path, account):
    bot = Bot(tmp_path, account)
    bot.tick(FIRST_START + 1000)
    bot.read()
    bot.boot(FIRST_START + 1_800_000)  # stopped and started before the first decision
    assert bot.session.state["first_start_ts"] == FIRST_START
    for number in range(1, 26):
        bot.normal(number)
    bot.tick(bot.now + 600_000)
    counters = bot.session.state["counters"]
    assert (counters["decisions_received"], counters["decisions_missed"]) == (25, 0)
    rows = published(bot.session.store.paths.root, bot.session.state)
    assert [r["decision_ts"] for r in rows] == [NOW + n * H4 for n in range(1, 26)]
    s10 = bot.verdict()
    assert (s10["decisions_ok"], s10["verdict"]) == (True, "pass"), s10

    bot.publish(26, 0.2)  # out while stopped, and too old at the next start
    bot.boot(NOW + 26 * H4 + 2 * HOUR)
    bot.tick(bot.now + 1000)
    bot.read()
    assert bot.session.state["counters"]["decisions_missed"] == 1
    s10 = bot.verdict()
    assert (s10["decisions_ok"], s10["verdict"]) == (False, "fail"), s10


def test_a_recent_decision_is_taken_late_and_counts(tmp_path):
    bot = Bot(tmp_path, "A")
    bot.publish(1, 0.4)
    bot.boot(NOW + H4 + 1_800_000)
    bot.session.state["first_start_ts"] = bot.now  # published before this first start
    bot.tick(bot.now + 1000)
    assert bot.read() == "matched"
    counters = bot.session.state["counters"]
    assert (counters["decisions_matched"], counters["decisions_late"]) == (1, 1)
    assert len(published(bot.session.store.paths.root, bot.session.state)) == 1


def test_a_miss_after_the_first_start_counts_even_before_anything_was_taken(tmp_path):
    bot = Bot(tmp_path, "A")
    bot.tick(FIRST_START + 1000)
    bot.read()
    bot.publish(1, 0.4)  # out at 16:12 while stopped
    bot.boot(NOW + H4 + 2 * HOUR)
    bot.tick(bot.now + 1000)
    bot.read()
    bot.normal(2)
    assert bot.session.state["counters"]["decisions_missed"] == 1
    rows = published(bot.session.store.paths.root, bot.session.state)
    assert [(r["decision_ts"], r["consumed"] is None) for r in rows] == [
        (NOW + H4, True), (NOW + 2 * H4, False)]
    assert bot.verdict()["decisions_ok"] is False
