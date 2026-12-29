"""T48: run11 (-2011 stop resize / -2022 close) waits for the venue answer."""
from __future__ import annotations

import pytest

from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_t47_algo_finished_terminal as T
from backend_nautilus.tests import test_verifier_round8 as R8
from backend_nautilus.tests._t9_live_venue_double import B

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _session(tmp_path, monkeypatch, direction, entry, *, maker=False):
    s, v, ledger = T._session(
        tmp_path, direction, monkeypatch, entry=entry, mode="bar_close",
    )
    s.__dict__["_live_mass_status_reconciler"]._exposure_interval_ms = 5_000.0
    s._config.maker_stop_requires_replace = maker
    for spec in s._strategies.values():
        spec.cooldown_seconds = 0
    return s, v, ledger


def _entries(v):
    return sum(1 for r in v.reqt if r[1] == "entry")


def _closes_since(v, t0):
    return [r for r in v.reqt if r[0] >= t0 and r[1] == "close"]


def _next_signal_trades(s, v):
    s._bridge._adapter.set("ohlcv_close", v.px)
    s._evaluate(float(B + v.t + 1_000))
    v.pump()
    R8._run(s, v, v.t + 2_000, v.px)


def test_exit_wedged_clears_after_repair_and_next_signal_trades(
    tmp_path, monkeypatch,
):
    s, v, ledger = _session(tmp_path, monkeypatch, "LONG", [(5, 0.002)])
    rec = s.__dict__["_live_mass_status_reconciler"]
    try:
        T._open(s, v)
        R8._run(s, v, v.t + 500, v.px)
        stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
        v.drop = lambda m: (
            m.get("e") == "ORDER_TRADE_UPDATE"
            and m["o"].get("c") == stop["c"]
        )
        stop["oid"] = next(v.oid)
        v.px = v.px - v.sign * 300.0
        v.fill(stop, 0.002)
        assert v.pos == 0
        # Run11 state at the moment the tool saw exit_wedged.
        s._native_exit_rejection_count = s._MAX_EXIT_REJECTION_RETRIES + 1
        s._pending_native_exit = {
            "reason": "stop_resize_cancel_rejected", "close_pct": 100.0,
            "source": "maker",
        }
        assert s.is_exit_wedged()
        rec.request_read()
        R8._run(s, v, v.t + 3_000, v.px)
        assert not s.is_exit_wedged()
        assert s._native_exit_rejection_count == 0
        assert s._pending_native_exit is None
        assert s._current_position is None
        assert rec.entry_hold_reason() is None
        before = _entries(v)
        _next_signal_trades(s, v)
        assert _entries(v) > before
    finally:
        ledger.close()


@DIRS
def test_run11_stop_resize_and_close_wait_for_venue(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(
        tmp_path, monkeypatch, direction, [(5, 0.004)], maker=True,
    )
    rec = s.__dict__["_live_mass_status_reconciler"]
    try:
        T._open(s, v)
        R8._run(s, v, v.t + 500, v.px)
        stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
        target = next(
            o for o in v.o.values()
            if o.get("k") == "LIMIT" and o.get("r") and o.get("live")
        )
        stop["oid"] = next(v.oid)

        async def cancel_unknown(**_):
            if stop.get("live"):
                # Run11: by the time the resize cancel reaches the venue the
                # stop already fired for the remaining size (venue flat).
                stop["q"] = abs(v.pos)
                v.px = v.px - v.sign * 300.0
                v.fill(stop, abs(v.pos))
            raise D.err(-2011, "Unknown order sent.")

        v.cancel_algo_order = cancel_unknown
        v.drop = lambda m: (
            m.get("e") == "ORDER_TRADE_UPDATE"
            and m["o"].get("c") == stop["c"]
        )
        t0 = v.t
        qty_t = float(target["q"]) - float(target["z"])
        v.px = v.px + v.sign * 500.0
        v.fill(target, qty_t)  # target fills; the bot books it now
        while v.t < t0 + 5_000:
            D.run(s, v, v.t, v.t + 50, v.px, 50)
            if (
                s._current_position is None
                and abs(float(s.portfolio.net_position(s._instrument_id))) <= 1e-9
            ):
                break
        R8._run(s, v, v.t + 1_000, v.px)
        assert _closes_since(v, t0) == [], v.reqt
        assert not s.is_exit_wedged()
        assert s._pending_native_exit is None
        assert s._current_position is None
        assert abs(float(s.portfolio.net_position(s._instrument_id))) <= 1e-9
        assert rec.entry_hold_reason() is None
        before = _entries(v)
        _next_signal_trades(s, v)
        assert _entries(v) > before
    finally:
        ledger.close()


@DIRS
def test_real_position_after_2022_waits_for_answer_then_closes(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(
        tmp_path, monkeypatch, direction, [(5, 0.002)],
    )
    try:
        T._open(s, v)
        R8._run(s, v, v.t + 500, v.px)
        rejected_at = []

        def once_2022(_cid):
            if rejected_at:
                return None
            rejected_at.append(v.t)
            return D.err(-2022, "ReduceOnly Order is rejected.")

        v.fail["close"] = once_2022
        read_done = []
        orig_pos = v.query_futures_position_risk

        async def delayed_pos(**k):
            fut = v.loop.create_future()
            v.at(300, lambda: fut.set_result(None))
            await fut
            rows = await orig_pos(**k)
            read_done.append(v.t)
            return rows

        v.query_futures_position_risk = delayed_pos
        t0 = v.t
        s._submit_native_exit(
            __import__("backend_nautilus.signals.exit_manager",
                       fromlist=["ExitSignal"]).ExitSignal("max_hold_time", v.px),
            v.px, B + v.t,
        )
        v.pump()
        R8._run(s, v, v.t + 3_000, v.px)
        closes = _closes_since(v, t0)
        assert rejected_at, v.reqt
        assert read_done, "venue was not read after -2022"
        retries = [r for r in closes if r[0] > rejected_at[0]]
        # The retry close must not leave before the venue answer came back.
        assert retries and all(r[0] >= read_done[0] for r in retries), (
            closes, read_done, rejected_at,
        )
        assert not s.is_exit_wedged()
        assert v.pos == 0
        assert s._current_position is None
        assert s._pending_native_exit is None
    finally:
        ledger.close()
