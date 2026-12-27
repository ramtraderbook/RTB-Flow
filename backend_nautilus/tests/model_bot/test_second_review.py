"""Second verification: F1 to F7."""
from __future__ import annotations

import asyncio
import json

import pytest

from backend_nautilus.tests.model_bot.conftest import (
    make_session, valid_check, write_decision_source,
)
from backend_nautilus.tests.model_bot.node import run_node
from backend_nautilus.tests.model_bot.test_ops_fixes import _account, _build
from backend_nautilus.tests.model_bot.test_paper_status_api import NOW_MS, _make_service
from backend_nautilus.tests.model_bot.venue import (
    HOUR, NOW, Venue, decide, deliver, fill, iso, open_position,
)
from scripts import model_paper_supervisor as sup

H4 = 4 * HOUR
SEEN = NOW + 720_000
T = NOW + 1_000_000


def _rows(session, name):
    path = getattr(session.store.paths, f"{name}_path")
    return [json.loads(x) for x in path.read_text().splitlines()] if path.is_file() else []


# ── F1: freshness is judged against the current time ─────────────────────

def test_an_order_event_during_an_outage_cannot_post_an_increase(tmp_path):
    seen: dict = {}

    async def script(rig):
        await rig.decide(NOW, 0.2)
        await rig.trade(SEEN + 1000, 49970.0)  # holds 0.04
        await rig.decide(NOW + H4, 0.4)  # a second buy rests
        at = NOW + 2 * H4 + 720_000  # four hours without a trade
        write_decision_source(rig.source, decision_ts=iso(NOW + 2 * H4), generated_at=iso(at),
                              target_exposure=0.8, append_history=True)
        rig.clock["ms"] = at
        rig.strategy.poll_now()
        await asyncio.sleep(0.2)
        seen["order"] = rig.state["open_order"]
        seen["posted"] = rig.state["counters"]["orders_posted"]
        seen["skips"] = rig.state["counters"]["changes_skipped_safety"]
        seen["data"] = rig.state["data_safety"]["market_data_status"]
        await rig.trade(at + 1000, 47000.0)
        seen["position"] = rig.state["position_qty"]

    session, engine_qty = run_node(tmp_path, script, start_ms=NOW)
    assert (seen["order"], seen["posted"], seen["skips"], seen["data"]) == (None, 2, 1, "stale"), seen
    assert seen["position"] == pytest.approx(0.04) and engine_qty == pytest.approx(0.04)


def test_no_publication_price_is_taken_from_an_old_trade(tmp_path):
    session, venue, *_ = open_position(tmp_path)
    at = NOW + H4
    session.process_decision(valid_check(
        tmp_path / "live", at + 720_000, decision_ts=iso(at), generated_at=iso(at + 720_000),
        target_exposure=0.8, append_history=True), at + 720_000)
    assert _rows(session, "decisions")[-1]["publication_price"] is None


# ── F2: a short log lock is waited out; only its own pause is lifted ─────

def _locked(session, kind, clock, until):
    real = session.store.append

    def append(name, record):
        if name == kind and clock["ms"] < until:
            raise PermissionError("locked")
        real(name, record)

    session.store.append = append


def _ready(tmp_path):
    venue = Venue()
    session, venue, *_ = make_session(tmp_path, port=venue)
    clock = {"ms": NOW}
    session.now_fn = lambda: clock["ms"]
    delays: list[float] = []
    session.schedule = delays.append
    session.start(NOW)
    clock["ms"] = SEEN
    return session, venue, clock, delays


def _retry(session, clock, delays):
    """Run the scheduled retries the way the event loop would."""
    while delays:
        clock["ms"] += int(delays.pop(0) * 1000)
        session.flush_logs(clock["ms"])


def test_a_100_ms_log_lock_neither_pauses_nor_duplicates(tmp_path):
    session, venue, clock, delays = _ready(tmp_path)
    _locked(session, "orders", clock, SEEN + 100)
    decide(session, tmp_path, NOW, 0.5)
    assert venue.limit_orders == []  # nothing is sent that is not recorded
    _retry(session, clock, delays)
    assert (session.state["status"], len(venue.limit_orders)) == ("running", 1)
    intents = [r for r in _rows(session, "orders") if r["event"] == "intent"]
    assert len(intents) == 1


def test_a_10_second_log_lock_pauses_then_resumes_by_itself(tmp_path):
    session, venue, clock, delays = _ready(tmp_path)
    _locked(session, "orders", clock, SEEN + 10_000)
    decide(session, tmp_path, NOW, 0.5)
    for _ in range(4):
        clock["ms"] += 500
        session.maintain(clock["ms"])
    assert (session.state["status"], session.state["pause_reason"]) == ("paused", "log_write_failed")
    assert venue.limit_orders == []
    clock["ms"] = SEEN + 10_100
    session.maintain(clock["ms"])
    assert (session.state["status"], session.state["pause_reason"]) == ("running", None)
    session.on_tick(50000.0, clock["ms"], clock["ms"])
    assert len(venue.limit_orders) == 1
    assert [r["event"] for r in _rows(session, "orders")].count("intent") <= 2


def test_the_retries_add_up_to_about_a_second_and_a_half(tmp_path):
    session, venue, clock, delays = _ready(tmp_path)
    _locked(session, "orders", clock, SEEN + 60_000)
    decide(session, tmp_path, NOW, 0.5)
    waited = []
    while session.state["status"] == "running" and delays:
        waited.append(delays.pop(0))
        clock["ms"] += int(waited[-1] * 1000)
        session.flush_logs(clock["ms"])
    assert 1.4 <= sum(waited) <= 2.0 and len(waited) >= 3


@pytest.mark.parametrize("other", ["manual_pause", "position_mismatch"])
def test_a_pause_for_another_reason_is_not_lifted(tmp_path, other):
    session, venue, clock, delays = _ready(tmp_path)
    _locked(session, "orders", clock, SEEN + 10_000)
    decide(session, tmp_path, NOW, 0.5)
    clock["ms"] += 2000
    session.maintain(clock["ms"])
    assert session.state["pause_reason"] == "log_write_failed"
    if other == "manual_pause":
        session.process_command("pause", clock["ms"])
    else:
        session.check_engine_position(0.5, clock["ms"])
    clock["ms"] = SEEN + 11_000
    session.maintain(clock["ms"])
    assert (session.state["status"], session.state["pause_reason"]) == ("paused", other)


# ── F3: a flatten without data waits ─────────────────────────────────────

def test_flatten_during_an_outage_waits_for_a_trade(tmp_path):
    seen: dict = {}

    async def script(rig):
        await rig.decide(NOW, 0.2)
        await rig.trade(SEEN + 1000, 49970.0)
        await rig.trade(SEEN + 2000, 49975.0)
        at = SEEN + 30 * 60_000
        await rig.command("flatten", at)
        rig.clock["ms"] = at + 11_000
        rig.strategy.poll_now()
        await asyncio.sleep(0.2)
        seen.update(position=rig.state["position_qty"], status=rig.state["status"],
                    waiting=(rig.state["closing"] or {}).get("waiting"))
        await rig.trade(at + 12_000, 47000.0)
        rig.strategy.poll_now()
        await asyncio.sleep(0.2)

    session, engine_qty = run_node(tmp_path, script, start_ms=NOW)
    assert (seen["position"], seen["status"], seen["waiting"]) == (
        pytest.approx(0.04), "closing", "waiting_for_data"), seen
    last = [r for r in _rows(session, "fills") if r["event"] == "fill"][-1]
    assert last["side"] == "SELL" and 46960.0 <= last["price"] <= 47000.0
    assert (session.state["position_qty"], engine_qty) == (0.0, 0.0)


def test_the_10_seconds_of_a_flatten_start_at_the_first_trade_after_it(tmp_path):
    session, venue, *_ = open_position(tmp_path)
    session.process_command("flatten", T)
    session.on_tick(50000.0, T + 8000, T + 8000, 0.001)
    deliver(session, venue, T + 8000)
    session.advance_close(T + 17_000)
    deliver(session, venue, T + 17_000)
    assert session.state["position_qty"] > 0
    session.advance_close(T + 18_000)
    deliver(session, venue, T + 18_000)
    assert session.state["position_qty"] == 0.0


# ── F4, F5: the S10 verdict ──────────────────────────────────────────────

def test_an_unfilled_change_counts_once_however_long_it_stays_open(tmp_path):
    venue = Venue()
    session, venue, *_ = make_session(tmp_path, port=venue)
    session.funding_provider = lambda ts: 0.0
    session.start(NOW)
    target = 0.1
    for i in range(33):
        if i in (10, 20):
            target += 0.1
        decide(session, tmp_path, NOW + i * H4, round(target, 1))
        deliver(session, venue, NOW + i * H4 + 720_000)
        order = session.state["open_order"]
        # The first change fills after 6 decisions, the second after 5, the third at once.
        if order and i not in (0, 1, 2, 3, 4, 5, 10, 11, 12, 13, 14):
            fill(session, venue.limit_orders[-1], NOW + i * H4 + 721_000, rate=0.0002)
    counters = session.state["counters"]
    assert (counters["orders_merged"], counters["orders_filled"]) == (2, 3)


def test_a_decision_the_scorer_published_late_is_reported_apart(tmp_path):
    svc, app, _ = _make_service(tmp_path)
    _build(svc, tmp_path, missed=(15,))
    path = tmp_path / "source" / "history.jsonl"
    rows = [json.loads(x) for x in path.read_text().splitlines()]
    rows[15]["generated_at"] = iso(NOW_MS - (30 - 15) * H4 + 70 * 60_000)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    s10 = _account(app)["s10"]
    assert (s10["decisions_ok"], s10["decisions_source_late"]) == (True, 1), s10
    assert "decisions_source_late:1" in s10["reasons"]


def _set(store, **values):
    state = store.load()
    counters = values.pop("counters", {})
    state["counters"].update(counters)
    state.update(values)
    store.save(state)


def test_an_account_that_does_not_fill_fails_instead_of_waiting(tmp_path):
    svc, app, _ = _make_service(tmp_path)
    store = _build(svc, tmp_path, filled=0, held_hours=1)
    _set(store, counters={"orders_posted": 6, "orders_merged": 1})
    s10 = _account(app)["s10"]
    assert s10["verdict"] == "fail" and "fill_rate_below_half:0/1" in s10["reasons"], s10
    _set(store, counters={"orders_posted": 4})
    assert _account(app)["s10"]["verdict"] == "not_yet"


@pytest.mark.parametrize("hours,verdict", [(73, "fail"), (71, "not_yet")])
def test_72_hours_of_orders_without_a_fill_fails(tmp_path, hours, verdict):
    svc, app, _ = _make_service(tmp_path)
    store = _build(svc, tmp_path, count=12, filled=0, held_hours=1)
    _set(store, unfilled_since_ms=NOW_MS - hours * HOUR, counters={"orders_posted": 1})
    s10 = _account(app)["s10"]
    assert s10["verdict"] == verdict, s10
    assert ("no_fill_for_72h" in s10["reasons"]) == (verdict == "fail")


def test_the_time_without_a_fill_runs_from_the_first_order(tmp_path):
    venue = Venue()
    session, venue, *_ = make_session(tmp_path, port=venue)
    session.funding_provider = lambda ts: 0.0
    session.start(NOW)
    decide(session, tmp_path, NOW, 0.2)
    first = session.state["unfilled_since_ms"]
    decide(session, tmp_path, NOW + H4, 0.2)
    deliver(session, venue, NOW + H4 + 720_000)
    assert first == SEEN and session.state["unfilled_since_ms"] == first
    fill(session, venue.limit_orders[-1], NOW + H4 + 721_000, quantity=0.001, rate=0.0002)
    assert session.state["unfilled_since_ms"] is None


# ── F6: one skip line per blocked change ─────────────────────────────────

def test_a_blocked_change_is_logged_once_not_per_trade(tmp_path):
    venue = Venue()
    session, venue, *_ = make_session(tmp_path, port=venue)
    session.start(NOW)
    for i in range(50):  # trades arrive two minutes late: data stays unsafe
        at = SEEN + i * 1000
        session.on_tick(50000.0, at - 120_000, at)
        if i == 0:
            session.process_decision(valid_check(
                tmp_path / "live", at, decision_ts=iso(NOW), generated_at=iso(SEEN),
                target_exposure=0.5), at)
    skips = [r for r in _rows(session, "orders") if r["event"] == "skip"]
    assert (len(skips), session.state["counters"]["changes_skipped_safety"]) == (1, 1)
    session.on_tick(50000.0, SEEN + 60_000, SEEN + 60_000)
    assert len(venue.limit_orders) == 1


# ── F7: stop says when a worker was left ─────────────────────────────────

def test_stop_fails_when_a_worker_was_left_alone(tmp_path, capsys):
    from backend_nautilus.model_bot.state import FileLock

    lock = FileLock(tmp_path / "btc_multi_signal_v1" / "A" / "worker.lock")
    assert lock.acquire()
    try:
        assert sup.main(["stop", "--state-root", str(tmp_path)]) == 1
        captured = capsys.readouterr()
        assert "not killed" in captured.out + captured.err
        assert "stopped supervisor" not in captured.out
    finally:
        lock.release()
    assert sup.main(["stop", "--state-root", str(tmp_path)]) == 0


def test_the_log_retry_runs_on_the_node_event_loop_without_blocking_it(tmp_path):
    seen: dict = {}

    async def script(rig):
        await rig.decide(NOW, 0.2)  # rests
        session = rig.strategy.session
        rig.clock["ms"] = NOW + H4 + 720_000
        real, locked = session.store.append, {"on": True}

        def append(name, record):
            if name == "orders" and locked["on"]:
                raise PermissionError("locked")
            real(name, record)

        session.store.append = append
        session._log("orders", {"event": "probe"})
        locked["on"] = False  # released before the first 0.1 s retry, with no trade and no poll
        seen["queued"] = len(rig.state["log_backlog"])
        await asyncio.sleep(0.3)
        seen["left"] = len(rig.state["log_backlog"])
        seen["status"] = rig.state["status"]

    session, _ = run_node(tmp_path, script, start_ms=NOW)
    assert seen == {"queued": 1, "left": 0, "status": "running"}
    assert [r["event"] for r in _rows(session, "orders")].count("probe") == 1


def test_a_waiting_close_is_visible_in_the_status_api(tmp_path):
    svc, app, _ = _make_service(tmp_path)
    store = _build(svc, tmp_path)
    _set(store, status="closing", closing={"reason": "manual_flatten", "waiting": "waiting_for_data"})
    assert _account(app)["closing"]["waiting"] == "waiting_for_data"
