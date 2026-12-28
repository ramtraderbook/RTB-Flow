"""Focused regressions for the four points of the extra Judgment Day round (T6)."""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.live.daily_loss_ledger import (
    DailyLossLedger,
    default_ledger_path,
)
from backend_nautilus.live.execution_gate import ExecutionGate
from backend_nautilus.signals import yaml_signal_strategy as y


def _ns_for_day(year, month, day, hour=12):
    return int(datetime(year, month, day, hour, tzinfo=timezone.utc).timestamp() * 1_000_000_000)


def _utc_sec(year, month, day, hour=12):
    return datetime(year, month, day, hour, tzinfo=timezone.utc).timestamp()


# ── JD-A-002: retry/sweep only cancel the bot's own protective orders ───────

class _R3Order:
    def __init__(self, cid, reduce_only=True, closed=False, tags=None):
        self.client_order_id = cid
        self.is_reduce_only = reduce_only
        self.is_closed = closed
        self.tags = list(tags or [])


class _R3Cache:
    def __init__(self, orders):
        self._orders = {o.client_order_id: o for o in orders}

    def order(self, cid):
        text = str(cid)
        if text.startswith("ClientOrderId('") and text.endswith("')"):
            text = text[len("ClientOrderId('"):-2]
        return self._orders.get(text)

    def orders_open(self, instrument_id=None):
        return [o for o in self._orders.values() if not o.is_closed]


def _sweep_stub(orders, *, sl_id=None, tp1_id=None, invoked_ids=(), restored_ids=()):
    calls = []

    def cancel_order(order):
        calls.append(order.client_order_id)
        return True

    stub = SimpleNamespace(
        cache=_R3Cache(orders),
        cancel_order=cancel_order,
        _instrument_id="BTCUSDT-PERP.BINANCE",
        _config=SimpleNamespace(live_mode=True, execution_gate=None),
        _native_bracket_exits=True,
        _sim=None,
        _bracket_sl_id=sl_id,
        _bracket_tp1_id=tp1_id,
        _bracket_tp2_id=None,
        _intrabar_stop_order_ids=set(),
        _native_submitted_client_ids=set(invoked_ids),
        _native_routine_cancel_ids=set(),
        _current_position=None,
        _pending_native_exit=None,
        _pending_native_entry=None,
        _bar_close_cancel_retry_at_ms=0.0,
        _native_open_trade=None,
        _strategies={},
        _last_trade_ts_ns=0,
        _last_quote_ts_ns=0,
        _last_eval_ms=0.0,
    )
    stub._live_native_brackets_active = lambda: y.YAMLSignalStrategy._live_native_brackets_active(stub)
    stub._cancel_routine_bracket_order = y.YAMLSignalStrategy._cancel_routine_bracket_order.__get__(stub)
    if restored_ids:
        stub._native_submitted_client_ids.update(restored_ids)
    return stub, calls


def test_002_retry_between_bars_keeps_a_hand_opened_stop_and_cancels_own():
    own = _R3Order("SL-OWN")
    hand = _R3Order("SL-HAND")
    stub, calls = _sweep_stub([own, hand], sl_id="SL-OWN", invoked_ids={"SL-OWN"})
    y.YAMLSignalStrategy._service_bar_close_bracket_cancel_retry(stub, 1_000.0)
    assert calls == ["SL-OWN"]
    assert own.is_closed is False
    assert hand.is_closed is False
    # The hand-opened stop is never touched; own left over keeps retrying.
    assert stub.__dict__.get("_bar_close_cancel_retry_at_ms") is not None


def test_002_retry_with_only_a_hand_stop_cancels_nothing_and_clears():
    hand = _R3Order("SL-HAND")
    stub, calls = _sweep_stub([hand])
    y.YAMLSignalStrategy._service_bar_close_bracket_cancel_retry(stub, 1_000.0)
    assert calls == []
    assert hand.is_closed is False
    assert stub.__dict__.get("_bar_close_cancel_retry_at_ms") is None


def test_002_bar_close_sweep_only_cancels_provably_ours():
    own = _R3Order("OWN-1")
    hand = _R3Order("HAND-1")
    stub, calls = _sweep_stub([own, hand], invoked_ids={"OWN-1"})
    y.YAMLSignalStrategy._live_sweep_orphan_protective_orders(stub, now_ms=1_000.0)
    assert calls == ["OWN-1"]
    assert hand.is_closed is False
    # Still open on the venue: retry stays scheduled until the venue confirms.
    assert stub.__dict__.get("_bar_close_cancel_retry_at_ms") is not None
    own.is_closed = True
    y.YAMLSignalStrategy._live_sweep_orphan_protective_orders(stub, now_ms=5_000.0)
    assert calls == ["OWN-1"]
    assert stub.__dict__.get("_bar_close_cancel_retry_at_ms") is None


def test_002_bar_close_sweep_cancels_own_orders_after_restart_with_state():
    own = _R3Order("SL-RESTORED")
    hand = _R3Order("SL-HAND")
    # Restored tracked bracket id (saved state) + session-submitted id.
    stub, calls = _sweep_stub(
        [own, hand], sl_id="SL-RESTORED", restored_ids={"SL-RESTORED"},
    )
    y.YAMLSignalStrategy._live_sweep_orphan_protective_orders(stub, now_ms=1_000.0)
    assert calls == ["SL-RESTORED"]
    assert hand.is_closed is False


def test_002_bar_close_sweep_recognises_own_leg_by_tag():
    own = _R3Order("TAGGED", tags=["RTB-LEG:stop_loss"])
    hand = _R3Order("HAND")
    stub, calls = _sweep_stub([own, hand])
    y.YAMLSignalStrategy._live_sweep_orphan_protective_orders(stub, now_ms=1_000.0)
    assert calls == ["TAGGED"]
    assert hand.is_closed is False


# ── JD-A-007: unattributed temporary adjustment kept per UTC day ────────────

def _adjustment_strategy(tmp_path, clock):
    ledger = DailyLossLedger(
        default_ledger_path(tmp_path, "testnet", "acct"),
        lane="testnet", account="acct", now_fn=lambda: clock[0],
    )
    gate = ExecutionGate(
        enabled=True, dry_run=False,
        max_position_usdt=100_000.0, max_daily_loss_usdt=100_000.0,
        max_leverage=100, session_start_equity=1_000.0,
        daily_loss_ledger=ledger,
    )
    s = y.YAMLSignalStrategy.__new__(y.YAMLSignalStrategy)
    s.__dict__.update({
        "_config": SimpleNamespace(execution_gate=gate, live_mode=True),
        "native_trade_history": [],
    })
    return s, ledger


def test_007_unattributed_amounts_are_booked_on_their_own_days(tmp_path):
    clock = [_utc_sec(2026, 12, 27)]
    s, ledger = _adjustment_strategy(tmp_path, clock)
    try:
        y.YAMLSignalStrategy._apply_unattributed_gate_adjustment(s, -4.0)
        assert ledger.realized_for_day("2026-12-27") == pytest.approx(-4.0)

        clock[0] = _utc_sec(2026, 12, 28)
        y.YAMLSignalStrategy._apply_unattributed_gate_adjustment(s, -6.0)
        assert ledger.realized_for_day("2026-12-27") == pytest.approx(-4.0)
        assert ledger.realized_for_day("2026-12-28") == pytest.approx(-6.0)

        # A release first undoes the amounts on the days where they were booked.
        clock[0] = _utc_sec(2026, 12, 29)
        y.YAMLSignalStrategy._apply_unattributed_gate_adjustment(s, 10.0)
        assert ledger.realized_for_day("2026-12-27") == pytest.approx(0.0)
        assert ledger.realized_for_day("2026-12-28") == pytest.approx(0.0)
        assert ledger.realized_for_day("2026-12-29") == pytest.approx(0.0)
        assert sum(
            d["realized_pnl_usdt"] for d in ledger.snapshot()["days"].values()
        ) == pytest.approx(0.0)
    finally:
        ledger.close()


def test_007_day2_credit_never_hides_day2_real_loss(tmp_path):
    clock = [_utc_sec(2026, 12, 27)]
    s, ledger = _adjustment_strategy(tmp_path, clock)
    try:
        # Day 1: row +10 with adjustment -10 => day 1 net zero.
        ledger.record_realized(10.0, _ns_for_day(2026, 12, 27))
        y.YAMLSignalStrategy._apply_unattributed_gate_adjustment(s, -10.0)
        assert ledger.realized_for_day("2026-12-27") == pytest.approx(0.0)

        # Day 2: row +30 and the adjustment grows from -10 to -30 (change -20).
        clock[0] = _utc_sec(2026, 12, 28)
        ledger.record_realized(30.0, _ns_for_day(2026, 12, 28))
        y.YAMLSignalStrategy._apply_unattributed_gate_adjustment(s, -20.0)
        # The extra loss belongs to day 2; day 1 keeps its own -10.
        assert ledger.realized_for_day("2026-12-27") == pytest.approx(0.0)
        assert ledger.realized_for_day("2026-12-28") == pytest.approx(10.0)
        # A separate real day-2 loss is counted on day 2 in full.
        ledger.record_realized(-35.0, _ns_for_day(2026, 12, 28))
        assert ledger.realized_for_day("2026-12-28") == pytest.approx(-25.0)
    finally:
        ledger.close()


# ── JD-A-008: old checkout ledger with session_open/unresolved/any-day ──────

def _old_ledger_file(tmp_path, monkeypatch, payload=None, *, raw_text=None):
    old_root = tmp_path / "old"
    new_root = tmp_path / "new"
    monkeypatch.setattr(
        runner, "_LEGACY_DAILY_LOSS_LEDGER_DIR", str(old_root), raising=False,
    )
    monkeypatch.setenv("RTB_DAILY_LOSS_LEDGER_DIR", str(new_root))
    account = runner._DAILY_LOSS_ACCOUNT
    old_file = default_ledger_path(old_root, "testnet", account)
    old_file.parent.mkdir(parents=True)
    if raw_text is not None:
        old_file.write_text(raw_text, encoding="utf-8")
    else:
        base = {
            "schema": 1, "lane": "testnet", "account": account,
            "days": {}, "updated_at_ts": time.time(),
            "tripped_days": [], "unresolved_result_day": None,
            "declared_incidents": [], "session_open": False,
        }
        base.update(payload or {})
        old_file.write_text(json.dumps(base), encoding="utf-8")
    return old_file, account


def test_008_old_checkout_ledger_with_session_open_refuses(tmp_path, monkeypatch, capsys):
    old_file, account = _old_ledger_file(
        tmp_path, monkeypatch, {"session_open": True},
    )
    log = logging.getLogger("test")
    with pytest.raises(SystemExit) as exc:
        runner._open_daily_loss_ledger("testnet", account, log)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert str(old_file) in err
    assert "session_open" in err
    assert "carry" in err.lower() or "remov" in err.lower()
    assert old_file.exists()


def test_008_old_checkout_ledger_with_unresolved_mark_of_any_day_refuses(
    tmp_path, monkeypatch, capsys,
):
    old_file, account = _old_ledger_file(
        tmp_path, monkeypatch, {"unresolved_result_day": "2026-12-25"},
    )
    log = logging.getLogger("test")
    with pytest.raises(SystemExit) as exc:
        runner._open_daily_loss_ledger("testnet", account, log)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert str(old_file) in err
    assert "unresolved" in err.lower()
    assert "2026-12-25" in err
    assert old_file.exists()


def test_008_unreadable_old_checkout_ledger_refuses(tmp_path, monkeypatch, capsys):
    old_file, account = _old_ledger_file(
        tmp_path, monkeypatch, raw_text="{not valid json",
    )
    log = logging.getLogger("test")
    with pytest.raises(SystemExit) as exc:
        runner._open_daily_loss_ledger("testnet", account, log)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert str(old_file) in err
    assert "unreadable" in err.lower() or "could not" in err.lower()
    assert old_file.exists()


# ── JD-A-009: a booked vanished incident is not booked again; mark kept ─────

def _r3_ledger(tmp_path, clock):
    return DailyLossLedger(
        default_ledger_path(tmp_path, "testnet", "acct"),
        lane="testnet", account="acct", now_fn=lambda: clock[0],
    )


def test_009_already_booked_vanished_incident_is_not_booked_again(tmp_path, caplog):
    clock = [_utc_sec(2026, 12, 27)]
    ledger = _r3_ledger(tmp_path, clock)
    key = "vanished:2026-12-27:pos-a"
    try:
        today = ledger.utc_day_for_ts(None)
        ledger.mark_unresolved_result(today)
        assert ledger.declare_result(
            -5.0, vanished_position=True, incident_key=key,
        ) == pytest.approx(-5.0)
        assert ledger.declared_for_day(today) == pytest.approx(-5.0)
        assert ledger.unresolved_result_day is None

        # A new mark appears (another death/crash) while the same vanished
        # position is declared again: never count it twice and keep the mark.
        ledger.mark_unresolved_result(today)
        with caplog.at_level(logging.WARNING):
            effective = ledger.declare_result(
                -5.0, vanished_position=True, incident_key=key,
            )
        assert effective == 0.0
        assert ledger.declared_for_day(today) == pytest.approx(-5.0)
        assert ledger.unresolved_result_day == today
        assert any(
            "already" in rec.getMessage().lower()
            and ("mark" in rec.getMessage().lower() or "kept" in rec.getMessage().lower())
            for rec in caplog.records
        )

        # The kept mark stands for another real loss and can still be booked.
        assert ledger.declare_result(-15.0) == pytest.approx(-15.0)
        assert ledger.declared_for_day(today) == pytest.approx(-20.0)
        assert ledger.unresolved_result_day is None
    finally:
        ledger.close()


def test_009_vanished_retry_with_new_mark_does_not_double_book_in_runner(tmp_path):
    clock = [_utc_sec(2026, 12, 27)]
    ledger = _r3_ledger(tmp_path, clock)
    try:
        today = ledger.utc_day_for_ts(None)
        persisted = {"position": {"side": "LONG", "qty": 0.01}, "capital": 500.0}
        strategy = SimpleNamespace(_config=SimpleNamespace())
        ledger.mark_unresolved_result(today)
        runner._resolve_vanished_position_result(
            "mainnet", runner.RealReconciliationRefusedError,
            strategy, persisted, -5.0, ledger, today, persisted["position"],
        )
        assert ledger.declared_for_day(today) == pytest.approx(-5.0)
        assert ledger.unresolved_result_day is None

        ledger.mark_unresolved_result(today)
        runner._resolve_vanished_position_result(
            "mainnet", runner.RealReconciliationRefusedError,
            strategy, persisted, -5.0, ledger, today, persisted["position"],
        )
        assert ledger.declared_for_day(today) == pytest.approx(-5.0)
        assert ledger.unresolved_result_day == today
    finally:
        ledger.close()


def test_009_two_deaths_same_day_still_book_both(tmp_path):
    clock = [_utc_sec(2026, 12, 27)]
    ledger = _r3_ledger(tmp_path, clock)
    log = logging.getLogger("test")
    try:
        today = ledger.utc_day_for_ts(None)
        ledger.mark_unresolved_result(today)
        runner._apply_declared_daily_result(ledger, -20.0, log)
        ledger.mark_unresolved_result(today)
        runner._apply_declared_daily_result(ledger, -15.0, log)
        assert ledger.declared_for_day(today) == pytest.approx(-35.0)
        assert ledger.unresolved_result_day is None
    finally:
        ledger.close()
