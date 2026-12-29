"""T48: run12 bar_close shutdown resolves an estimated/synthetic episode."""
from __future__ import annotations

import pytest

import scripts.run_live_nautilus as runner

from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_t47_algo_finished_terminal as T
from backend_nautilus.tests import test_verifier_round8 as R8
from backend_nautilus.tests._t9_live_venue_double import B

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _session(tmp_path, monkeypatch, direction, entry):
    s, v, ledger = T._session(
        tmp_path, direction, monkeypatch, entry=entry, mode="bar_close",
    )
    s.__dict__["_live_mass_status_reconciler"]._exposure_interval_ms = 5_000.0
    return s, v, ledger


def _advance_clock(v, ms):
    end = v.t + ms
    while v.t < end:
        v.run_to(v.t + 50)
        v.pump()


def _venue_cash(v):
    return sum(
        (1 if o["S"] == "SELL" else -1) * q * px - q * px * .0005
        for _tid, _t, o, q, px in v.trades
    )


def _venue_exit_fee(v):
    return sum(
        q * px * .0005 for _tid, _t, o, q, px in v.trades if o["r"]
    )


@DIRS
def test_run12_shutdown_resolves_estimated_stop_fill(
    tmp_path, monkeypatch, direction,
):
    s, v, ledger = _session(
        tmp_path, monkeypatch, direction, [(5, 0.002)],
    )
    try:
        T._open(s, v)
        R8._run(s, v, v.t + 500, v.px)
        stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
        v.drop = lambda m: (
            m.get("e") == "ORDER_TRADE_UPDATE"
            and m["o"].get("c") == stop["c"]
        )
        T._finish_stop_raw(v, stop, 0.002, v.px - v.sign * 300.0)
        # Advance the clock and pump events without a market tick: the
        # synthetic ALGO FINISHED fill closes the row estimated, as in run12.
        _advance_clock(v, 1_500)
        assert v.pos == 0
        rows = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
        assert len(rows) == 1, s.native_trade_history
        assert s._bar_close_episode_uncertain()
        assert s._native_result_incomplete_reason is not None
        # The session is told to stop 0.3 s later; the trades are readable.
        s.on_stop()
        _advance_clock(v, 3_000)
        reason = runner._wait_for_shutdown_close_booking(s, wait_s=0.0)
        rows = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
        truth = _venue_cash(v)
        assert reason is None, reason
        assert rows[0]["exit_fee"] == pytest.approx(_venue_exit_fee(v), abs=1e-6)
        assert rows[0]["realized_pnl"] == pytest.approx(truth, abs=1e-6)
        assert s._native_current_equity - 100_000.0 == pytest.approx(truth, abs=1e-6)
        assert s._native_result_incomplete_reason is None
        assert not s._bar_close_episode_uncertain()
    finally:
        ledger.close()


def test_shutdown_without_estimate_reads_nothing_extra(tmp_path, monkeypatch):
    from backend_nautilus.signals.exit_manager import ExitSignal

    s, v, ledger = _session(tmp_path, monkeypatch, "LONG", [(5, 0.002)])
    calls = []
    try:
        s._native_bracket_exits = False
        T._open(s, v)
        R8._run(s, v, v.t + 500, v.px)
        s._submit_native_exit(ExitSignal("max_hold_time", v.px), v.px, B + v.t)
        R8._run(s, v, v.t + 500, v.px)
        assert v.pos == 0
        assert not s._bar_close_episode_uncertain()
        for name in (
            "query_futures_position_risk", "query_open_orders",
            "query_open_algo_orders", "query_user_trades",
        ):
            original = getattr(v, name)

            async def counted(*a, _orig=original, _name=name, **k):
                calls.append(_name)
                return await _orig(*a, **k)

            setattr(v, name, counted)
        s.on_stop()
        _advance_clock(v, 2_000)
        assert calls == [], calls
        assert s._native_result_incomplete_reason is None
    finally:
        ledger.close()
