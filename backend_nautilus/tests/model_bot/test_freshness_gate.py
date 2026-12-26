"""One owner of market freshness: source scan, every stale path, clock and log rules."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from backend_nautilus.model_bot import freshness, session as session_module
from backend_nautilus.model_bot.freshness import MarketGate
from backend_nautilus.model_bot.state import PaperStateStore, append_jsonl, read_records
from backend_nautilus.tests.model_bot.conftest import make_session
from backend_nautilus.tests.model_bot.venue import HOUR, NOW, Venue, decide, fill, open_position

H4 = 4 * HOUR
SEEN = NOW + 720_000
PACKAGE = Path(freshness.__file__).parent
FIELDS = "last_price|last_price_ts|last_trade_ts|best_bid|best_ask|best_quote_ts|best_quote_seen_ms"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(session_module, "default_price_provider", lambda _: None)
    monkeypatch.setattr(session_module, "default_funding_provider", lambda _: 0.0)


# ── the source scan ──────────────────────────────────────────────────────

FORBIDDEN = {
    "reads a market value": rf"""(\[|\.get\()\s*["']({FIELDS})["']""",
    "submits to the port": r"port\.submit_(limit|market)\(|port\.prepare_restore\(",
    "judges a limit fill": r"through_price_reached\(",
}


def test_only_the_freshness_module_reads_market_data_or_submits():
    found = []
    for path in sorted(PACKAGE.glob("*.py")):
        if path.name == "freshness.py":
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for what, pattern in FORBIDDEN.items():
                if re.search(pattern, line) and not line.lstrip().startswith("def "):
                    found.append(f"{path.name}:{number} {what}: {line.strip()}")
    assert found == []


# ── every submission and fill path, with stale data ──────────────────────

def _increases(session, venue):
    position, out = session.state["position_qty"], []
    for o in venue.limit_orders:
        after = position + o["quantity"] * (1 if o["side"] == "BUY" else -1)
        if abs(after) > abs(position) + 1e-9:
            out.append(o)
    return out


def _check(tmp_path, now, target=0.8):
    return {"usable": True, "reason": None, "decision_ts_ms": NOW + H4, "generated_at_ms": now,
            "target_exposure": target, "decision_status": "applied"}


def _resting(tmp_path, clock):
    """Long 0.1 with a resting buy of 0.06 more, then silence."""
    session, venue, cfg, acc = open_position(tmp_path, target=0.5)
    session.now_fn = lambda: clock["ms"]
    decide(session, tmp_path, NOW + H4, 0.8)
    clock["ms"] = NOW + H4 + 720_000
    return session, venue, cfg, acc


def _may_fill(session, order, at, price, now):
    session.gate.observe_trade(price, 9.0, at, now)
    return session.gate.may_fill(order["client_order_id"], order["side"], order["price"],
                                 price, at, now, 0.5)


def path_decision(tmp_path, clock):
    session, venue, *_ = open_position(tmp_path, target=0.5)
    venue.limit_orders.clear()
    clock["ms"] = SEEN + 600_000
    session.process_decision(_check(tmp_path, clock["ms"]), clock["ms"])
    return session, venue


def path_merge_cancel_ack(tmp_path, clock):
    session, venue, *_ = _resting(tmp_path, clock)
    venue.limit_orders.clear()
    clock["ms"] += 300_000
    session.process_decision({**_check(tmp_path, clock["ms"], 1.0),
                              "decision_ts_ms": NOW + 2 * H4}, clock["ms"])
    session.on_order_canceled(venue.cancels[-1], clock["ms"])
    return session, venue


def path_retry_on_a_late_trade(tmp_path, clock):
    session, venue = path_decision(tmp_path, clock)
    session.on_tick(50000.0, clock["ms"] - 120_000, clock["ms"])
    return session, venue


def path_rejected_repost(tmp_path, clock):
    session, venue, *_ = _resting(tmp_path, clock)
    cid = venue.limit_orders.pop()["client_order_id"]
    venue.limit_orders.clear()
    clock["ms"] += 180_000
    session.on_order_rejected(cid, "POST_ONLY would cross", clock["ms"])
    return session, venue


def path_held_order_released(tmp_path, clock):
    session, venue, *_ = open_position(tmp_path, target=0.5)
    venue.limit_orders.clear()
    session.now_fn = lambda: clock["ms"]
    real = session.store.append

    def locked(kind, row):
        if kind == "orders" and clock["ms"] < NOW + H4 + 721_000:
            raise PermissionError("locked")
        real(kind, row)

    session.store.append = locked
    decide(session, tmp_path, NOW + H4, 0.8)
    clock["ms"] = NOW + H4 + 900_000
    session.flush_logs(clock["ms"])
    return session, venue


def path_restart(tmp_path, clock):
    session, venue, cfg, acc = _resting(tmp_path, clock)
    fresh_venue = Venue()
    fresh = session_module.PaperSession(cfg, acc, session.store, fresh_venue,
                                        now_fn=lambda: clock["ms"])
    fresh.start(clock["ms"])
    fresh.on_order_filled({**fresh_venue.market_orders.pop(0), "ts_ms": clock["ms"]}, clock["ms"])
    fresh.maintain(clock["ms"])
    return fresh, fresh_venue


def path_restart_while_merging(tmp_path, clock):
    session, venue, cfg, acc = _resting(tmp_path, clock)
    session.process_decision({**_check(tmp_path, clock["ms"], 1.0),
                              "decision_ts_ms": NOW + 2 * H4}, clock["ms"])
    fresh_venue = Venue()
    fresh = session_module.PaperSession(cfg, acc, session.store, fresh_venue,
                                        now_fn=lambda: clock["ms"])
    fresh.start(clock["ms"])
    fresh.on_order_filled({**fresh_venue.market_orders.pop(0), "ts_ms": clock["ms"]}, clock["ms"])
    return fresh, fresh_venue


def path_fill_after_the_timer(tmp_path, clock):
    session, venue, *_ = _resting(tmp_path, clock)
    order = venue.limit_orders.pop()
    venue.limit_orders.clear()
    clock["ms"] += 120_000
    session.maintain(clock["ms"])
    assert order["client_order_id"] in venue.cancels
    assert not _may_fill(session, order, clock["ms"] + 1000, 47000.0, clock["ms"] + 1000)
    return session, venue


def path_fill_on_the_returning_trade(tmp_path, clock):
    session, venue, *_ = _resting(tmp_path, clock)
    order = venue.limit_orders.pop()
    venue.limit_orders.clear()
    at = clock["ms"] + 180_000
    assert not _may_fill(session, order, at, 47000.0, at)
    return session, venue


def path_fill_on_a_late_trade(tmp_path, clock):
    session, venue, *_ = _resting(tmp_path, clock)
    order = venue.limit_orders.pop()
    venue.limit_orders.clear()
    now = clock["ms"] + 180_000
    assert not _may_fill(session, order, clock["ms"] + 1000, 47000.0, now)
    return session, venue


def _closing(tmp_path, clock, how):
    session, venue, *_ = open_position(tmp_path, target=0.5)
    venue.limit_orders.clear()
    session.now_fn = lambda: clock["ms"]
    clock["ms"] = SEEN + 2000
    how(session)
    assert session.state["closing"]["waiting"] == "waiting_for_data"
    return session, venue


def path_flatten_then_late_trade(tmp_path, clock):
    session, venue = _closing(tmp_path, clock,
                              lambda s: s.process_command("flatten", SEEN + 2000))
    clock["ms"] = SEEN + 180_000
    session.on_tick(50000.0, SEEN + 3000, clock["ms"], 9.0)
    session.maintain(clock["ms"] + 20_000)
    return session, venue


def path_loss_limit_then_silence(tmp_path, clock):
    session, venue = _closing(tmp_path, clock,
                              lambda s: s.on_tick(40000.0, SEEN + 2000, SEEN + 2000))
    for after in (11_000, 59_000, 61_000, 600_000):
        session.maintain(SEEN + 2000 + after)
    assert session.state["closing"]["waiting"] == "waiting_for_data"
    return session, venue


@pytest.mark.parametrize("path", [
    path_decision, path_merge_cancel_ack, path_retry_on_a_late_trade, path_rejected_repost,
    path_held_order_released, path_restart, path_restart_while_merging,
    path_fill_after_the_timer, path_fill_on_the_returning_trade, path_fill_on_a_late_trade,
    path_flatten_then_late_trade, path_loss_limit_then_silence,
], ids=lambda f: f.__name__[5:])
def test_stale_data_never_opens_increases_or_closes(tmp_path, path):
    session, venue = path(tmp_path, {"ms": SEEN})
    assert _increases(session, venue) == []
    assert venue.closes() == []


def test_a_reduction_that_lived_through_an_outage_is_posted_again_at_the_current_price(tmp_path):
    session, venue, *_ = open_position(tmp_path, target=0.8)
    decide(session, tmp_path, NOW + H4, 0.2)  # a resting sell at 50000
    order = venue.limit_orders[-1]
    at = NOW + H4 + 900_000
    session.on_tick(49000.0, at, at)
    assert venue.cancels == [order["client_order_id"]]
    session.on_order_canceled(order["client_order_id"], at)
    session.on_tick(49000.0, at + 100, at + 100)
    assert (venue.limit_orders[-1]["side"], venue.limit_orders[-1]["price"]) == ("SELL", 49000.0)


# ── clock and quote rules ────────────────────────────────────────────────

@pytest.mark.parametrize("skew,expected", [
    (0, (True, None)), (4_000, (True, None)), (-4_000, (True, None)),
    (8_000, (False, "clock_difference")), (-8_000, (False, "clock_difference")),
    (120_000, (False, "clock_difference")),
])
def test_a_clock_difference_of_up_to_5_seconds_is_tolerated(skew, expected):
    gate = MarketGate()
    gate.observe_trade(50000.0, 1.0, NOW, NOW + skew + 100)
    assert gate.status(NOW + skew + 200) == expected


def test_the_smallest_recent_delay_is_the_clock_difference():
    gate = MarketGate()
    gate.observe_trade(1.0, 1.0, NOW, NOW + 20_000)  # one late trade
    assert gate.status(NOW + 20_000) == (False, "clock_difference")
    gate.observe_trade(2.0, 1.0, NOW + 21_000, NOW + 21_200)
    assert (gate.status(NOW + 21_200), gate.offset()) == ((True, None), 200)


@pytest.mark.parametrize("age,used", [(9_000, True), (11_000, False)])
def test_a_quote_is_aged_by_exchange_time(age, used):
    gate = MarketGate()
    gate.observe_trade(50000.0, 1.0, NOW, NOW)
    gate.observe_quote(1.0, 2.0, NOW - age, NOW)
    assert gate.quote(NOW) == ((1.0, 2.0) if used else (None, None))


# ── log lines ────────────────────────────────────────────────────────────

def _lines(path):
    return [json.loads(x) for x in path.read_text().splitlines()]


def test_every_line_has_an_id_that_survives_a_restart(tmp_path):
    session, venue, cfg, acc = open_position(tmp_path)
    again = session_module.PaperSession(cfg, acc, PaperStateStore(session.store.paths), Venue())
    again.start(SEEN + 5000)
    paths = session.store.paths
    ids = [r["id"] for p in (paths.orders_path, paths.events_path, paths.fills_path,
                             paths.decisions_path) for r in _lines(p)]
    assert all(i.startswith("A-") for i in ids) and len(ids) == len(set(ids))


def test_readers_ignore_a_repeated_id(tmp_path):
    from backend_nautilus.hourly_flow.paper_records import read_records as page_records

    path = tmp_path / "x.jsonl"
    for row in ({"id": "A-1", "v": 1}, {"id": "A-1", "v": 1}, {"v": 2}, {"v": 2}):
        append_jsonl(path, row)
    for reader in (read_records, page_records):
        assert [r["v"] for r in reader(path)] == [1, 2, 2]


@pytest.mark.parametrize("tail,kept", [(b'{"v": 2, "half', [1, 3]), (b'{"v": 2}', [1, 2, 3])])
def test_a_partial_last_line_is_repaired(tmp_path, tail, kept):
    path = tmp_path / "x.jsonl"
    path.write_bytes(b'{"v": 1}\n' + tail)
    append_jsonl(path, {"v": 3})
    assert [r["v"] for r in _lines(path)] == kept
