"""T46 (S24, S31): real commissions in the ledger of a bar_close session.

The run6 sequences: (a) a STOP_MARKET learned from ALGO_UPDATE with an
imputed commission and ALGO- trade id; (b) a MARKET close learned from an
inferred fill with a synthetic trade id.  The venue trades of the episode
must correct the row, the equity and the daily-loss ledger, and a later full
event must never book the fill twice."""
from __future__ import annotations

import json

import pytest

import scripts.run_live_nautilus as runner

from backend_nautilus.live.daily_loss_ledger import DailyLossLedger
from backend_nautilus.live.execution_gate import ExecutionGate
from backend_nautilus.signals.execution_config import ExecutionConfig
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8
from backend_nautilus.tests._t9_live_venue_double import B

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _session(tmp_path, direction, monkeypatch, *, entry=None, maker=False,
             brackets=True):
    from backend_nautilus.tests import test_intrabar_partial_entries as H

    build = H._build
    monkeypatch.setattr(
        H, "_build", lambda *a, **k: build(*a, **{**k, "mode": "bar_close"}),
    )
    s, v = R8._make(tmp_path, direction, eo="market", entry=entry)
    v.sign = 1 if direction == "LONG" else -1
    s._native_bracket_exits = brackets
    if maker:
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


def _venue_fee(v, *, entry=False):
    return sum(
        q * px * .0005 for _tid, _t, o, q, px in v.trades
        if (not o["r"]) == entry
    )


def _stop_orders(v):
    return [
        o for o in v.o.values()
        if o.get("algo") and not o.get("cp") and o["live"]
        and not o.get("oid")
    ]


def _ledger_total(ledger):
    return sum(ledger._days.values())


def _capture_dropped_order_updates(v):
    frames = []

    def drop(message):
        if message.get("e") == "ORDER_TRADE_UPDATE":
            frames.append(message)
            return True
        return False

    v.drop = drop
    return frames


def _deliver_later(v, frames):
    v.drop = None
    for message in frames:
        v.client._handle_user_ws_message(json.dumps(message).encode())
    v.pump()


@DIRS
@pytest.mark.parametrize("entry_kind", ["market", "limit"])
def test_run6_a_stop_from_algo_update_takes_real_commission(
    tmp_path, monkeypatch, direction, entry_kind,
):
    s, v, ledger = _session(
        tmp_path, direction, monkeypatch,
        entry=[(5, 0.1)], maker=(entry_kind == "limit"),
    )
    try:
        _open(s, v)
        assert v.pos == pytest.approx(v.sign * 0.1)
        stop = _stop_orders(v)[0]
        # The stream stops delivering ORDER_TRADE_UPDATE before the stop fires:
        # the client learns the fill from ALGO_UPDATE with commission 0.
        frames = _capture_dropped_order_updates(v)
        v.price(stop["sp"] - v.sign * 50.0)
        R8._run(s, v, v.t + 6_000, v.px)
        assert v.pos == 0
        rows = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
        assert len(rows) == 1, s.native_trade_history
        row = rows[0]
        truth = _venue_cash(v)
        assert row["exit_fee"] == pytest.approx(_venue_fee(v, entry=False), abs=1e-6)
        assert row["realized_pnl"] == pytest.approx(truth, abs=1e-6)
        assert s._native_current_equity - 100_000.0 == pytest.approx(truth, abs=1e-6)
        assert _ledger_total(ledger) == pytest.approx(truth, abs=1e-6)
        assert s._native_result_incomplete_reason is None
        # The full real event arrives later: nothing is booked twice.
        _deliver_later(v, frames)
        R8._run(s, v, v.t + 500, v.px)
        rows = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
        assert len(rows) == 1, s.native_trade_history
        assert rows[0]["realized_pnl"] == pytest.approx(truth, abs=1e-6)
        assert s._native_current_equity - 100_000.0 == pytest.approx(truth, abs=1e-6)
        assert _ledger_total(ledger) == pytest.approx(truth, abs=1e-6)
    finally:
        ledger.close()


@DIRS
@pytest.mark.parametrize("brackets", [True, False])
def test_run6_b_inferred_market_close_takes_real_commission(
    tmp_path, monkeypatch, direction, brackets,
):
    s, v, ledger = _session(
        tmp_path, direction, monkeypatch, entry=[(5, 0.1)], brackets=brackets,
    )
    try:
        _open(s, v)
        assert v.pos == pytest.approx(v.sign * 0.1)
        frames = _capture_dropped_order_updates(v)
        s.close_all_positions(s._instrument_id)
        R8._run(s, v, v.t + 200, v.px)
        # The market was silent: no trade tick asked the order at 1.5 s.
        rec = s._live_mass_status_reconciler
        rec._unanswered_entries.clear()
        R8._run(s, v, v.t + 5_000, v.px)
        v.loop.run_until_complete(v.ee._check_inflight_orders())
        v.pump()
        R8._run(s, v, v.t + 2_000, v.px)
        assert v.pos == 0
        rows = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
        assert len(rows) == 1, s.native_trade_history
        row = rows[0]
        truth = _venue_cash(v)
        assert row["exit_fee"] == pytest.approx(_venue_fee(v, entry=False), abs=1e-6)
        assert row["realized_pnl"] == pytest.approx(truth, abs=1e-6)
        assert s._native_current_equity - 100_000.0 == pytest.approx(truth, abs=1e-6)
        assert _ledger_total(ledger) == pytest.approx(truth, abs=1e-6)
        assert s._native_result_incomplete_reason is None
        # The full real event arrives later: nothing is booked twice.
        _deliver_later(v, frames)
        R8._run(s, v, v.t + 500, v.px)
        rows = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
        assert len(rows) == 1, s.native_trade_history
        assert rows[0]["realized_pnl"] == pytest.approx(truth, abs=1e-6)
        assert s._native_current_equity - 100_000.0 == pytest.approx(truth, abs=1e-6)
        assert _ledger_total(ledger) == pytest.approx(truth, abs=1e-6)
    finally:
        ledger.close()


@DIRS
@pytest.mark.parametrize("entry_kind", ["market", "limit"])
def test_run6_shutdown_flat_row_closed_answers_instead_of_incomplete(
    tmp_path, monkeypatch, direction, entry_kind,
):
    """p2-near-short: venue flat and row closed at an orderly stop.

    The protective legs vanished at the venue without reports and the close
    was learned from an inferred fill.  The short shutdown answer corrects the
    commission and proves the residual own orders gone: no result_incomplete.
    """
    s, v, ledger = _session(
        tmp_path, direction, monkeypatch, entry=[(5, 0.1)], brackets=True,
        maker=(entry_kind == "limit"),
    )
    try:
        _open(s, v)
        assert v.pos == pytest.approx(v.sign * 0.1)
        _capture_dropped_order_updates(v)
        # Binance expires/cancels the protective legs, but their reports are lost.
        for order in v.o.values():
            if order.get("live") and order.get("r"):
                order["live"] = False
        # The orderly stop sends the market close; its report is lost too.
        s.on_stop()
        R8._run(s, v, v.t + 500, v.px)
        assert v.pos == 0
        rec = s._live_mass_status_reconciler
        rec._unanswered_entries.clear()
        reason = runner._wait_for_shutdown_close_booking(s, wait_s=1.0)
        assert reason is None, reason
        assert s._current_position is None
        rows = [r for r in s.native_trade_history if r.get("status") == "CLOSED"]
        assert len(rows) == 1, s.native_trade_history
        truth = _venue_cash(v)
        assert rows[0]["realized_pnl"] == pytest.approx(truth, abs=1e-6)
        assert s._native_current_equity - 100_000.0 == pytest.approx(truth, abs=1e-6)
        assert _ledger_total(ledger) == pytest.approx(truth, abs=1e-6)
        assert s._native_result_incomplete_reason is None
    finally:
        ledger.close()
