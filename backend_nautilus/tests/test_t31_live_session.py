"""T31/S25/S26 — live session rules with the user stream down, deaf or lost."""
from __future__ import annotations

import logging

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8
from backend_nautilus.tests._t9_live_venue_double import B
from backend_nautilus.tests.test_t31_support import (
    make_t31_session,
    run_with_watch,
    silence_with_watch,
    watch_poll,
)

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _cash(v):
    return sum(
        (1 if o["S"] == "SELL" else -1) * q * px - q * px * .0005
        for _, _, o, q, px in v.trades
    )


def _booked(s):
    return sum(float(r.get("realized_pnl") or 0) for r in s.native_trade_history)


class _Log:
    def __init__(self):
        self.critical_messages = []
        self.info_messages = []
        self.warning_messages = []

    def critical(self, msg, *a):
        self.critical_messages.append(msg % a if a else str(msg))

    def info(self, msg, *a):
        self.info_messages.append(msg % a if a else str(msg))

    def warning(self, msg, *a):
        self.warning_messages.append(msg % a if a else str(msg))


@DIRS
def test_stream_down_refuses_new_entry_with_reason_and_snapshot(tmp_path, direction):
    s, v, watcher, fake = make_t31_session(tmp_path, direction, cool=10**7)
    fake.allow_connect = lambda: False
    fake.close_stream(reason="cut")
    watch_poll(v, watcher)
    assert not watcher.is_alive()
    status = watcher.status()
    assert status["state"] in ("down", "reopening")
    assert status["down_since_ms"] is not None
    for strategy in s._strategies.values():
        strategy.cooldown_seconds = 0
    s._last_signal_time.clear()
    D.enter(s, v, 1000)
    run_with_watch(s, v, watcher, 1000, 1300)
    assert v.req["entry"] == 0
    assert not v.entry_while_down
    refusals = s.evaluation_result_metadata().get("entries_refused_by_reason") or {}
    assert refusals.get("user_stream_down", 0) >= 1, refusals
    assert watcher.snapshot()["alive"] is False


@DIRS
def test_stops_and_protection_continue_while_stream_is_down(tmp_path, direction):
    s, v, watcher, fake = make_t31_session(tmp_path, direction, cool=10**7)
    # The first stop is refused, then the stream is cut while down; the retry
    # must still place the stop and a close must still go through.
    v.fail["stop"] = D.err(-1008, "overloaded")
    D.enter(s, v, 1000)
    run_with_watch(s, v, watcher, 1000, 1300)
    assert abs(v.pos) == pytest.approx(0.1)
    fake.allow_connect = lambda: False
    fake.close_stream(reason="cut")
    watch_poll(v, watcher)
    assert not watcher.is_alive()
    v.fail.pop("stop", None)
    silence_with_watch(s, v, watcher, 3_000)
    assert v.stops() + 1e-9 >= abs(v.pos), (v.pos, v.stops(), v.reqt)
    # An exit while the stream is down still goes to the venue and fills.
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, B + v.t)
    silence_with_watch(s, v, watcher, 6_000)
    assert abs(v.pos) <= 1e-9, (v.pos, v.stops(), v.closes(), v.reqt)


@DIRS
def test_stream_down_read_cadence_and_weight_when_exposed(tmp_path, direction):
    s, v, watcher, fake = make_t31_session(tmp_path, direction, cool=10**7)
    D.enter(s, v, 1000)
    run_with_watch(s, v, watcher, 1000, 1200)
    assert abs(v.pos) > 0
    fake.allow_connect = lambda: False
    fake.close_stream(reason="cut")
    watch_poll(v, watcher)
    assert not watcher.is_alive()
    reconciler = s._live_mass_status_reconciler
    reconciler._exposure_interval_ms = 60_000.0
    reconciler._interval_ms = 60_000.0
    before = v.position_queries
    # 4.5 s exposed and stream down: fast read every 1.5 s (about 3 reads).
    silence_with_watch(s, v, watcher, 4_500)
    reads = v.position_queries - before
    assert 2 <= reads <= 5, reads
    status = reconciler.status()
    assert status["stream_down_read_interval_s"] == 1.5
    assert status["stream_down_read_weight_per_min"] == pytest.approx(440.0)
    assert status["read_weight"] == 11.0


def test_down_critical_is_once_per_episode_and_recovery_is_one_line(tmp_path, caplog):
    caplog.set_level(logging.CRITICAL, logger="backend_nautilus.live.user_stream")
    caplog.set_level(logging.INFO, logger="backend_nautilus.live.user_stream")
    s, v, watcher, fake = make_t31_session(tmp_path, "LONG", cool=10**7)
    fake.allow_connect = lambda: False
    fake.close_stream(reason="cut")
    for _ in range(5):
        watch_poll(v, watcher)
        v.t += 100
    criticals = [
        r for r in caplog.records
        if r.levelno >= logging.CRITICAL and "down since" in r.getMessage()
    ]
    assert len(criticals) == 1, [r.getMessage() for r in criticals]
    fake.allow_connect = lambda: True
    for _ in range(20):
        watch_poll(v, watcher)
        v.t += 100
        if watcher.is_alive():
            break
    assert watcher.is_alive()
    infos = [
        r for r in caplog.records
        if r.levelno == logging.INFO and "alive again" in r.getMessage()
    ]
    assert len(infos) == 1, [r.getMessage() for r in infos]
    # A second episode emits a second CRITICAL.
    fake.allow_connect = lambda: False
    fake.close_stream(reason="cut again")
    watch_poll(v, watcher)
    v.t += 100
    watch_poll(v, watcher)
    criticals = [
        r for r in caplog.records
        if r.levelno >= logging.CRITICAL and "down since" in r.getMessage()
    ]
    assert len(criticals) == 2


@DIRS
def test_unanswered_entry_is_asked_by_rest_at_stated_time_not_next_read(tmp_path, direction):
    s, v, watcher, fake = make_t31_session(
        tmp_path, direction, cool=10**7, entry=[(5, 0.04), (30, 0.06)],
    )
    reconciler = s._live_mass_status_reconciler
    reconciler._exposure_interval_ms = 60_000.0
    reconciler._interval_ms = 60_000.0
    # Every user-stream report of the entry is lost (stream stays connected).
    entry_cids = set()
    original_new_order = v.new_order

    async def new_order(**k):
        entry_cids.add(k.get("new_client_order_id"))
        return await original_new_order(**k)

    v.new_order = new_order
    v.drop = lambda m: (
        m.get("o", {}).get("c") in entry_cids
        or m.get("o", {}).get("caid") in entry_cids
    )
    D.enter(s, v, 1000)
    # Run just past the stated 1.5 s answer timeout; the periodic read is at 60 s.
    run_with_watch(s, v, watcher, 1000, 3100)
    assert abs(v.pos) == pytest.approx(0.1)
    assert v.stops() + 1e-9 >= abs(v.pos), (v.pos, v.stops(), v.reqt)
    fills = [t for _tid, t, o, _q, _px in v.trades if o.get("c") in entry_cids]
    stop_times = [t for t, k, c in v.reqt if k == "stop"]
    assert fills and stop_times, (v.trades, v.reqt)
    longest_without_stop_ms = min(stop_times) - min(fills)
    assert longest_without_stop_ms <= 2_500, (
        longest_without_stop_ms, fills[:2], stop_times[:2], v.reqt,
    )
    assert reconciler.status()["entry_answer_timeout_s"] == 1.5


@DIRS
def test_shutdown_learns_lost_fok_fill_protects_and_closes(tmp_path, direction):
    s, v, watcher, fake = make_t31_session(
        tmp_path, direction, cool=10**7, eo="limit_fok", entry=[(5, 0.1)],
    )
    v.drop = lambda m: True
    reconciler = s._live_mass_status_reconciler
    saved_poll = reconciler.poll
    reconciler.poll = lambda *a, **k: None  # no periodic/watchdog read before Ctrl+C
    D.enter(s, v, 1000)
    # The venue filled long before Ctrl+C; no report ever reached the strategy.
    v.run_to(4900)
    v.pump()
    assert abs(v.pos) == pytest.approx(0.1)
    assert s._native_open_trade is None
    reconciler.poll = saved_poll
    s.stop()
    v.pump()
    log = _Log()
    # Drive the shutdown retries + REST resolution within the 9 s bound.
    silence_with_watch(s, v, watcher, 9_000)
    assert abs(v.pos) <= 1e-9, (v.pos, v.stops(), v.closes(), v.reqt)
    reason = runner._wait_for_shutdown_close_booking(s, log, wait_s=0.2)
    assert reason is None, (reason, v.pos, v.reqt, log.critical)
    assert _booked(s) == pytest.approx(_cash(v), abs=0.02)
    assert s._native_current_equity == pytest.approx(100_000.0 + _cash(v), abs=0.05)


@DIRS
def test_shutdown_cancels_a_live_entry_and_keeps_no_position(tmp_path, direction):
    s, v, watcher, fake = make_t31_session(
        tmp_path, direction, cool=10**7, eo="limit_fok",
        entry=[(999_999, 0.1)],
    )
    v.drop = lambda m: True
    reconciler = s._live_mass_status_reconciler
    saved_poll = reconciler.poll
    reconciler.poll = lambda *a, **k: None
    D.enter(s, v, 1000)
    v.run_to(4900)
    v.pump()
    assert abs(v.pos) <= 1e-9
    live_entries = [o for o in v.o.values() if not o.get("algo") and o["live"]]
    assert live_entries
    reconciler.poll = saved_poll
    s.stop()
    v.pump()
    silence_with_watch(s, v, watcher, 4_000)
    assert abs(v.pos) <= 1e-9
    assert not [o for o in v.o.values() if o["live"]], list(v.o.values())
    assert v.closes() == 0 and v.stops() == 0
    log = _Log()
    reason = runner._wait_for_shutdown_close_booking(s, log, wait_s=0.2)
    assert reason is None, (reason, v.reqt, log.critical)


@DIRS
def test_shutdown_truth_says_no_protective_stop_when_none_exists(tmp_path, direction):
    s, v, watcher, fake = make_t31_session(tmp_path, direction, cool=10**7)
    D.enter(s, v, 1000)
    run_with_watch(s, v, watcher, 1000, 1200)
    assert abs(v.pos) > 0
    # Venue stops are gone and the venue refuses both a new stop and the close.
    for o in v.o.values():
        if o.get("algo") and o["live"]:
            o["live"] = False
    v.fail["stop"] = D.err(-1008, "overloaded")
    v.fail["close"] = D.err(-1008, "overloaded")
    s.stop()
    v.pump()
    silence_with_watch(s, v, watcher, 10_000)
    assert abs(v.pos) > 0
    assert v.stops() == 0
    log = _Log()
    reason = runner._wait_for_shutdown_close_booking(s, log, wait_s=0.2)
    assert reason and "protective_stop_kept=false" in reason
    assert "scripts/flatten_venue.py" in reason
    assert any("NO protective stop" in m for m in log.critical_messages), log.critical
    assert not any("protective stop kept at venue" in m for m in log.critical_messages)
    truth = s._shutdown_truth_summary()
    assert truth["protective_stop_kept"] is False
    assert truth["venue_truth"]["protective_stop_kept"] is False


@DIRS
def test_shutdown_truth_says_protective_stop_kept_when_it_is_there(tmp_path, direction):
    s, v, watcher, fake = make_t31_session(tmp_path, direction, cool=10**7)
    D.enter(s, v, 1000)
    run_with_watch(s, v, watcher, 1000, 1200)
    assert abs(v.pos) > 0
    v.fail["close"] = D.err(-1008, "overloaded")
    s.stop()
    v.pump()
    silence_with_watch(s, v, watcher, 10_000)
    assert abs(v.pos) > 0
    assert v.stops() + 1e-9 >= abs(v.pos)
    log = _Log()
    reason = runner._wait_for_shutdown_close_booking(s, log, wait_s=0.2)
    assert reason and "protective_stop_kept=true" in reason
    assert truth_or_false(s) is True
    assert any("protective stop kept at venue" in m for m in log.critical_messages)
    assert not any("NO protective stop" in m for m in log.critical_messages)


def truth_or_false(s):
    return s._shutdown_truth_summary()["protective_stop_kept"]


def _bar_close_session(tmp_path, direction, monkeypatch, **kwargs):
    from backend_nautilus.tests import test_intrabar_partial_entries as H

    build = H._build
    monkeypatch.setattr(
        H, "_build", lambda *a, **k: build(*a, **{**k, "mode": "bar_close"}),
    )
    s, v, watcher, fake = make_t31_session(
        tmp_path, direction, cool=10**7, eo="market", **kwargs,
    )
    assert not s._live_intrabar_protection_active()
    return s, v, watcher, fake


@DIRS
def test_bar_close_reads_the_venue_only_while_the_stream_is_down(
    tmp_path, direction, monkeypatch,
):
    s, v, watcher, fake = _bar_close_session(tmp_path, direction, monkeypatch)
    D.tick(s, v, 1_000, 50_000.0)  # before the price is published: no entry
    run_with_watch(s, v, watcher, 1_000, 70_000, 50_000.0, dt=500)
    assert v.position_queries == 0
    fake.allow_connect = lambda: False
    fake.close_stream(reason="cut")
    watch_poll(v, watcher)
    s._bridge._adapter.set("ohlcv_close", 50_000.0)
    s._evaluate(float(B + v.t))
    v.pump()
    assert v.req["entry"] == 0
    refusals = s.evaluation_result_metadata()["entries_refused_by_reason"]
    assert refusals == {"user_stream_down": 1}


@DIRS
def test_bar_close_entry_with_every_report_lost_is_learned_by_rest(
    tmp_path, direction, monkeypatch,
):
    s, v, watcher, fake = _bar_close_session(
        tmp_path, direction, monkeypatch, entry=[(5, 0.1)],
    )
    D.tick(s, v, 1_000, 50_000.0)
    v.drop = lambda m: True
    s._bridge._adapter.set("ohlcv_close", 50_000.0)
    s._evaluate(float(B + v.t))
    v.run_to(v.t + 30)
    v.pump()
    assert v.req["entry"] == 1
    run_with_watch(s, v, watcher, v.t, 6_000, 50_000.0, dt=50)
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos)
    assert abs(v.pos) == pytest.approx(0.1)


@DIRS
def test_late_entry_slice_after_stop_is_closed_and_booked(tmp_path, direction):
    s, v, watcher, fake = make_t31_session(
        tmp_path, direction, cool=10**7, entry=[(5, 0.06), (2500, 0.04)],
    )
    D.enter(s, v, 1_000)
    run_with_watch(s, v, watcher, 1_000, 2_000, 50_000.0)
    fake.allow_connect = lambda: False
    fake.close_stream(reason="cut")
    watch_poll(v, watcher)
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, B + v.t)
    silence_with_watch(s, v, watcher, 700)
    s.stop()
    v.pump()
    silence_with_watch(s, v, watcher, 9_000)
    assert abs(v.pos) <= 1e-9, (v.pos, v.reqt)
    assert not [o for o in v.o.values() if o["live"]]
    assert _booked(s) == pytest.approx(_cash(v), abs=0.02)


def test_shutdown_message_does_not_claim_a_stop_state_it_never_read():
    from types import SimpleNamespace

    log = _Log()
    strategy = SimpleNamespace(
        _shutdown_close_needs_booking=lambda: True,
        reconcile_shutdown_close_from_cache=lambda: False,
    )
    reason = runner._wait_for_shutdown_close_booking(strategy, log, wait_s=0.0)
    assert "protective_stop_kept=unverified" in reason
    message = log.critical_messages[0]
    assert "NOT VERIFIED" in message and "scripts/flatten_venue.py" in message
    assert "NO protective stop" not in message
    assert "protective stop kept at venue" not in message
