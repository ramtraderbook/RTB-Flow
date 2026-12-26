"""Every invalid form of the decision source, at every moment of an order's life."""
from __future__ import annotations

import json

import pytest

from backend_nautilus.model_bot import session as session_module
from backend_nautilus.model_bot.decisions import read_decision_source
from backend_nautilus.tests.model_bot.conftest import make_session, write_decision_source
from backend_nautilus.tests.model_bot.venue import HOUR, NOW, Venue, fill, iso

H4 = 4 * HOUR
SEEN = NOW + 720_000


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(session_module, "default_price_provider", lambda _: None)
    monkeypatch.setattr(session_module, "default_funding_provider", lambda _: 0.0)


def _rewrite(source, name, change):
    path = source / name
    path.write_text(json.dumps(change(json.loads(path.read_text()))) + "\n")


def _score(**values):
    return lambda source: _rewrite(source, "score.json", lambda d: {**d, **values})


def _history(**values):
    return lambda source: _rewrite(source, "history.jsonl", lambda d: {**d, **values})


def _both(**values):
    return lambda source: (_score(**values)(source), _history(**values)(source))


def _without(key):
    return lambda source: _rewrite(source, "score.json",
                                   lambda d: {k: v for k, v in d.items() if k != key})


def _late_publication(source):
    late = iso(NOW + H4 + 2 * HOUR)
    for edit in (_score, _history):
        edit(generated_at=late)(source)


# form -> (what happens to the files, the reason shown)
FORMS = {
    "held_no_data": (_score(decision_status="held_no_data"), "status_not_applied"),
    "null_status": (_score(decision_status=None), "status_not_applied"),
    "no_status": (_without("decision_status"), "status_not_applied"),
    "late_publication": (_late_publication, "stale_publication"),
    "history_status": (_history(decision_status="held_no_data"), "history_inconsistent"),
    "history_target": (_history(target_exposure=0.1), "history_inconsistent"),
    "history_previous": (_history(previous_exposure=0.9), "history_inconsistent"),
    "recalculated": (_history(source="recalculated"), "recalculated_record"),
    "history_missing": (lambda s: (s / "history.jsonl").unlink(), "history_missing"),
    "other_target": (_both(target_exposure=0.9), "target_changed"),
    "older_decision": (_both(decision_ts=iso(NOW - H4), generated_at=iso(NOW - H4 + 720_000)),
                       "older_decision"),
    "bad_target": (_score(target_exposure="0.8"), "invalid_target"),
    "no_previous": (_without("previous_exposure"), "invalid_target"),
    "no_generated_at": (_without("generated_at"), "missing_generated_at"),
    "bad_decision_ts": (_score(decision_ts="soon"), "missing_decision_ts"),
    "not_json": (lambda s: (s / "score.json").write_text("{"), "invalid_json"),
    "not_an_object": (lambda s: (s / "score.json").write_text("[]"), "invalid_json"),
    "missing": (lambda s: (s / "score.json").unlink(), "missing_score"),
}


class Bot:
    def __init__(self, tmp_path):
        self.session, self.venue, self.cfg, self.acc = make_session(tmp_path, port=Venue())
        self.source = tmp_path / "live"
        self.now = NOW
        self.session.now_fn = lambda: self.now
        self.session.start(NOW)

    def tick(self, at, price=50000.0):
        self.now = at
        self.session.on_tick(price, at, at)

    def read(self):
        return self.session.consume_source(read_decision_source(self.source), self.now)

    def decide(self, at, target, previous=0.0):
        write_decision_source(self.source, decision_ts=iso(at), generated_at=iso(at + 720_000),
                              target_exposure=target, previous_exposure=previous)
        self.tick(at + 720_000)
        self.read()

    def acknowledge(self):
        while self.venue.queue:
            kind, item = self.venue.queue.pop(0)
            if kind == "cancel":
                self.session.on_order_canceled(item, self.now)

    def can_fill(self, order):
        self.tick(self.now + 500, 49000.0)
        return self.session.gate.may_fill(order["client_order_id"], order["side"], order["price"],
                                          49000.0, self.now, self.now, 0.5)


def resting(bot):
    bot.decide(NOW, 0.4)


def withdrawn(bot):
    resting(bot)
    (bot.source / "score.json").rename(bot.source / "away")
    bot.read()
    bot.acknowledge()
    (bot.source / "away").rename(bot.source / "score.json")


def partially_filled(bot):
    resting(bot)
    fill(bot.session, bot.venue.limit_orders[-1], bot.now + 100, quantity=0.02, rate=0.0002)


def after_restart(bot):
    resting(bot)
    restart(bot)


def restart(bot):
    bot.venue = Venue()
    bot.session = session_module.PaperSession(bot.cfg, bot.acc, bot.session.store, bot.venue,
                                              now_fn=lambda: bot.now)
    bot.session.start(bot.now + 1000)


def remainder_pending(bot):
    """The next decision is consumed; the old order's cancel is not yet acknowledged."""
    partially_filled(bot)
    bot.decide(NOW + H4, 0.8, 0.4)


@pytest.mark.parametrize("moment", [resting, withdrawn, partially_filled, after_restart,
                                    remainder_pending], ids=lambda f: f.__name__)
@pytest.mark.parametrize("form", list(FORMS))
def test_an_invalid_read_opens_nothing_and_the_valid_one_brings_the_order_back(
        tmp_path, form, moment):
    bot = Bot(tmp_path)
    moment(bot)
    good = {p.name: p.read_bytes() for p in bot.source.glob("*") if p.is_file()}
    spoil, reason = FORMS[form]
    if moment is remainder_pending:  # the same forms, applied to the decision now in force
        if form == "late_publication":
            spoil = lambda s: [e(generated_at=iso(NOW + H4 + 2 * HOUR))(s)
                               for e in (_score, _history)]
        if form == "older_decision":
            spoil = _both(decision_ts=iso(NOW), generated_at=iso(SEEN))
    submitted = len(bot.venue.limit_orders)
    order = bot.venue.limit_orders[-1] if bot.venue.limit_orders else None
    spoil(bot.source)

    bot.read()
    if order:
        assert not bot.can_fill(order)
    bot.acknowledge()
    for _ in range(3):
        bot.tick(bot.now + 6000)
        bot.read()
        bot.session.maintain(bot.now)

    safety = bot.session.state["data_safety"]
    assert safety["decision_reason"] == reason and safety["decision_status"] != "ok"
    assert len(bot.venue.limit_orders) == submitted
    assert bot.session.state["open_order"] is None

    for name, data in good.items():
        (bot.source / name).write_bytes(data)
    bot.read()
    bot.tick(bot.now + 6000)
    assert bot.session.state["data_safety"]["decision_status"] == "ok"
    assert len(bot.venue.limit_orders) == submitted + 1
    held = bot.session.state["position_qty"]
    assert bot.venue.limit_orders[-1]["side"] == "BUY" and bot.venue.limit_orders[-1][
        "quantity"] == pytest.approx(bot.session.state["target_exposure"] * 0.2 - held, abs=0.002)


@pytest.mark.parametrize("minutes", [0, 11, 59])
def test_the_decision_in_force_stays_until_the_next_is_published(tmp_path, minutes):
    bot = Bot(tmp_path)
    resting(bot)
    bot.tick(NOW + H4 + minutes * 60_000)  # a silent market in between withdraws it
    bot.acknowledge()
    bot.tick(bot.now + 6000)
    posted, cancels = len(bot.venue.limit_orders), len(bot.venue.cancels)
    for _ in range(3):
        bot.read()
        bot.tick(bot.now + 6000)
    assert bot.session.state["data_safety"]["decision_status"] == "ok"
    assert bot.session.state["open_order"]["status"] != "canceling"
    assert (len(bot.venue.limit_orders), len(bot.venue.cancels)) == (posted, cancels)


@pytest.mark.parametrize("status", ["held_no_data", "applied"])
def test_a_newer_decision_read_before_the_first_trade_stops_the_previous_one(tmp_path, status):
    bot = Bot(tmp_path)
    resting(bot)
    bot.now = NOW + H4 + 720_000  # down until the next decision is out
    restart(bot)
    write_decision_source(bot.source, decision_ts=iso(NOW + H4), generated_at=iso(NOW + H4 + 720_000),
                          target_exposure=0.1, previous_exposure=0.4, decision_status=status)
    bot.now += 2000
    assert bot.read() == "waiting"
    bot.tick(bot.now + 100)
    assert bot.venue.limit_orders == []
    bot.read()
    assert [o["quantity"] for o in bot.venue.limit_orders] == (
        [pytest.approx(0.02)] if status == "applied" else [])


def test_no_new_decision_for_over_five_hours_withdraws(tmp_path):
    bot = Bot(tmp_path)
    resting(bot)
    bot.tick(NOW + H4 + HOUR + 1000)
    bot.read()
    bot.acknowledge()
    bot.tick(bot.now + 6000)
    assert bot.session.state["data_safety"]["decision_reason"] == "no_new_decision"
    assert bot.session.state["open_order"] is None
