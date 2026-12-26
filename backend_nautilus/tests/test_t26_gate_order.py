"""T26 follow-up: the daily-loss gate reads the episode-reconciled close value.

A close whose first Nautilus value is corrected must not trip the sticky
ExecutionGate with the wrong value (or miss a real crossing), and a same-close
correction must happen before the equity snapshot and the gate read.
"""
from __future__ import annotations

import pytest

from backend_nautilus.live.execution_gate import ExecutionGate
from backend_nautilus.signals import yaml_signal_strategy as y
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _gate(monkeypatch, s, *, max_loss):
    gate = ExecutionGate(
        enabled=True,
        dry_run=False,
        max_position_usdt=100_000.0,
        max_daily_loss_usdt=float(max_loss),
        session_start_equity=100_000.0,
    )
    calls = []
    real_check = gate.check_daily_loss_and_maybe_trip

    def check(equity):
        closed = [
            r for r in s.native_trade_history
            if isinstance(r, dict) and r.get("status") == "CLOSED"
        ]
        calls.append({
            "equity": float(equity),
            "exit_qty": closed[-1].get("exit_fill_quantity") if closed else None,
        })
        return real_check(equity)
    gate.check_daily_loss_and_maybe_trip = check
    s._config.execution_gate = gate
    return gate, calls


def _episode(row, direction, index, result, *, entry_cid=None, exit_cid=None,
             own=True, incomplete=False):
    entry_side = "BUY" if direction == "LONG" else "SELL"
    exit_side = "SELL" if direction == "LONG" else "BUY"
    qty = float(row.get("entry_quantity") or .1)
    entry_price = float(row.get("entry_price") or 50_000.0)
    exit_price = float(row.get("exit_price") or 49_700.0)
    if entry_side == "SELL":
        exit_price = float(row.get("exit_price") or 50_300.0)
    entry_cid = entry_cid if entry_cid is not None else row.get("entry_client_order_id")
    exit_cid = exit_cid if exit_cid is not None else row.get("exit_client_order_id")
    return {
        "index": index, "own": own, "foreign": not own, "intervened": False,
        "incomplete": incomplete, "reason": "unbalanced" if incomplete else None,
        "entry_side": entry_side, "entry_qty": qty, "exit_qty": qty,
        "opened_ts": row.get("entry_time"), "closed_ts": row.get("exit_time"),
        "result": float(result),
        "trades": [
            {
                "own": own, "side": entry_side, "cid": entry_cid,
                "order_id": "OE", "trade_id": "TE", "qty": qty,
                "price": entry_price, "commission_account": 0.0,
                "ts": row.get("entry_time") or 0,
            },
            {
                "own": own, "side": exit_side, "cid": exit_cid,
                "order_id": "OX", "trade_id": "TX", "qty": qty,
                "price": exit_price, "commission_account": 0.0,
                "ts": row.get("exit_time") or 0,
            },
        ],
    }


def _install_ledger(monkeypatch, s, direction, factory):
    orig = y.YAMLSignalStrategy._live_episode_ledger

    def fake(self):
        rows = [
            r for r in getattr(self, "native_trade_history", []) or []
            if isinstance(r, dict)
        ]
        closed = [r for r in rows if r.get("status") == "CLOSED"]
        if not closed:
            return orig(self)
        base = next(
            (r for r in reversed(closed) if r.get("source") != "episode_ledger"),
            closed[-1],
        )
        return factory(self, base)
    monkeypatch.setattr(y.YAMLSignalStrategy, "_live_episode_ledger", fake)


def _enter_and_trigger_close(tmp_path, direction):
    s, v = R8._make(
        tmp_path, direction, cool=10**7, eo="market",
        entry=[(5, .1)], lat=20, ack=20,
    )
    D.tick(s, v, 1_000, 50_000.0)
    D.tick(s, v, 1_010, 50_000.0)
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_001.0)
    R8._run(s, v, 3_000, 50_000.0)
    sign = 1 if direction == "LONG" else -1
    px = 50_000.0 - sign * 300.0
    v.price(px)
    R8._run(s, v, 4_500, px)
    assert v.pos == 0
    assert len(s.native_trade_history) == 1
    return s, v


@DIRS
@pytest.mark.parametrize("crosses", ["wrong_first", "corrected"])
def test_row_pnl_correction_is_used_by_the_gate(
    tmp_path, monkeypatch, direction, crosses,
):
    max_loss = 25.0 if crosses == "wrong_first" else 40.0
    corrected = -10.0 if crosses == "wrong_first" else -45.0
    s = None
    def factory(self, row):
        ep = _episode(row, direction, 1, corrected)
        return {
            "episodes": [ep], "open_episode": None, "incomplete_reason": None,
            "adopted_open": False, "intervened_active": False,
            "result_total": corrected, "venue_net": 0.0,
        }
    # Need s for gate spy; attach after make: monkeypatch factory only uses self.
    _install_ledger(monkeypatch, None, direction, factory)
    s, v = R8._make(
        tmp_path, direction, cool=10**7, eo="market",
        entry=[(5, .1)], lat=20, ack=20,
    )
    gate, calls = _gate(monkeypatch, s, max_loss=max_loss)
    D.tick(s, v, 1_000, 50_000.0)
    D.tick(s, v, 1_010, 50_000.0)
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_001.0)
    R8._run(s, v, 3_000, 50_000.0)
    sign = 1 if direction == "LONG" else -1
    px = 50_000.0 - sign * 300.0
    v.price(px)
    R8._run(s, v, 4_500, px)
    assert v.pos == 0
    assert s.native_trade_history[-1]["realized_pnl"] == pytest.approx(corrected)
    assert gate._tripped is (crosses == "corrected")


@DIRS
@pytest.mark.parametrize("crosses", ["wrong_first", "corrected"])
def test_new_episode_row_correction_is_used_by_the_gate(
    tmp_path, monkeypatch, direction, crosses,
):
    max_loss = 25.0 if crosses == "wrong_first" else 40.0
    new_result = 20.0 if crosses == "wrong_first" else -15.0
    def factory(self, row):
        first = float(row.get("realized_pnl") or 0.0)
        ep1 = _episode(row, direction, 1, first)
        ep2 = _episode(
            row, direction, 2, new_result,
            entry_cid="NEW-ENTRY-X", exit_cid="NEW-EXIT-X",
        )
        return {
            "episodes": [ep1, ep2], "open_episode": None,
            "incomplete_reason": None, "adopted_open": False,
            "intervened_active": False,
            "result_total": first + new_result, "venue_net": 0.0,
        }
    _install_ledger(monkeypatch, None, direction, factory)
    s, v = R8._make(
        tmp_path, direction, cool=10**7, eo="market",
        entry=[(5, .1)], lat=20, ack=20,
    )
    gate, calls = _gate(monkeypatch, s, max_loss=max_loss)
    D.tick(s, v, 1_000, 50_000.0)
    D.tick(s, v, 1_010, 50_000.0)
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_001.0)
    R8._run(s, v, 3_000, 50_000.0)
    sign = 1 if direction == "LONG" else -1
    px = 50_000.0 - sign * 300.0
    v.price(px)
    R8._run(s, v, 4_500, px)
    assert v.pos == 0
    assert len(s.native_trade_history) == 2
    assert sum(float(r.get("realized_pnl") or 0) for r in s.native_trade_history) == pytest.approx(
        float(s.native_trade_history[0]["realized_pnl"]) + new_result
    )
    assert gate._tripped is (crosses == "corrected")


@DIRS
def test_exit_quantity_correction_precedes_the_gate_read(
    tmp_path, monkeypatch, direction,
):
    reconciled = [False]

    def factory(self, row):
        reconciled[0] = True
        row["exit_fill_quantity"] = 0.0
        pnl = float(row.get("realized_pnl") or 0.0)
        ep = _episode(row, direction, 1, pnl)
        return {
            "episodes": [ep], "open_episode": None, "incomplete_reason": None,
            "adopted_open": False, "intervened_active": False,
            "result_total": pnl, "venue_net": 0.0,
        }
    _install_ledger(monkeypatch, None, direction, factory)
    orig_snapshot = y.YAMLSignalStrategy._record_native_equity_snapshot

    def snapshot(self, position, **kwargs):
        if not reconciled[0]:
            closed = [
                r for r in self.native_trade_history
                if isinstance(r, dict) and r.get("status") == "CLOSED"
            ]
            if closed:
                closed[-1]["exit_fill_quantity"] = 0.0
        return orig_snapshot(self, position, **kwargs)
    monkeypatch.setattr(y.YAMLSignalStrategy, "_record_native_equity_snapshot", snapshot)
    s, v = R8._make(
        tmp_path, direction, cool=10**7, eo="market",
        entry=[(5, .1)], lat=20, ack=20,
    )
    gate, calls = _gate(monkeypatch, s, max_loss=40.0)
    D.tick(s, v, 1_000, 50_000.0)
    D.tick(s, v, 1_010, 50_000.0)
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_001.0)
    R8._run(s, v, 3_000, 50_000.0)
    sign = 1 if direction == "LONG" else -1
    px = 50_000.0 - sign * 300.0
    v.price(px)
    R8._run(s, v, 4_500, px)
    assert v.pos == 0
    assert s.native_trade_history[-1]["exit_fill_quantity"] == pytest.approx(.1)
    assert calls and all(c["exit_qty"] == pytest.approx(.1) for c in calls), calls


@DIRS
def test_incomplete_close_counts_the_worst_known_value_before_the_gate(
    tmp_path, monkeypatch, direction,
):
    def factory(self, row):
        booked = float(row.get("realized_pnl") or 0.0)
        result = booked - 20.0
        ep = _episode(row, direction, 1, result, incomplete=True)
        return {
            "episodes": [ep], "open_episode": None,
            "incomplete_reason": "unbalanced", "adopted_open": False,
            "intervened_active": False, "result_total": 0.0, "venue_net": 0.0,
        }
    _install_ledger(monkeypatch, None, direction, factory)
    s, v = R8._make(
        tmp_path, direction, cool=10**7, eo="market",
        entry=[(5, .1)], lat=20, ack=20,
    )
    gate, calls = _gate(monkeypatch, s, max_loss=50.0)
    D.tick(s, v, 1_000, 50_000.0)
    D.tick(s, v, 1_010, 50_000.0)
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_001.0)
    R8._run(s, v, 3_000, 50_000.0)
    sign = 1 if direction == "LONG" else -1
    px = 50_000.0 - sign * 300.0
    v.price(px)
    R8._run(s, v, 4_500, px)
    assert v.pos == 0
    worst_equity = 100_000.0 + float(s.native_trade_history[-1]["realized_pnl"]) - 20.0
    assert gate._tripped is True
    assert s._native_current_equity == pytest.approx(worst_equity, abs=.01)
    assert s._native_ledger.equity_snapshots[-1]["equity"] == pytest.approx(
        worst_equity, abs=.01,
    )


@DIRS
def test_later_complete_correction_records_equity_and_checks_the_gate_again(
    tmp_path, monkeypatch, direction,
):
    state = {"result": None, "incomplete": False}
    def factory(self, row):
        booked = float(row.get("realized_pnl") or 0.0)
        result = booked if state["result"] is None else state["result"]
        ep = _episode(
            row, direction, 1, result, incomplete=state["incomplete"],
        )
        return {
            "episodes": [ep], "open_episode": None,
            "incomplete_reason": "unbalanced" if state["incomplete"] else None,
            "adopted_open": False, "intervened_active": False,
            "result_total": result, "venue_net": 0.0,
        }
    _install_ledger(monkeypatch, None, direction, factory)
    s, v = R8._make(
        tmp_path, direction, cool=10**7, eo="market",
        entry=[(5, .1)], lat=20, ack=20,
    )
    gate, calls = _gate(monkeypatch, s, max_loss=40.0)
    state["incomplete"] = True
    D.tick(s, v, 1_000, 50_000.0)
    D.tick(s, v, 1_010, 50_000.0)
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_001.0)
    R8._run(s, v, 3_000, 50_000.0)
    sign = 1 if direction == "LONG" else -1
    px = 50_000.0 - sign * 300.0
    v.price(px)
    R8._run(s, v, 4_500, px)
    assert v.pos == 0
    assert gate._tripped is False
    state["result"] = -45.0
    state["incomplete"] = False
    y.YAMLSignalStrategy._reconcile_native_ledger_on_close(
        s, {"ts_event": 0}, force=True,
    )
    assert s.native_trade_history[-1]["realized_pnl"] == pytest.approx(-45.0)
    assert s._native_current_equity == pytest.approx(99_955.0, abs=.02)
    assert s._native_ledger.equity_snapshots[-1]["equity"] == pytest.approx(
        99_955.0, abs=.02,
    )
    assert gate._tripped is True


@DIRS
def test_gate_tripped_on_worst_known_value_never_goes_back(
    tmp_path, monkeypatch, direction,
):
    state = {"result": None, "incomplete": True}

    def factory(self, row):
        booked = float(row.get("realized_pnl") or 0.0)
        result = booked - 20.0 if state["result"] is None else state["result"]
        ep = _episode(
            row, direction, 1, result, incomplete=state["incomplete"],
        )
        return {
            "episodes": [ep], "open_episode": None,
            "incomplete_reason": "unbalanced" if state["incomplete"] else None,
            "adopted_open": False, "intervened_active": False,
            "result_total": result, "venue_net": 0.0,
        }
    _install_ledger(monkeypatch, None, direction, factory)
    s, v = R8._make(
        tmp_path, direction, cool=10**7, eo="market",
        entry=[(5, .1)], lat=20, ack=20,
    )
    gate, calls = _gate(monkeypatch, s, max_loss=50.0)
    D.tick(s, v, 1_000, 50_000.0)
    D.tick(s, v, 1_010, 50_000.0)
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_001.0)
    R8._run(s, v, 3_000, 50_000.0)
    sign = 1 if direction == "LONG" else -1
    px = 50_000.0 - sign * 300.0
    v.price(px)
    R8._run(s, v, 4_500, px)
    assert gate._tripped is True
    state["result"] = -20.0
    state["incomplete"] = False
    y.YAMLSignalStrategy._reconcile_native_ledger_on_close(
        s, {"ts_event": 0}, force=True,
    )
    assert s._native_current_equity == pytest.approx(99_980.0, abs=.02)
    assert s._native_ledger.equity_snapshots[-1]["equity"] == pytest.approx(
        99_980.0, abs=.02,
    )
    assert gate._tripped is True
