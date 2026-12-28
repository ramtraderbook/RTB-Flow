"""Daily-loss ledger against the S24 results and the T37 loop rule."""
from __future__ import annotations

import inspect
import logging
import threading
import time

import pytest

from backend_nautilus.live import daily_loss_ledger as dll
from backend_nautilus.live.execution_gate import ExecutionGate
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_t22_live as T22
from backend_nautilus.tests import test_verifier_round8 as R8
from scripts import run_live_nautilus as runner

START = 100_000.0
DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _open_ledger(path):
    return dll.DailyLossLedger(path, lane="testnet", account="acct")


def _attach(s, ledger):
    gate = ExecutionGate(
        enabled=True, dry_run=False, max_position_usdt=100_000.0,
        max_daily_loss_usdt=50_000.0, session_start_equity=START,
        daily_loss_ledger=ledger,
    )
    s._config.execution_gate = gate
    return gate


def _total(ledger):
    return sum(d["realized_pnl_usdt"] for d in ledger.snapshot()["days"].values())


def _assert_booked_once(s, ledger, path):
    moved = s._native_current_equity - START
    rows = sum(float(r.get("realized_pnl") or 0) for r in s.native_trade_history)
    assert moved != 0.0
    assert rows == pytest.approx(moved, abs=1e-6)
    assert _total(ledger) == pytest.approx(moved, abs=1e-6)
    ledger.close()
    again = _open_ledger(path)
    assert _total(again) == pytest.approx(moved, abs=1e-6)
    again.close()


def _session(tmp_path, direction, **k):
    s, v = R8._make(tmp_path / "s", direction, **k)
    path = tmp_path / "ledger.json"
    ledger = _open_ledger(path)
    _attach(s, ledger)
    return s, v, ledger, path


@DIRS
def test_normal_close_is_booked_once(tmp_path, direction):
    s, v, ledger, path = _session(tmp_path, direction)
    D.enter(s, v)
    R8._run(s, v, 16_500)
    R8._run(s, v, 45_000, 50_000.0 - v.sign * 300.0)
    assert v.pos == 0
    _assert_booked_once(s, ledger, path)


@DIRS
def test_tp1_then_stop_is_booked_once(tmp_path, direction):
    s, v, ledger, path = _session(tmp_path, direction)
    D.enter(s, v)
    R8._run(s, v, 16_500)
    first = min(R8._targets(v), key=lambda o: v.sign * float(o["p"]))
    v.price(float(first["p"]) + v.sign * 1.0)  # only TP1 is crossed
    R8._run(s, v, 40_000)
    R8._run(s, v, 80_000, 50_000.0 - v.sign * 300.0)
    assert v.pos == 0 and len(s.native_trade_history) >= 2
    _assert_booked_once(s, ledger, path)


@DIRS
def test_lost_reports_corrected_later_are_booked_once(tmp_path, direction):
    s, v, ledger, path = _session(
        tmp_path, direction, cool=10**7, eo="market", entry=[(5, .1)], lat=20, ack=20,
    )
    rec = s._live_mass_status_reconciler
    rec._exposure_interval_ms = 100_000.0
    stop_cids = set()
    real_algo = v.algo

    def capture_algo(o, X, dt=1):
        if o.get("algo"):
            stop_cids.add(o["c"])
        return real_algo(o, X, dt)

    v.algo = capture_algo
    v.drop = lambda m: (
        m.get("o", {}).get("c") in stop_cids
        or m.get("o", {}).get("caid") in stop_cids
    )
    D.tick(s, v, 1_000, 50_000.0)
    D.tick(s, v, 1_010, 50_000.0)
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_001.0)
    R8._run(s, v, 3_000, 50_000.0)
    px = 50_000.0 - v.sign * 300.0
    v.price(px)
    R8._run(s, v, 4_500, px)
    rec._last_attempt_ms = 0.0
    rec._next_due_ms = 0.0
    R8._run(s, v, v.t + 500, px)
    last = [0]

    def checks(t):
        if v.t >= 7_000 and v.t - last[0] >= 1_000:
            last[0] = v.t
            v.loop.create_task(v.ee._check_inflight_orders())
            for _ in range(10):
                v.pump()

    D.run(s, v, v.t, 15_000, px, 50, checks)
    for _ in range(2):
        rec.request_read()
        R8._run(s, v, v.t + 3_000, px)
    assert v.pos == 0 and s.live_episode_status()["incomplete"] is None
    _assert_booked_once(s, ledger, path)


@DIRS
def test_hand_touched_episode_is_booked_once(tmp_path, direction):
    s, v, ledger, path = _session(tmp_path, direction)
    D.enter(s, v)
    R8._run(s, v, 16_500)
    v.px = 50_000.0 - v.sign * 8.0
    T22._hand(v, "SELL" if v.sign > 0 else "BUY", .15, "web_rev")
    R8._run(s, v, v.t + 4_000, v.px)
    assert v.pos == 0
    assert any(r.get("intervened") for r in s.native_trade_history)
    _assert_booked_once(s, ledger, path)


@DIRS
def test_shutdown_close_is_booked_once(tmp_path, direction):
    s, v, ledger, path = _session(tmp_path, direction)
    D.enter(s, v)
    R8._run(s, v, 16_500)
    s.stop()
    v.pump()
    for _ in range(200):
        v.run_to(v.t + 50)
        v.pump()
    assert runner._wait_for_shutdown_close_booking(
        s, logging.getLogger("t"), wait_s=0.5,
    ) is None
    assert v.pos == 0
    _assert_booked_once(s, ledger, path)


@DIRS
def test_late_shutdown_fills_booked_from_cache_reach_the_ledger(
    tmp_path, direction, monkeypatch,
):
    s, v, ledger, path = _session(tmp_path, direction)
    buy, sell = ("BUY", "SELL") if direction == "LONG" else ("SELL", "BUY")
    ts = time.time_ns() // 1_000_000
    fills = [
        {"cid": "E", "order_id": "1", "side": buy, "qty": .1, "price": 50_000.0,
         "commission": 2.0, "ts": ts, "is_entry": True},
        {"cid": "X", "order_id": "2", "side": sell, "qty": .1, "price": 49_000.0,
         "commission": 2.0, "ts": ts + 1, "is_entry": False},
    ]
    monkeypatch.setattr(
        type(s), "_native_session_booked_fills", lambda self: fills, raising=False,
    )
    assert s._book_late_shutdown_fills_from_cache() is True
    assert not s._book_late_shutdown_fills_from_cache()
    _assert_booked_once(s, ledger, path)


# ── T37: no disk wait on the loop, no new budget after a death ──────────────


def _block_disk(monkeypatch):
    gate_open = threading.Event()
    real = dll.os.replace

    def blocked(a, b):
        gate_open.wait(10)
        real(a, b)

    monkeypatch.setattr(dll.os, "replace", blocked)
    return gate_open


def test_booking_and_trip_do_not_wait_for_a_blocked_disk(tmp_path, monkeypatch):
    path = tmp_path / "l.json"
    ledger = _open_ledger(path)
    ledger.begin_session()
    release = _block_disk(monkeypatch)
    began = time.monotonic()
    ledger.record_realized(-5.0, time.time_ns())
    ledger.record_realized(-2.0, time.time_ns())
    ledger.mark_tripped(time.time_ns())
    assert time.monotonic() - began < 0.3
    assert ledger.used_loss(ledger.utc_day_for_ts(None)) == 7.0
    release.set()
    ledger.close()
    again = _open_ledger(path)
    assert _total(again) == -7.0
    assert again.tripped_on(again.utc_day_for_ts(None))
    assert again.unresolved_result_day is None
    again.close()


def test_background_write_failure_latches_entries(tmp_path, monkeypatch):
    ledger = _open_ledger(tmp_path / "l.json")
    ledger.begin_session()
    real = dll.os.replace
    monkeypatch.setattr(
        dll.os, "replace", lambda a, b: (_ for _ in ()).throw(OSError("full")),
    )
    gate = _attach(type("S", (), {"_config": type("C", (), {})()})(), ledger)
    gate.record_realized_result(-1.0, time.time_ns())
    for _ in range(100):
        if ledger.write_failed:
            break
        time.sleep(0.02)
    assert not gate.allow_entry(
        symbol=next(iter(gate.allowed_symbols)), notional_usdt=10.0,
        leverage=1, current_equity=START,
    )
    assert gate.last_block_reason == "daily_loss_ledger_write_failed"
    monkeypatch.setattr(dll.os, "replace", real)
    ledger.close()


def _die(ledger):
    """Process death: no close, the OS frees the lock."""
    ledger._lock.release()


def test_death_before_the_write_refuses_until_declared(tmp_path, monkeypatch):
    monkeypatch.setenv("RTB_DAILY_LOSS_LEDGER_DIR", str(tmp_path))
    log = logging.getLogger("t")
    open_ = runner._open_daily_loss_ledger
    ledger = open_("testnet", "acct", log)
    ledger.begin_session()
    release = _block_disk(monkeypatch)
    ledger.record_realized(-5.0, time.time_ns())
    _die(ledger)
    on_disk = ledger.path.read_text(encoding="utf-8")
    assert "-5.0" not in on_disk
    release.set()
    ledger._stop_writer()
    ledger.path.write_text(on_disk, encoding="utf-8")
    for _ in range(2):
        with pytest.raises(SystemExit) as refused:
            open_("testnet", "acct", log)
        assert refused.value.code == 2
    declared = open_("testnet", "acct", log, declared_result_usdt=-5.0)
    runner._apply_declared_daily_result(declared, -5.0, log)
    declared.begin_session()
    declared.close()
    after = open_("testnet", "acct", log)
    day = after.utc_day_for_ts(None)
    assert after.used_loss(day) == 5.0
    after.close()


def test_death_mark_carries_the_day_the_session_died(tmp_path):
    now = [time.time() - 3 * 86400]
    path = tmp_path / "l.json"

    def at():
        return dll.DailyLossLedger(path, lane="testnet", account="a", now_fn=lambda: now[0])

    first = at()
    first.begin_session()
    died_day = first.utc_day_for_ts(None)
    _die(first)
    first._stop_writer()
    now[0] += 86400
    second = at()
    assert second.unresolved_result_day == died_day
    assert second.unresolved_result_day < second.utc_day_for_ts(None)
    second.close()
    now[0] += 86400
    third = at()
    assert third.unresolved_result_day == died_day
    third.close()


def test_a_close_that_is_not_clean_keeps_the_mark(tmp_path):
    path = tmp_path / "l.json"
    ledger = _open_ledger(path)
    ledger.begin_session()
    ledger.close(clean=False)
    again = _open_ledger(path)
    assert again.unresolved_result_day == again.utc_day_for_ts(None)
    again.close()


def test_runner_marks_before_the_run_and_closes_after_the_shutdown_booking():
    source = inspect.getsource(runner.main)
    begin = source.index("_daily_loss_ledger.begin_session()")
    run = source.index("\n        node.run()")
    booked = source.index("shutdown_incomplete_reason = _wait_for_shutdown_close_booking")
    closed = source.index("_daily_loss_ledger.close(clean=")
    assert begin < run < booked < closed


def test_final_snapshot_reads_orders_when_the_loop_has_stopped():
    import asyncio

    loop = asyncio.new_event_loop()
    seen = []
    pub = type("P", (), {})()
    pub._node = type("N", (), {"kernel": type("K", (), {"loop": loop})()})()
    pub._capture_open_orders_on_loop = lambda: seen.append(True)
    pub._open_orders_lock = threading.Lock()
    pub._open_orders_refresh_pending = False
    runner._PublisherThread._refresh_open_orders(pub)
    loop.close()
    assert seen == [True]


def test_the_persisted_limit_uses_the_single_threshold_rule(tmp_path):
    ledger = _open_ledger(tmp_path / "l.json")
    ledger.record_realized(-0.7, time.time_ns())
    ledger.record_realized(-0.1, time.time_ns())  # float sum is just under 0.8
    for entry_path in (True, False):
        gate = ExecutionGate(
            enabled=True, dry_run=False, max_position_usdt=1_000.0,
            max_daily_loss_usdt=0.8, session_start_equity=START,
            daily_loss_ledger=ledger,
        )
        if entry_path:
            assert not gate.allow_entry(
                symbol=next(iter(gate.allowed_symbols)), notional_usdt=10.0,
                leverage=1, current_equity=START,
            )
            assert gate.last_block_reason == "kill_switch_triggered"
        else:
            assert gate.check_daily_loss_and_maybe_trip(START)
    ledger.close()
