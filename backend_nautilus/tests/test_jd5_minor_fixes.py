"""T50: minor Judgment Day 5 round-1 findings (B-002, B-003, A-005, A-006, A-007)."""
from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from backend_nautilus.signals.execution_config import ExecutionConfig
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_t47_algo_finished_terminal as T
from backend_nautilus.tests import test_verifier_round8 as R8

DIRS = pytest.mark.parametrize("direction", ["LONG"])


def _session(tmp_path, monkeypatch, direction="LONG", entry=None):
    s, v, ledger = T._session(
        tmp_path, direction, monkeypatch,
        entry=entry or [(5, 0.002)], mode="bar_close",
    )
    s.__dict__["_live_mass_status_reconciler"]._exposure_interval_ms = 5_000.0
    v.lat = v.ack = 125
    for spec in s._strategies.values():
        spec.execution = ExecutionConfig()
    return s, v, ledger


def _open(s, v):
    T._open(s, v)
    R8._run(s, v, v.t + 1_000, v.px)


def _live_stops(v):
    return [o for o in v.o.values() if o.get("algo") and o["live"] and not o.get("oid")]


def _wait_for(s, v, until_ms, cond):
    while v.t < until_ms:
        D.run(s, v, v.t, v.t + 10, None, 10)
        if cond():
            return True
    return False


def _advance(v, until_ms):
    while v.t < until_ms:
        v.run_to(min(until_ms, v.t + 10))
        v.pump()


def _protected_after(s, v, old_cid):
    return abs(v.pos) < 1e-9 or any(
        o["c"] != old_cid and o["q"] - o["z"] + 1e-9 >= abs(v.pos)
        for o in _live_stops(v)
    )


# ── B-002: an "open" answer must not drop the pending terminal proof ────────
@DIRS
def test_b002_open_answer_keeps_pending_and_asks_again(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        _open(s, v)
        stop = _live_stops(v)[0]
        orig = v.query_algo_order
        stale = {"n": 0}

        async def lagging(algo_id=None, client_algo_id=None, **k):
            rep = await orig(algo_id=algo_id, client_algo_id=client_algo_id, **k)
            if client_algo_id == stop["c"] and stale["n"] < 1:
                stale["n"] += 1
                import msgspec
                from nautilus_trader.adapters.binance.futures.schemas.account import (
                    BinanceFuturesAlgoOrder,
                )
                d = msgspec.to_builtins(rep)
                d["algoStatus"] = "NEW"
                return msgspec.convert(d, BinanceFuturesAlgoOrder)
            return rep

        v.query_algo_order = lagging
        t0 = v.t
        stop["live"] = False
        v.algo(stop, "CANCELED")
        _advance(v, t0 + 6_000)
        assert _protected_after(s, v, stop["c"]), (
            "stop was not placed again after an open answer",
            v.reqt, dict(s._terminal_proofs),
        )
        assert stop["c"] not in s._terminal_proofs
        assert stale["n"] == 1
        assert any(r[1] == "stop" for r in v.reqt if r[0] >= t0), v.reqt
    finally:
        ledger.close()


@DIRS
def test_b002_older_inflight_lookup_does_not_prove_terminal(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        _open(s, v)
        stop = _live_stops(v)[0]
        rec = s._live_mass_status_reconciler
        orig = v.query_algo_order
        calls = []
        release = {"fut": None}

        async def delayed_first(algo_id=None, client_algo_id=None, **k):
            calls.append(v.t)
            if len(calls) == 1:
                fut = v.loop.create_future()
                release["fut"] = fut
                v.at(250, lambda: fut.set_result(None) if not fut.done() else None)
                await fut
                import msgspec
                from nautilus_trader.adapters.binance.futures.schemas.account import (
                    BinanceFuturesAlgoOrder,
                )
                d = msgspec.to_builtins(
                    await orig(algo_id=algo_id, client_algo_id=client_algo_id, **k)
                )
                d["algoStatus"] = "NEW"  # left before the end notice
                return msgspec.convert(d, BinanceFuturesAlgoOrder)
            return await orig(algo_id=algo_id, client_algo_id=client_algo_id, **k)

        v.query_algo_order = delayed_first
        # A lookup is already in flight before the venue end notice arrives.
        rec.query_entry_now(stop["c"], callback=lambda *a: None)
        _advance(v, v.t + 20)
        assert calls, "initial lookup did not leave"
        t0 = v.t
        stop["live"] = False
        v.algo(stop, "CANCELED")
        _advance(v, t0 + 1_200)
        assert _protected_after(s, v, stop["c"]), (
            "older in-flight answer satisfied the proof", v.reqt,
            calls, dict(s._terminal_proofs),
        )
        assert stop["c"] not in s._terminal_proofs
    finally:
        ledger.close()


# ── B-003: timers never run the strategy on a LiveClock timer thread ────────
def test_b003_terminal_proof_timer_runs_on_loop_thread_with_real_live_clock():
    from nautilus_trader.common.component import LiveClock

    class Probe:
        _shutdown_loop_for_tasks = YAMLSignalStrategy._shutdown_loop_for_tasks
        _arm_terminal_proof_timer = YAMLSignalStrategy._arm_terminal_proof_timer
        _cancel_terminal_proof_timer = YAMLSignalStrategy._cancel_terminal_proof_timer
        _on_terminal_proof_timer = YAMLSignalStrategy._on_terminal_proof_timer

        def __init__(self, clock):
            self.clock = clock
            self.threads = []
            self._terminal_proofs = {"x": ("canceled", None, 0.0)}

        def _run_terminal_proof_timer(self):
            self.threads.append(threading.get_ident())

    async def go():
        loop_thread = threading.get_ident()
        clock = LiveClock()
        probe = Probe(clock)
        probe._arm_terminal_proof_timer()
        assert probe.__dict__.get("_live_silence_loop") is asyncio.get_running_loop()
        await asyncio.sleep(0.25)
        probe._cancel_terminal_proof_timer()
        await asyncio.sleep(0.05)
        assert probe.threads, "timer never fired"
        assert set(probe.threads) == {loop_thread}, probe.threads

    asyncio.run(go())


def test_b003_terminal_proof_timer_without_loop_skips_tick():
    class Probe:
        _shutdown_loop_for_tasks = YAMLSignalStrategy._shutdown_loop_for_tasks
        _on_terminal_proof_timer = YAMLSignalStrategy._on_terminal_proof_timer

        def __init__(self):
            self.ran = []

        def _run_terminal_proof_timer(self):
            self.ran.append(threading.get_ident())

    probe = Probe()
    probe._on_terminal_proof_timer()
    assert probe.ran == []


def test_b003_shutdown_retry_timer_without_loop_skips_tick():
    class Probe:
        _on_live_shutdown_close_retry_timer = (
            YAMLSignalStrategy._on_live_shutdown_close_retry_timer
        )

        def __init__(self):
            self.ran = []

        def _run_live_shutdown_close_retry_scheduled(self):
            self.ran.append(threading.get_ident())

    probe = Probe()
    probe._on_live_shutdown_close_retry_timer()
    assert probe.ran == []


# ── A-005: the scheduled second read after an estimated close takes place ───
def test_a005_scheduled_retry_read_runs_while_flat_and_healthy(
    tmp_path, monkeypatch,
):
    from backend_nautilus.tests import test_t48_bar_close_shutdown_estimate as T48
    from backend_nautilus.tests._t9_live_venue_double import B

    s, v, ledger = T48._session(tmp_path, monkeypatch, "LONG", [(5, 0.002)])
    try:
        rec = s._live_mass_status_reconciler
        # State left by a bar_close close with an estimated commission: the
        # episode waits for its bounded second read, flat and with a healthy
        # stream, and that read is already due.
        s.__dict__["_bar_close_trade_waiting"] = True
        rec._read_requested = False
        rec._fast_confirmation_due = False
        rec._final_absence_cids.clear()
        rec._pending_difference = None
        rec._last_attempt_ms = 0.0
        rec._last_result = "unchanged"
        now = float(B + v.t + 1_000)
        rec._next_due_ms = now - 1.0
        before = int(rec.status()["count"])
        rec.poll(now, exposed=False)
        T48._advance_clock(v, 1_000)
        assert int(rec.status()["count"]) > before, (
            "scheduled retry read was skipped while flat and healthy",
            rec.status(),
        )
    finally:
        ledger.close()


# ── A-006: a depth gap marks the boundaries after the last good diff ────────
def test_a006_mismatched_predecessor_poisons_due_boundaries_before_emit():
    from backend_nautilus.data.catalog_helpers import make_instrument
    from backend_nautilus.live.live_l2_feed import LiveL2BookReconstructor

    r = LiveL2BookReconstructor(make_instrument().id)
    r.apply_snapshot(last_update_id=100, bids={100.0: 1.0}, asks={101.0: 1.0})
    first = r.process_diff_grid(
        first_update_id=101, final_update_id=101, prev_final_update_id=100,
        ts_ms=1050, bids=[(100.0, 1.2)], asks=[],
    )
    assert first == []
    # A diff whose predecessor does not match arrives after 3 grid boundaries.
    broken = r.process_diff_grid(
        first_update_id=200, final_update_id=201, prev_final_update_id=150,
        ts_ms=1350, bids=[(100.0, 2.0)], asks=[],
    )
    assert [int(s.ts_event // 1_000_000) for s in broken] == [1100, 1200, 1300]
    assert all(s.gap for s in broken), [s.gap for s in broken]
    assert not any(s.reseed for s in broken)
    assert r.synced is False


# ── A-007: _trade_lite_state drops records of closed orders ──────────────────
def test_a007_trade_lite_state_removed_when_order_closed(tmp_path, monkeypatch):
    from backend_nautilus.tests import test_t45_bar_close_lost_fill as T45

    s, v, watcher, fake = T45._bar_close(
        tmp_path, monkeypatch, entry=[(999_999, 0.1)],
    )
    for spec in s._strategies.values():
        spec.execution = ExecutionConfig(
            entry_order="limit", entry_offset_bps=1.0,
            entry_timeout_seconds=120,
        )
    T45._wire_dropped_trade_lite(s, watcher)
    T45._open_maker(s, v)
    T45._run(s, v, watcher, 300)
    entry = next(o for o in v.o.values() if not o["r"])
    cid = entry["c"]
    T45._run(s, v, watcher, 10)  # no-op keeps the helper rhythm explicit
    v.ws(T45._trade_lite(entry, 0.1, 501, t_ms=int(v.t)), dt=1)
    T45._run(s, v, watcher, 300)
    rec = s._live_mass_status_reconciler
    assert cid in rec._trade_lite_state, rec._trade_lite_state
    # The venue order closes; no further TRADE_LITE frame arrives.
    v.end(entry, "CANCELED")
    T45._run(s, v, watcher, 400)
    assert cid not in rec._trade_lite_state, rec._trade_lite_state
