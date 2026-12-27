"""H3, H4, H5, M1, M6, M7."""
from __future__ import annotations

import json
import threading

import pytest

from backend_nautilus.tests.model_bot.venue import (
    HOUR, NOW, Venue, decide, deliver, fill, iso, open_position,
)
from backend_nautilus.tests.model_bot.conftest import make_session, valid_check

H4 = 4 * HOUR


def _fresh(tmp_path, account="A", **overrides):
    venue = Venue()
    session, venue, cfg, acc = make_session(tmp_path, account=account, port=venue, **overrides)
    session.funding_provider = lambda ts: 0.0
    session.start(NOW)
    return session, venue, cfg, acc


def test_resume_returns_to_the_unchanged_target_at_the_next_decision(tmp_path):
    session, venue, *_ = open_position(tmp_path)
    session.on_tick(42000.0, NOW + 800_000, NOW + 800_000)
    session.on_tick(42000.0, NOW + 801_000, NOW + 801_000, 9.0)
    deliver(session, venue, NOW + 801_000)
    assert session.state["status"] == "paused"
    session.process_command("resume", NOW + 802_000)
    decide(session, tmp_path, NOW + H4, 0.8, price=42000.0)
    assert (venue.limit_orders[-1]["side"], len(venue.limit_orders)) == ("BUY", 2)


def test_increase_blocked_by_stale_data_is_posted_when_trades_return(tmp_path):
    session, venue, *_ = _fresh(tmp_path)
    session.on_tick(50000.0, NOW, NOW)
    seen = NOW + 720_000  # no trade for 12 minutes
    session.process_decision(valid_check(tmp_path / "live", seen, decision_ts=iso(NOW),
                                         generated_at=iso(seen), target_exposure=0.5), seen)
    assert venue.limit_orders == []
    session.on_tick(50000.0, seen + 1000, seen + 1000)
    assert [(o["side"], o["quantity"]) for o in venue.limit_orders] == [("BUY", 0.1)]


def test_rejected_remainder_is_retried_on_a_later_trade(tmp_path):
    session, venue, *_ = _fresh(tmp_path)
    decide(session, tmp_path, NOW, 0.5)
    at = NOW + 721_000
    session.on_order_rejected(venue.limit_orders[0]["client_order_id"], "venue says no", at)
    session.on_tick(50000.0, at + 100, at + 100)
    assert len(venue.limit_orders) == 1  # not in a tight loop
    session.on_tick(50000.0, at + 6000, at + 6000)
    assert len(venue.limit_orders) == 2
    cids = [o["client_order_id"] for o in venue.limit_orders]
    assert len(set(cids)) == 2


def test_remainder_cancelled_for_a_stale_decision_returns_with_the_same_target(tmp_path):
    session, venue, *_ = _fresh(tmp_path)
    decide(session, tmp_path, NOW, 0.5)
    session.check_decision_age(NOW + H4 + HOUR + 1000)
    deliver(session, venue, NOW + H4 + HOUR + 1000)
    session.on_tick(50000.0, NOW + 6 * HOUR, NOW + 6 * HOUR)
    assert len(venue.limit_orders) == 1  # a stale decision is not retried
    decide(session, tmp_path, NOW + 8 * HOUR, 0.5)
    assert len(venue.limit_orders) == 2


def test_target_size_is_rounded_to_the_nearest_step():
    from backend_nautilus.model_bot.rules import target_signed_quantity

    assert target_signed_quantity(0.333, 3, 250.0, 50000.0) == pytest.approx(0.005)  # 0.004995
    assert target_signed_quantity(-0.0099, 1, 10000.0, 50000.0) == pytest.approx(-0.002)
    assert target_signed_quantity(0.0024, 1, 10000.0, 50000.0) == 0.0  # 0.00048
    assert target_signed_quantity(0.0026, 1, 10000.0, 50000.0) == pytest.approx(0.001)


@pytest.mark.parametrize("target,reason,size", [(0.02, "rounds_to_zero", 0.0),
                                                (0.05, "min_notional", 0.001)])
def test_skipped_targets_are_counted_with_their_reason(tmp_path, target, reason, size):
    session, venue, *_ = _fresh(tmp_path, account="B", accounts={"B": {
        "initial_capital": 250.0, "leverage": 3, "minimum_order_floor": False}})
    decide(session, tmp_path, NOW, target if reason == "rounds_to_zero" else 0.05, price=40000.0)
    counters = session.state["counters"]
    assert counters["changes_skipped_rounding" if reason == "rounds_to_zero"
                    else "changes_skipped_minimum"] == 1
    rows = [json.loads(x) for x in session.store.paths.orders_path.read_text().splitlines()]
    skip = [r for r in rows if r["event"] == "skip"][-1]
    assert (skip["reason"], skip["desired_qty"]) == (reason, pytest.approx(size))
    assert skip["target_exposure"] == pytest.approx(target)


# ── funding (M1) ─────────────────────────────────────────────────────────

SETTLE = NOW + 4 * HOUR  # 16:00 UTC


def test_funding_uses_the_position_held_at_settlement(tmp_path):
    session, venue, *_ = open_position(tmp_path, target=0.5)  # long 0.1
    session.funding_provider = lambda ts: (0.0001, 52000.0)
    session.state["funding"]["last_settlement_ts"] = NOW
    session.process_command("flatten", SETTLE + 1000)
    session.on_tick(50000.0, SETTLE + 2000, SETTLE + 2000, 9.0)
    deliver(session, venue, SETTLE + 2000)
    assert session.state["position_qty"] == 0.0
    session.process_funding(SETTLE + 3000)
    assert session.state["counters"]["funding_usdt"] == pytest.approx(0.1 * 52000.0 * 0.0001)


def test_funding_retries_with_backoff(tmp_path):
    session, *_ = open_position(tmp_path, target=0.5)
    calls = []
    session.funding_provider = lambda ts: calls.append(ts)
    session.state["funding"]["last_settlement_ts"] = NOW
    for offset in (1000, 3000, 30_000, 59_000):
        session.process_funding(SETTLE + offset)
    assert len(calls) == 1
    session.process_funding(SETTLE + 62_000)
    session.process_funding(SETTLE + 130_000)  # the second wait is longer
    assert len(calls) == 2


def test_a_slow_funding_request_does_not_block_the_loop(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    session, *_ = open_position(tmp_path, target=0.5)
    release = threading.Event()
    session.funding_provider = lambda ts: release.wait(30) and 0.0001
    session.fetch_pool = ThreadPoolExecutor(1)
    session.state["funding"]["last_settlement_ts"] = NOW
    done = threading.Event()
    worker = threading.Thread(target=lambda: (session.process_funding(SETTLE + 1000), done.set()))
    worker.start()
    returned = done.wait(2)
    release.set()
    worker.join(10)
    session.fetch_pool.shutdown()
    assert returned
    session.process_funding(SETTLE + 2000)
    assert session.state["counters"]["funding_count"] == 1


# ── quotes and logs ──────────────────────────────────────────────────────

def test_a_quote_older_than_10_seconds_does_not_price_the_order(tmp_path):
    session, venue, *_ = _fresh(tmp_path)
    session.on_quote(39999.0, 39999.1, NOW, NOW)
    decide(session, tmp_path, NOW, 0.5)
    assert venue.limit_orders[0]["price"] == 50000.0
    assert session.state["counters"]["orders_rejected"] == 0


def _break_log(session, kind, failures):
    real = session.store.append
    left = [failures]

    def append(name, record):
        if name == kind and left[0] > 0:
            left[0] -= 1
            raise OSError("disk full")
        real(name, record)

    session.store.append = append


def test_a_log_write_that_recovers_on_retry_changes_nothing(tmp_path):
    session, venue, *_ = _fresh(tmp_path)
    _break_log(session, "orders", 2)
    session.now_fn = lambda: NOW + 720_000
    decide(session, tmp_path, NOW, 0.5)
    session.flush_logs(NOW + 720_100)
    session.flush_logs(NOW + 720_300)
    assert (len(venue.limit_orders), session.state["status"]) == (1, "running")


def test_a_log_that_stays_broken_pauses_and_loses_nothing(tmp_path):
    session, venue, *_ = _fresh(tmp_path)
    _break_log(session, "orders", 1000)
    session.now_fn = lambda: NOW + 720_000
    decide(session, tmp_path, NOW, 0.5)
    session.flush_logs(NOW + 721_500)
    state = session.state
    assert (state["status"], state["pause_reason"]) == ("paused", "log_write_failed")
    assert venue.limit_orders == [] and state["open_order"] is None


def test_a_fill_is_booked_when_its_log_fails_and_written_later(tmp_path):
    session, venue, *_ = _fresh(tmp_path)
    decide(session, tmp_path, NOW, 0.5)
    _break_log(session, "fills", 3)
    session.now_fn = lambda: NOW + 721_000
    fill(session, venue.limit_orders[0], NOW + 721_000, rate=0.0002)
    assert session.state["position_qty"] == pytest.approx(0.1)
    assert session.state["open_order"] is None
    session.flush_logs(NOW + 721_100)
    session.flush_logs(NOW + 722_600)
    assert session.state["status"] == "paused"
    session.on_tick(50000.0, NOW + 725_000, NOW + 725_000)
    assert session.state["status"] == "running"
    session.process_command("flatten", NOW + 726_000)
    rows = [json.loads(x) for x in session.store.paths.fills_path.read_text().splitlines()]
    assert [r["quantity"] for r in rows if r["event"] == "fill"] == [0.1]
