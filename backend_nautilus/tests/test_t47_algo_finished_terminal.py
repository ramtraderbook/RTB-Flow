"""T47 (S31, S24, S20): a stop/target that fires against a late ACCEPTED."""
from __future__ import annotations

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.live.daily_loss_ledger import DailyLossLedger
from backend_nautilus.live.execution_gate import ExecutionGate
from backend_nautilus.signals.execution_config import ExecutionConfig
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8
from backend_nautilus.tests._t9_live_venue_double import B

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _session(tmp_path, direction, monkeypatch, entry, mode="bar_close"):
    from backend_nautilus.tests import test_intrabar_partial_entries as H

    build = H._build
    monkeypatch.setattr(
        H, "_build", lambda *a, **k: build(*a, **{**k, "mode": mode}),
    )
    s, v = R8._make(tmp_path, direction, eo="market", entry=entry)
    v.sign = 1 if direction == "LONG" else -1
    s._native_bracket_exits = True
    if mode == "bar_close":
        for spec in s._strategies.values():
            spec.execution = ExecutionConfig(
                entry_order="limit", entry_offset_bps=1.0,
                entry_timeout_seconds=10,
            )
    ledger = DailyLossLedger(
        tmp_path / "daily.json", lane="testnet", account="acct",
    )
    gate = ExecutionGate(
        enabled=True, dry_run=False,
        max_position_usdt=10000.0, max_daily_loss_usdt=100.0, max_leverage=5,
        session_start_equity=100_000.0, daily_loss_ledger=ledger,
    )
    s._config.execution_gate = gate
    return s, v, ledger


def _open(s, v):
    D.tick(s, v, 1_000, 50_000.0)
    s._bridge._adapter.set("ohlcv_close", 50_000.0)
    s._evaluate(float(B + v.t))
    v.pump()
    R8._run(s, v, v.t + 1_500, 50_000.0)


def _venue_cash(v):
    return sum(
        (1 if o["S"] == "SELL" else -1) * q * px - q * px * .0005
        for _tid, _t, o, q, px in v.trades
    )


def _ledger_total(ledger):
    return sum(ledger._days.values())


def _raw_algo(v, order, status, *, aq, ap, ts_ms):
    return {
        "e": "ALGO_UPDATE", "E": ts_ms + 1, "T": ts_ms,
        "o": {
            "caid": order["c"], "aid": order["aid"], "at": "CONDITIONAL",
            "o": "STOP_MARKET", "s": "BTCUSDT", "S": order["S"],
            "ps": "BOTH", "f": "GTC", "q": "%.4f" % order["q0"],
            "X": status, "tp": "%.1f" % order["sp"], "p": "0",
            "wt": "CONTRACT_PRICE", "pm": "NONE", "cp": False,
            "pP": False, "R": True, "tt": 0, "gtd": 0,
            "ai": str(order.get("oid") or ""),
            "ap": "%.1f" % ap, "aq": "%.4f" % aq, "act": "MARKET",
        },
    }


def _finish_stop_raw(v, stop, qty, price):
    import json

    stop["oid"] = next(v.oid)
    v.px = price
    v.fill(stop, qty)
    t_ms = B + v.t
    for status, aq, ap in (
        ("TRIGGERING", 0.0, 0.0),
        ("TRIGGERED", 0.0, 0.0),
        ("FINISHED", qty, price),
    ):
        v.client._handle_algo_update(json.dumps(
            _raw_algo(v, stop, status, aq=aq, ap=ap, ts_ms=t_ms),
        ).encode())


@DIRS
def test_stop_finishes_before_accept_while_second_slice_fills(
    tmp_path, monkeypatch, direction, caplog,
):
    s, v, ledger = _session(
        tmp_path, direction, monkeypatch,
        entry=[(5, 0.002), (3000, 0.003)],
    )
    try:
        # Run8: the stop is not yet accepted in the cache (its NEW report is
        # lost) when ALGO_UPDATE FINISHED (aq=q=0.0016) arrives.
        v.drop = lambda m: (
            (m.get("e") == "ALGO_UPDATE" and m["o"].get("X") == "NEW")
            or (m.get("e") == "ORDER_TRADE_UPDATE"
                and m["o"].get("k") == "STOP_MARKET")
        )
        _open(s, v)
        assert v.pos == pytest.approx(v.sign * 0.002)
        stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
        assert float(stop["q0"]) == pytest.approx(0.002)
        _finish_stop_raw(v, stop, 0.002, v.px - v.sign * 300.0)
        R8._run(s, v, v.t + 500, v.px)
        # The venue proved the stop filled; the count already follows it.
        assert v.pos == 0
        assert s._current_position is None
        assert not any("UNPROTECTED" in r.getMessage() for r in caplog.records)
        R8._run(s, v, v.t + 5_000, v.px)
        # End of session closes what remains at the venue.
        s.on_stop()
        R8._run(s, v, v.t + 1_500, v.px)
        reason = runner._wait_for_shutdown_close_booking(s, wait_s=0.0)
        truth = _venue_cash(v)
        rows = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
        booked = sum(float(r.get("realized_pnl") or 0) for r in rows)
        assert v.pos == 0
        assert reason is None, reason
        assert rows, s.native_trade_history
        assert booked == pytest.approx(truth, abs=1e-6)
        assert s._native_current_equity - 100_000.0 == pytest.approx(truth, abs=1e-6)
        assert _ledger_total(ledger) == pytest.approx(truth, abs=1e-6)
        assert s._native_result_incomplete_reason is None
    finally:
        ledger.close()


@DIRS
def test_stop_finishes_after_second_slice_and_late_events_book_once(
    tmp_path, monkeypatch, direction, caplog,
):
    import json

    s, v, ledger = _session(
        tmp_path, direction, monkeypatch,
        entry=[(5, 0.002), (3000, 0.003)],
    )
    try:
        frames = []
        def drop(m):
            if m.get("e") == "ALGO_UPDATE" and m["o"].get("X") == "NEW":
                return True
            if m.get("e") == "ORDER_TRADE_UPDATE" and m["o"].get("k") == "STOP_MARKET":
                frames.append(m)
                return True
            return False
        v.drop = drop
        _open(s, v)
        stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
        # The second slice fills first; the old stop fires afterwards.
        R8._run(s, v, 4_200, 50_000.0)
        assert v.pos == pytest.approx(v.sign * 0.005)
        _finish_stop_raw(v, stop, 0.002, v.px - v.sign * 300.0)
        R8._run(s, v, v.t + 500, 50_000.0)
        assert float(s.portfolio.net_position(s._instrument_id)) == pytest.approx(v.pos)
        assert not any("UNPROTECTED" in r.getMessage() for r in caplog.records)
        # Late full ORDER_TRADE_UPDATE events arrive: never booked twice.
        v.drop = None
        for m in frames:
            v.client._handle_user_ws_message(json.dumps(m).encode())
        v.pump()
        s.on_stop()
        R8._run(s, v, v.t + 1_500, v.px)
        reason = runner._wait_for_shutdown_close_booking(s, wait_s=0.0)
        truth = _venue_cash(v)
        rows = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
        booked = sum(float(r.get("realized_pnl") or 0) for r in rows)
        assert v.pos == 0
        assert reason is None, reason
        assert booked == pytest.approx(truth, abs=1e-6)
        assert s._native_current_equity - 100_000.0 == pytest.approx(truth, abs=1e-6)
        assert _ledger_total(ledger) == pytest.approx(truth, abs=1e-6)
        assert s._native_result_incomplete_reason is None
    finally:
        ledger.close()


@DIRS
def test_unexpected_target_terminal_asks_venue_and_books_the_fill(
    tmp_path, monkeypatch, direction, caplog,
):
    from types import SimpleNamespace

    s, v, ledger = _session(
        tmp_path, direction, monkeypatch, entry=[(5, 0.002)],
    )
    try:
        _open(s, v)
        target = next(
            o for o in v.o.values()
            if o.get("k") == "LIMIT" and o.get("r") and o.get("live")
        )
        v.drop = lambda m: (
            m.get("e") == "ORDER_TRADE_UPDATE" and m["o"].get("c") == target["c"]
        )
        qty = float(target["q"]) - float(target["z"])
        v.px = v.px + v.sign * 500.0
        v.fill(target, qty)
        s.on_order_canceled(SimpleNamespace(
            client_order_id=target["c"], reason="unknown",
            ts_event=(B + v.t + 1) * 1_000_000,
        ))
        R8._run(s, v, v.t + 1_000, v.px)
        assert not any("UNPROTECTED" in r.getMessage() for r in caplog.records)
        s.on_stop()
        R8._run(s, v, v.t + 1_500, v.px)
        reason = runner._wait_for_shutdown_close_booking(s, wait_s=0.0)
        truth = _venue_cash(v)
        rows = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
        booked = sum(float(r.get("realized_pnl") or 0) for r in rows)
        assert v.pos == 0
        assert reason is None, reason
        assert booked == pytest.approx(truth, abs=1e-6)
        assert s._native_current_equity - 100_000.0 == pytest.approx(truth, abs=1e-6)
        assert _ledger_total(ledger) == pytest.approx(truth, abs=1e-6)
    finally:
        ledger.close()


MODES = pytest.mark.parametrize("mode", ["bar_close", "on_change"])


def _protected(v):
    return (v.pos == 0 or v.stops() + v.closes() + 1e-9 >= abs(v.pos))


def _unprotected_logged(caplog):
    return any("UNPROTECTED" in r.getMessage() for r in caplog.records)


def _run_until(s, v, until_ms, px, reacted):
    t0 = v.t
    while v.t < until_ms:
        D.run(s, v, v.t, v.t + 10, px, 10)
        if reacted():
            return v.t - t0
    return None


def _cancel_stop(v, stop):
    stop["live"] = False
    v.algo(stop, "CANCELED")


@DIRS
@MODES
def test_real_cancel_answer_at_once_restores_protection_quickly(
    tmp_path, monkeypatch, direction, mode, caplog,
):
    s, v, ledger = _session(
        tmp_path, direction, monkeypatch, entry=[(5, 0.002)], mode=mode,
    )
    try:
        _open(s, v)
        R8._run(s, v, v.t + 1_000, v.px)
        stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
        _cancel_stop(v, stop)
        elapsed = _run_until(
            s, v, v.t + 800, v.px,
            lambda: stop["c"] not in s._terminal_proofs,
        )
        assert elapsed is not None and elapsed <= 250, (elapsed, v.reqt)
        if mode == "bar_close":
            assert not _unprotected_logged(caplog)
            R8._run(s, v, v.t + 1_200, v.px)
            assert _protected(v), v.reqt
        else:
            R8._run(s, v, v.t + 1_200, v.px)
            assert _protected(v), v.reqt
    finally:
        ledger.close()


@DIRS
@MODES
def test_real_cancel_with_venue_not_answering_falls_back_at_bound(
    tmp_path, monkeypatch, direction, mode, caplog,
):
    s, v, ledger = _session(
        tmp_path, direction, monkeypatch, entry=[(5, 0.002)], mode=mode,
    )
    try:
        _open(s, v)
        R8._run(s, v, v.t + 1_000, v.px)
        stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
        attempts = []

        async def busy(**_):
            attempts.append(v.t)
            raise D.err(-1008, "busy")

        v.query_algo_order = busy
        _cancel_stop(v, stop)
        elapsed = _run_until(
            s, v, v.t + 2_500, v.px,
            lambda: stop["c"] not in s._terminal_proofs,
        )
        assert elapsed is not None, v.reqt
        assert attempts, v.reqt
        assert 1_950 <= elapsed <= 2_150, (elapsed, attempts, v.reqt)
        if mode == "bar_close":
            assert not _unprotected_logged(caplog)
            R8._run(s, v, v.t + 1_200, v.px)
            assert _protected(v), v.reqt
        else:
            R8._run(s, v, v.t + 1_200, v.px)
            assert _protected(v), v.reqt
        assert not s._terminal_proofs
    finally:
        ledger.close()


@DIRS
@MODES
def test_filled_stop_answer_after_bound_books_once(
    tmp_path, monkeypatch, direction, mode, caplog,
):
    from types import SimpleNamespace

    s, v, ledger = _session(
        tmp_path, direction, monkeypatch, entry=[(5, 0.002)], mode=mode,
    )
    try:
        _open(s, v)
        R8._run(s, v, v.t + 1_000, v.px)
        stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
        orig = v.query_order
        failed = []

        async def flaky(**k):
            if len(failed) < 3:
                failed.append(v.t)
                raise D.err(-1008, "busy")
            return await orig(**k)

        async def no_algo(**_):
            raise D.err(-2013, "Order does not exist.")

        v.query_order = flaky
        v.query_algo_order = no_algo
        v.drop = lambda m: m.get("e") == "ORDER_TRADE_UPDATE"
        stop["oid"] = next(v.oid)
        v.px = v.px - v.sign * 300.0
        v.fill(stop, 0.002)
        assert v.pos == 0
        s.on_order_canceled(SimpleNamespace(
            client_order_id=stop["c"], reason="unknown",
            ts_event=(B + v.t + 1) * 1_000_000,
        ))
        elapsed = _run_until(
            s, v, v.t + 2_500, v.px,
            lambda: stop["c"] not in s._terminal_proofs,
        )
        assert elapsed is not None and 1_950 <= elapsed <= 2_150, (
            elapsed, v.reqt,
        )
        if mode == "bar_close":
            assert not _unprotected_logged(caplog)
        else:
            R8._run(s, v, v.t + 1_200, v.px)
            assert _protected(v), v.reqt
        R8._run(s, v, v.t + 10_000, v.px)
        assert len(failed) >= 3, failed
        assert len(v.trades) == 2, v.trades
        assert v.pos == 0
        assert float(s.portfolio.net_position(s._instrument_id)) == 0
        assert not s._terminal_proofs
        s.on_stop()
        R8._run(s, v, v.t + 1_500, v.px)
        reason = runner._wait_for_shutdown_close_booking(s, wait_s=0.0)
        truth = _venue_cash(v)
        rows = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
        booked = sum(float(r.get("realized_pnl") or 0) for r in rows)
        assert reason is None, reason
        assert booked == pytest.approx(truth, abs=1e-6)
        assert _ledger_total(ledger) == pytest.approx(truth, abs=1e-6)
    finally:
        ledger.close()


@DIRS
@MODES
def test_second_end_event_while_pending_replays_once(
    tmp_path, monkeypatch, direction, mode, caplog,
):
    from types import SimpleNamespace

    s, v, ledger = _session(
        tmp_path, direction, monkeypatch, entry=[(5, 0.002)], mode=mode,
    )
    try:
        _open(s, v)
        R8._run(s, v, v.t + 1_000, v.px)
        stop = next(o for o in v.o.values() if o.get("algo") and o["live"])
        orig = v.query_algo_order

        async def delayed(**k):
            fut = v.loop.create_future()
            v.at(400, lambda: fut.set_result(None))
            await fut
            return await orig(**k)

        v.query_algo_order = delayed
        before = len(v.reqt)
        _cancel_stop(v, stop)
        v.at(100, lambda: s.on_order_expired(SimpleNamespace(
            client_order_id=stop["c"], reason="unknown",
            ts_event=(B + v.t + 101) * 1_000_000,
        )))
        R8._run(s, v, v.t + 300, v.px)
        assert stop["c"] in s._terminal_proofs
        if mode == "bar_close":
            assert len(v.reqt) == before
        else:
            assert len(v.reqt) - before <= 1
        assert not _unprotected_logged(caplog)
        R8._run(s, v, v.t + 700, v.px)
        after = v.reqt[before:]
        assert not s._terminal_proofs
        if mode == "bar_close":
            assert len(after) == 1, after
            assert not _unprotected_logged(caplog)
        else:
            assert len(after) == 1, after
    finally:
        ledger.close()
