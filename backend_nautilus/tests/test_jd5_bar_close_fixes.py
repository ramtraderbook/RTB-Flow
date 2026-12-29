"""JD-A-001..004: bar_close stop terminal proof, doubtful stop, shutdown, -2022."""
from __future__ import annotations

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.signals.execution_config import ExecutionConfig
from backend_nautilus.signals.exit_manager import ExitSignal
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8
from backend_nautilus.tests import test_t47_algo_finished_terminal as T
from backend_nautilus.tests._t9_live_venue_double import B

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _session(tmp_path, monkeypatch, direction, entry=None, *, maker=False):
    s, v, ledger = T._session(
        tmp_path, direction, monkeypatch,
        entry=entry or [(5, 0.004)], mode="bar_close",
    )
    s.__dict__["_live_mass_status_reconciler"]._exposure_interval_ms = 5_000.0
    v.lat = v.ack = 125
    for spec in s._strategies.values():
        if not maker:
            spec.execution = ExecutionConfig()
    return s, v, ledger


def _live_stops(v):
    return [o for o in v.o.values() if o.get("algo") and o["live"] and not o.get("oid")]


def _partial_fire(v, stop, part):
    stop["oid"] = next(v.oid)
    v.algo(stop, "TRIGGERING", 1)
    v.algo(stop, "TRIGGERED", 2)
    v.otu(stop, "NEW", "NEW", dt=3)
    v.at(4, lambda: v.fill(stop, part))
    v.at(6, lambda: v.end(stop, "EXPIRED"))
    v.at(8, lambda: v.algo(stop, "FINISHED"))


# ── JD-A-001: partial stop fill + expired remainder must close the rest ──
@DIRS
def test_jd_a_001_partial_stop_expired_closes_remainder(
    tmp_path, monkeypatch, direction, caplog,
):
    s, v, ledger = _session(
        tmp_path, monkeypatch, direction, entry=[(5, 0.1)],
    )
    try:
        T._open(s, v)
        R8._run(s, v, v.t + 1_000, v.px)
        assert abs(v.pos) == pytest.approx(0.1)
        stop = _live_stops(v)[0]
        t0 = v.t
        v.px = float(stop["sp"]) - v.sign * 50.0
        _partial_fire(v, stop, 0.06)
        naked = cur = 0
        while v.t < t0 + 20_000:
            D.run(s, v, v.t, v.t + 10, None, 10)
            if abs(v.pos) > 1e-9 and v.stops() + v.closes() + 1e-9 < abs(v.pos):
                cur += 10
                naked = max(naked, cur)
            else:
                cur = 0
        closes = [r for r in v.reqt if r[1] == "close" and r[0] >= t0]
        assert abs(v.pos) <= 1e-9, (v.pos, v.reqt)
        assert closes, (v.pos, v.reqt)
        assert naked <= 500, naked
        assert s._pending_native_exit is None
        assert not _live_stops(v)
    finally:
        ledger.close()


# ── JD-A-002: doubtful stop must never stack a second full-size stop ──
@DIRS
def test_jd_a_002_unknown_stop_never_stacks_two_working_stops(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(
        tmp_path, monkeypatch, direction, entry=[(5, 0.004)],
    )
    first = []

    def lost(cid):
        if not first:
            first.append(str(cid))
            return D.err(-1007, "unknown")
        return None

    v.fail["stop:after"] = lost
    v.drop = lambda m: bool(first) and (
        m.get("o", {}).get("c", m.get("o", {}).get("caid")) == first[0]
    )
    orig_query_algo = v.query_algo_order

    async def query_algo(**k):
        cid = k.get("client_algo_id") or k.get("algo_id")
        if first and str(cid) == first[0]:
            raise D.err(-1008, "busy")
        return await orig_query_algo(**k)

    v.query_algo_order = query_algo
    try:
        T._open(s, v)
        assert first
        max_stops = cur = 0
        t0 = v.t
        while v.t < t0 + 12_000:
            D.run(s, v, v.t, v.t + 10, 50_000.0, 10)
            live = sum(
                1 for o in v.o.values()
                if o.get("algo") and o["live"] and not o.get("oid")
            )
            cur = live
            max_stops = max(max_stops, cur)
        assert max_stops <= 1, (max_stops, v.reqt)
        assert abs(v.pos) <= 1e-9 or v.stops() + 1e-9 >= abs(v.pos), (
            v.pos, v.stops(), v.reqt,
        )
        assert s._pending_native_exit is None or abs(v.pos) <= 1e-9
    finally:
        ledger.close()


# ── JD-A-003: shutdown keeps stop and retries refused/partial close ──
@DIRS
@pytest.mark.parametrize("kind", ["refused_once", "partial", "refused_always"])
def test_jd_a_003_shutdown_close_retry_keeps_protection(
    tmp_path, monkeypatch, direction, kind,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        T._open(s, v)
        R8._run(s, v, v.t + 1_000, v.px)
        assert abs(v.pos) == pytest.approx(0.004)
        assert len(_live_stops(v)) == 1
        stopped = []

        if kind == "refused_once":
            def close_once(cid):
                if stopped:
                    return None
                stopped.append(str(cid))
                return D.err(-2022, "ReduceOnly Order is rejected.")
            v.fail["close"] = close_once
        elif kind == "refused_always":
            v.fail["close"] = lambda cid: D.err(-2022, "ReduceOnly Order is rejected.")
        else:
            v.close_plan = [(3, 0.002)]

        t0 = v.t
        s.on_stop()
        s.stop()
        while v.t < t0 + (11_000 if kind == "refused_always" else 6_000):
            D.run(s, v, v.t, v.t + 10, None, 10)
        reason = runner._wait_for_shutdown_close_booking(s, wait_s=0.0)
        closes = [r for r in v.reqt if r[1] == "close" and r[0] >= t0]
        if kind == "refused_once":
            assert abs(v.pos) <= 1e-9, (v.pos, v.reqt, reason)
            assert len(closes) >= 2, closes
            assert reason is None, reason
            assert not _live_stops(v)
        elif kind == "refused_always":
            assert abs(v.pos) > 1e-9, (v.pos, v.reqt)
            assert v.stops() + 1e-9 >= abs(v.pos), (v.pos, v.stops(), v.reqt)
            assert reason and "protective_stop_kept=true" in reason, reason
        else:
            # The partial close alone leaves exposure; the shutdown retry must
            # close the remainder (or keep its stop until it does).
            assert abs(v.pos) <= 1e-9 or v.stops() + 1e-9 >= abs(v.pos), (
                v.pos, v.stops(), v.reqt, reason,
            )
            assert len(closes) >= 2, (closes, v.reqt)
            assert reason is None, reason
    finally:
        ledger.close()


# ── JD-A-004: answered -2022 retries have a ceiling; cancel blockers ──
@DIRS
def test_jd_a_004_2022_forever_hits_ceiling_critical_wedged(
    tmp_path, monkeypatch, direction, caplog,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        T._open(s, v)
        R8._run(s, v, v.t + 1_000, v.px)
        v.fail["close"] = lambda cid: D.err(-2022, "ReduceOnly Order is rejected.")
        t0 = v.t
        s._submit_native_exit(ExitSignal("max_hold_time", v.px), v.px, B + v.t)
        v.pump()
        while v.t < t0 + 30_000:
            D.run(s, v, v.t, v.t + 10, None, 10)
        closes = [r for r in v.reqt if r[1] == "close" and r[0] >= t0]
        crit = [r for r in caplog.records if r.levelname == "CRITICAL"]
        assert len(closes) <= 10, closes
        assert s._native_exit_rejection_count > s._MAX_EXIT_REJECTION_RETRIES
        assert s.is_exit_wedged()
        assert crit
    finally:
        ledger.close()


@DIRS
def test_jd_a_004_2022_stop_kept_working_at_ceiling(
    tmp_path, monkeypatch, direction, caplog,
):
    s, v, ledger = _session(tmp_path, monkeypatch, direction)
    try:
        T._open(s, v)
        R8._run(s, v, v.t + 1_000, v.px)
        t0 = v.t

        def blocked_by_stop(cid):
            if _live_stops(v):
                return D.err(-2022, "ReduceOnly Order is rejected.")
            return None

        v.fail["close"] = blocked_by_stop
        s._submit_native_exit(ExitSignal("max_hold_time", v.px), v.px, B + v.t)
        v.pump()
        max_stops = 0
        while v.t < t0 + 30_000 and v.pos:
            D.run(s, v, v.t, v.t + 10, None, 10)
            max_stops = max(max_stops, len(_live_stops(v)))
        assert abs(v.pos) > 1e-9, (v.pos, v.reqt)
        assert max_stops == 1, (max_stops, v.reqt)
        assert len(_live_stops(v)) == 1, (v.pos, v.reqt)
        assert v.stops() + 1e-9 >= abs(v.pos), (v.pos, v.stops(), v.reqt)
        assert s._native_exit_rejection_count > s._MAX_EXIT_REJECTION_RETRIES
        assert s.is_exit_wedged()
        assert not any(r[1] == "cancel_stop" for r in v.reqt if r[0] >= t0)
        assert [r for r in caplog.records if r.levelname == "CRITICAL"]
    finally:
        ledger.close()
