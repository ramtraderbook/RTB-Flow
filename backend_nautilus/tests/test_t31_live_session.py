"""T31/S25/S26 — live session rules with the user stream down, deaf or lost."""
from __future__ import annotations

import logging

import pytest
from nautilus_trader.model.identifiers import ClientOrderId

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


# ── S26 for bar_close: an entry without answer at shutdown ────────────────

BRACKETS = pytest.mark.parametrize("brackets", [True, False])


def _bar_close_unanswered(
    tmp_path, direction, monkeypatch, *, brackets, resting=False, maker=False,
):
    s, v, watcher, fake = _bar_close_session(
        tmp_path, direction, monkeypatch,
        entry=[(999_999 if resting else 5, 0.1)],
    )
    s._native_bracket_exits = brackets  # the double arms them by default
    if maker:
        from backend_nautilus.signals.models import ExecutionConfig

        for strategy in s._strategies.values():
            strategy.execution = ExecutionConfig(
                entry_order="limit", entry_offset_bps=1.0,
                entry_timeout_seconds=600,
            )
    D.tick(s, v, 1_000, 50_000.0)
    v.drop = lambda m: True
    s._bridge._adapter.set("ohlcv_close", 50_000.0)
    s._evaluate(float(B + v.t))
    v.pump()  # the submit task starts before venue time moves
    v.run_to(v.t + 40)
    v.pump()
    assert v.req["entry"] + v.req["target"] >= 1, v.reqt
    assert s._native_open_trade is None
    return s, v


def _stop_and_wait(s, v, ms=8_000):
    n = len(v.reqt)
    s.stop()
    v.pump()
    _idle(v, ms)
    log = _Log()
    reason = runner._wait_for_shutdown_close_booking(s, log, wait_s=0.05)
    return reason, log, [k for _t, k, _c in v.reqt[n:]]


def _idle(v, ms):
    end = v.t + ms
    while v.t < end:
        v.run_to(v.t + 50)
        v.pump()


@DIRS
@BRACKETS
def test_bar_close_shutdown_entry_filled_with_reports_lost_is_closed(
    tmp_path, direction, brackets, monkeypatch,
):
    s, v = _bar_close_unanswered(tmp_path, direction, monkeypatch, brackets=brackets)
    assert abs(v.pos) == pytest.approx(0.1)
    reason, log, kinds = _stop_and_wait(s, v)
    assert v.pos == 0 and not [o for o in v.o.values() if o["live"]], v.reqt
    assert reason is None, (reason, v.reqt)
    assert kinds.count("close") == 1
    if brackets:
        assert kinds.index("stop") < kinds.index("close"), kinds
    else:
        assert "stop" not in kinds, kinds
    assert _booked(s) == pytest.approx(_cash(v), abs=0.02)
    assert s._native_current_equity == pytest.approx(100_000.0 + _cash(v), abs=0.05)
    assert s._current_position is None


@DIRS
@BRACKETS
@pytest.mark.parametrize("maker", [False, True])
def test_bar_close_shutdown_entry_still_resting_is_cancelled(
    tmp_path, direction, brackets, maker, monkeypatch,
):
    s, v = _bar_close_unanswered(
        tmp_path, direction, monkeypatch, brackets=brackets,
        resting=True, maker=maker,
    )
    assert v.pos == 0
    reason, log, kinds = _stop_and_wait(s, v, 4_000)
    assert v.pos == 0 and not [o for o in v.o.values() if o["live"]], v.reqt
    assert reason is None, (reason, v.reqt)
    assert "close" not in kinds and "stop" not in kinds, kinds
    assert not s.native_trade_history and s._current_position is None


@DIRS
@BRACKETS
def test_bar_close_shutdown_close_refused_says_what_protects(
    tmp_path, direction, brackets, monkeypatch,
):
    s, v = _bar_close_unanswered(tmp_path, direction, monkeypatch, brackets=brackets)
    v.fail["close"] = lambda c: D.err(-1008, "x")
    reason, log, kinds = _stop_and_wait(s, v, 11_000)
    assert abs(v.pos) == pytest.approx(0.1)
    assert reason and "remaining_quantity=0.100" in reason
    message = " ".join(log.critical_messages)
    assert "scripts/flatten_venue.py" in message
    if brackets:
        assert v.stops() + 1e-9 >= abs(v.pos)
        assert "protective_stop_kept=true" in reason
    else:
        assert v.stops() == 0
        assert "protective_stop_kept=false" in reason
        assert "NO protective stop" in message
        assert "this lane places no stop order" in message


@DIRS
def test_bar_close_shutdown_entry_fill_is_still_on_its_way(
    tmp_path, direction, monkeypatch,
):
    s, v, watcher, fake = _bar_close_session(
        tmp_path, direction, monkeypatch, entry=[(400, 0.1)],
    )
    D.tick(s, v, 1_000, 50_000.0)
    s._bridge._adapter.set("ohlcv_close", 50_000.0)
    s._evaluate(float(B + v.t))
    reason, log, kinds = _stop_and_wait(s, v)
    assert v.pos == 0 and not [o for o in v.o.values() if o["live"]], v.reqt
    assert reason is None, (reason, v.reqt)
    assert _booked(s) == pytest.approx(_cash(v), abs=0.02)


@DIRS
@BRACKETS
@pytest.mark.parametrize("state", ["flat", "open"])
def test_bar_close_normal_shutdown_sends_what_it_sent_before(
    tmp_path, direction, brackets, state, monkeypatch,
):
    s, v, watcher, fake = _bar_close_session(
        tmp_path, direction, monkeypatch, entry=[(5, 0.1)],
    )
    s._native_bracket_exits = brackets  # the double arms them by default
    D.tick(s, v, 1_000, 50_000.0)
    if state == "open":
        s._bridge._adapter.set("ohlcv_close", 50_000.0)
        s._evaluate(float(B + v.t))
        _idle(v, 2_000)
        assert abs(v.pos) == pytest.approx(0.1)
    queries = v.position_queries
    reason, log, kinds = _stop_and_wait(s, v)
    # RULE 1: LIMIT targets leave before the close; the working stop stays
    # until the position is proved flat and is cancelled after it.
    if brackets:
        expected = ["cancel", "cancel", "close", "cancel_stop"]
    else:
        expected = ["close"]
    assert kinds == (expected if state == "open" else []), kinds
    assert v.pos == 0 and not [o for o in v.o.values() if o["live"]]
    assert [(r["status"], r["exit_reason"]) for r in s.native_trade_history] == (
        [("CLOSED", "end_of_data_force_close")] if state == "open" else []
    )
    assert v.position_queries >= queries  # evidence-based shutdown may read


@DIRS
def test_entries_are_held_while_market_streams_are_not_subscribed(tmp_path, direction):
    from types import SimpleNamespace

    s, v, watcher, fake = make_t31_session(tmp_path, direction, cool=10**7)
    s._live_market_resubscribers = (
        SimpleNamespace(hold_reason=lambda: "market_stream_resubscribing"),
    )
    D.enter(s, v, 1000)
    run_with_watch(s, v, watcher, 1000, 1300)
    assert v.req["entry"] == 0
    refusals = s.evaluation_result_metadata()["entries_refused_by_reason"]
    assert refusals.get("market_stream_resubscribing", 0) >= 1, refusals


# ── -1007 on a submit: the venue may have executed the order ──────────────

def _unknown(c):
    return D.err(-1007, "Timeout waiting for response from backend server.")


@DIRS
@pytest.mark.parametrize("lane", ["intrabar", "bar_close"])
@pytest.mark.parametrize("reports", ["delivered", "lost"])
def test_entry_answered_1007_is_found_protected_and_booked(
    tmp_path, direction, lane, reports, monkeypatch,
):
    if lane == "intrabar":
        s, v, watcher, fake = make_t31_session(
            tmp_path, direction, cool=10**7, entry=[(5, 0.1)],
        )
    else:
        s, v, watcher, fake = _bar_close_session(
            tmp_path, direction, monkeypatch, entry=[(5, 0.1)],
        )
    reconciler = s._live_mass_status_reconciler
    reconciler._exposure_interval_ms = reconciler._interval_ms = 60_000.0
    v.fail["entry:after"] = _unknown
    if reports == "lost":
        v.drop = lambda m: m.get("o", {}).get("c", "").endswith("-1")
    D.tick(s, v, 1_000, 50_000.0)
    if lane == "intrabar":
        D.enter(s, v, 1_010)
    else:
        s._bridge._adapter.set("ohlcv_close", 50_000.0)
        s._evaluate(float(B + v.t))
    run_with_watch(s, v, watcher, v.t, 6_000, 50_000.0, dt=50)
    assert abs(v.pos) == pytest.approx(0.1)
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos)
    assert v.stops() + 1e-9 >= abs(v.pos), v.reqt
    fill = v.trades[0][1]
    assert next(t for t, k, _ in v.reqt if k == "stop") - fill <= 2_500
    assert v.req["entry"] == 1
    assert [r["status"] for r in s.native_trade_history] == ["OPEN"]


@DIRS
def test_stop_answered_1007_and_never_placed_is_replaced(tmp_path, direction):
    s, v, watcher, fake = make_t31_session(tmp_path, direction, cool=10**7)
    refused = []

    def once(c):
        if refused:
            return None
        refused.append(c)
        return _unknown(c)

    v.fail["stop"] = once  # -1007 and the venue has no such order
    D.enter(s, v, 1_000)
    _, naked = run_with_watch(s, v, watcher, 1_000, 8_000, 50_000.0, dt=50)
    assert refused and v.stops() + 1e-9 >= abs(v.pos) > 0, v.reqt
    assert naked <= 3_000, (naked, v.reqt)


@DIRS
@pytest.mark.parametrize("lane", ["intrabar", "bar_close"])
def test_entry_answered_1007_and_never_placed_ends_rejected(
    tmp_path, direction, lane, monkeypatch,
):
    if lane == "intrabar":
        s, v, watcher, fake = make_t31_session(tmp_path, direction, cool=10**7)
    else:
        s, v, watcher, fake = _bar_close_session(tmp_path, direction, monkeypatch)
    v.fail["entry"] = _unknown
    D.tick(s, v, 1_000, 50_000.0)
    if lane == "intrabar":
        D.enter(s, v, 1_010)
    else:
        s._bridge._adapter.set("ohlcv_close", 50_000.0)
        s._evaluate(float(B + v.t))
    # Inside the recvWindow the venue can still accept the submit.
    reconciler = s._live_mass_status_reconciler
    run_with_watch(s, v, watcher, v.t, 4_500, 50_000.0, dt=50)
    assert [o.status.name for o in v.cache.orders()] == ["SUBMITTED"]
    assert len(reconciler.status()["unanswered_entries"]) == 1
    assert reconciler.entry_hold_reason() == "entry_outcome_unresolved"
    run_with_watch(s, v, watcher, v.t, 20_000, 50_000.0, dt=50)
    assert v.pos == 0 and v.req["entry"] == 1
    # CANCELED, not REJECTED: a fill proved later can still be applied.
    assert [o.status.name for o in v.cache.orders()] == ["CANCELED"]
    assert reconciler.status()["unanswered_entries"] == []
    assert s._current_position is None and not s.native_trade_history


@DIRS
def test_fill_of_a_reduce_only_order_is_not_booked_on_a_position_already_gone(
    tmp_path, direction,
):
    s, v, watcher, fake = make_t31_session(tmp_path, direction, cool=10**7)
    D.enter(s, v, 1_000)
    run_with_watch(s, v, watcher, 1_000, 1_500, 50_000.0)
    stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
    v.drop = lambda m: True
    v.price(50_000.0 - v_sign(direction) * 300.0)  # the stop fills, unreported
    for _ in range(20):
        v.run_to(v.t + 10)
        v.pump()
    assert v.pos == 0
    rec = s._live_mass_status_reconciler
    order = v.cache.order(ClientOrderId(stop["c"]))
    rec._cache_net = lambda: 0.0  # a position repair has already booked it

    async def apply():
        report, _ = await rec._single_order_report(stop["c"], order, float(B + v.t))
        return await rec._apply_order_report(stop["c"], order, report, float(B + v.t))

    task = v.loop.create_task(apply())
    for _ in range(40):
        v.run_to(v.t + 10)
        v.pump()
    assert task.result() is False
    assert v.cache.order(ClientOrderId(stop["c"])).filled_qty.as_double() == 0.0


def v_sign(direction):
    return 1 if direction == "LONG" else -1


@DIRS
@pytest.mark.parametrize("lane", ["intrabar", "bar_close"])
def test_second_ctrl_c_and_next_start_with_an_unanswered_entry(
    tmp_path, direction, lane, monkeypatch,
):
    import logging
    import threading
    import time as _time

    if lane == "intrabar":
        s, v, watcher, fake = make_t31_session(
            tmp_path, direction, cool=10**7, eo="limit_fok", entry=[(5, 0.1)],
        )
        v.drop = lambda m: True
        s._live_mass_status_reconciler.poll = lambda *a, **k: None
        D.enter(s, v, 1_000)
    else:
        s, v = _bar_close_unanswered(tmp_path, direction, monkeypatch, brackets=False)

    async def silent(*a, **k):
        raise TimeoutError("venue not answering")

    for name in ("query_order", "query_algo_order", "query_futures_position_risk"):
        setattr(v, name, silent)
    s.stop()
    v.pump()

    # Second Ctrl+C: the node is stopped once and the bounded wait is skipped.
    stops = []
    node = type("Node", (), {})()
    node.stop = lambda: stops.append(1)
    node.kernel = type("K", (), {})()
    node.kernel.loop = type("L", (), {})()
    node.kernel.loop.call_soon_threadsafe = lambda fn: fn()
    requested = threading.Event()
    handler = runner._build_signal_handler(node, requested, logging.getLogger("t31"))
    runner._SHUTDOWN_FORCE.clear()
    try:
        handler(2, None)
        handler(2, None)
        started = _time.monotonic()
        log = _Log()
        reason = runner._wait_for_shutdown_close_booking(s, log, wait_s=30.0)
        assert _time.monotonic() - started < 1.0
    finally:
        runner._SHUTDOWN_FORCE.clear()
    assert stops == [1]
    assert reason and "shutdown_close_not_booked" in reason
    assert "NOT VERIFIED" in " ".join(log.critical_messages)

    # main() saves the open position, or the unconfirmed marker while an exit
    # is pending; one of the two must be there for it never to save "flat".
    if s._current_position is not None:
        position = runner._serialize_open_position(s._current_position)
    else:
        assert s._pending_native_exit is not None
        position = {"unconfirmed_exit": True, "exit_reason": "end_of_data_force_close"}
    state_file = tmp_path / "state.json"
    runner._save_state(
        str(state_file), "bd", s._native_current_equity, position,
        result_incomplete_reason=reason,
    )
    monkeypatch.undo()  # the next start builds its own, intrabar, strategy
    state = runner._read_crash_recovery_state_mainnet(
        str(state_file), str(tmp_path / "snapshot.json"), 100_000.0,
    )
    assert state["position"] is not None
    for reconcile, refusal in (
        (runner._reconcile_testnet_state, runner.TestnetReconciliationRefusedError),
        (runner._reconcile_real_state, runner.RealReconciliationRefusedError),
    ):
        fresh, _ = R8._make(tmp_path / refusal.__name__, direction, cool=10**7)
        with pytest.raises(refusal):
            reconcile(fresh, state, portfolio_position=None)
