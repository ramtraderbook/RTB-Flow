"""Focused regressions for the Judgment Day round-2 findings (real operation)."""
from __future__ import annotations

import json
import logging
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.run_live_nautilus as runner
import scripts.trading_supervisor as supervisor
from backend_nautilus.live.daily_loss_ledger import (
    DailyLossLedger,
    default_ledger_path,
)
from backend_nautilus.live.execution_gate import ExecutionGate
from backend_nautilus.signals import yaml_signal_strategy as y


def _ns_for_day(year: int, month: int, day: int, hour: int = 12) -> int:
    return int(datetime(year, month, day, hour, tzinfo=timezone.utc).timestamp() * 1_000_000_000)


def _utc_sec(year: int, month: int, day: int, hour: int = 12) -> float:
    return datetime(year, month, day, hour, tzinfo=timezone.utc).timestamp()


# ── JD-A-002: kept stop cancel is retried until the venue ends it ───────────

class _R2Order:
    def __init__(self, cid):
        self.client_order_id = cid
        self.is_closed = False
        self.is_reduce_only = True
        self.is_pending_cancel = False


class _R2Cache:
    def __init__(self, order):
        self.order_obj = order

    def order(self, cid):
        text = str(cid)
        if text.startswith("ClientOrderId('") and text.endswith("')"):
            text = text[len("ClientOrderId('"):-2]
        return self.order_obj if self.order_obj.client_order_id == text else None

    def orders_open(self, instrument_id=None):
        return [] if self.order_obj.is_closed else [self.order_obj]


@pytest.mark.parametrize("failure", ["refused", "lost_answer"])
def test_002_bar_close_kept_stop_cancel_retried_until_venue_ends_it(failure):
    from types import MethodType

    order = _R2Order("SL")
    calls = []
    state = {"failed": False}

    def cancel_order(obj):
        calls.append(obj.client_order_id)
        if failure == "refused" and not state["failed"]:
            state["failed"] = True
            raise TimeoutError("cancel refused")
        return True

    s = SimpleNamespace(
        _config=SimpleNamespace(live_mode=True, execution_gate=None),
        _native_bracket_exits=True,
        _sim=None,
        _instrument_id="BTCUSDT-PERP.BINANCE",
        cache=_R2Cache(order),
        cancel_order=cancel_order,
        _bracket_sl_id="SL",
        _bracket_tp1_id=None,
        _bracket_tp2_id=None,
        _current_position=None,
        _pending_native_exit=None,
        _pending_native_entry=None,
        _native_routine_cancel_ids=set(),
        _native_open_trade=None,
        _strategies={},
        _evaluation_config_cache=SimpleNamespace(is_intrabar=False),
        _last_trade_ts_ns=0,
        _last_quote_ts_ns=0,
        _last_eval_ms=0.0,
    )
    for name in (
        "_cancel_bracket_orders", "_cancel_routine_bracket_order",
        "_live_write_allowed", "_block_live_write", "_live_native_brackets_active",
        "_is_intrabar_mode",
    ):
        setattr(s, name, MethodType(getattr(y.YAMLSignalStrategy, name), s))
    if not hasattr(s, "_is_intrabar_mode"):
        s._is_intrabar_mode = lambda: False
    s._is_intrabar_mode = MethodType(
        lambda self: False, s,
    )

    y.YAMLSignalStrategy._cancel_bracket_orders(s)
    assert calls == ["SL"]
    assert y.YAMLSignalStrategy.has_open_protective_orders(s) is True
    retry_at = s.__dict__.get("_bar_close_cancel_retry_at_ms")
    assert retry_at is not None and retry_at == pytest.approx(1_000.0)

    # Before the bounded pace, no extra cancel is emitted.
    y.YAMLSignalStrategy._service_bar_close_bracket_cancel_retry(s, 500.0)
    assert calls == ["SL"]

    # At the retry slot it is tried again.
    y.YAMLSignalStrategy._service_bar_close_bracket_cancel_retry(s, 1_000.0)
    assert calls == ["SL", "SL"]
    assert y.YAMLSignalStrategy.has_open_protective_orders(s) is True

    # Once the venue reports the order ended, entries are no longer blocked.
    order.is_closed = True
    y.YAMLSignalStrategy._service_bar_close_bracket_cancel_retry(s, 3_000.0)
    assert y.YAMLSignalStrategy.has_open_protective_orders(s) is False
    assert s.__dict__.get("_bar_close_cancel_retry_at_ms") is None


# ── JD-A-003: position cap uses the highest price the order can cost ────────

@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("send_path", ["fresh", "deferred"])
def test_003_cap_uses_highest_cost_price_long_short_fresh_deferred(
    tmp_path, direction, send_path,
):
    from backend_nautilus.tests import test_verifier_round8 as R8
    from backend_nautilus.tests import test_intrabar_partial_entries as H

    s, v = R8._make(
        tmp_path, direction, eo="limit_ioc", entry=[(5, .1)], cool=10**7,
    )
    cap = 5002.0 if direction == "SHORT" else 5010.0
    gate = ExecutionGate(
        enabled=True, dry_run=False,
        max_position_usdt=cap, max_daily_loss_usdt=1_000_000.0,
        max_leverage=100, session_start_equity=100_000.0,
    )
    s._config.execution_gate = gate
    s._bridge._adapter.set("ohlcv_close", 50_001.0)
    v.run_to(1_000)
    v.price(50_000.0)
    quote_price = 50_050.0 if direction == "SHORT" else 50_000.0
    quote = SimpleNamespace(
        ts_event=(H._BASE_MS + 1_000) * 1_000_000,
        bid_price=quote_price, ask_price=quote_price,
        bid_size=1.0, ask_size=1.0,
    )
    if send_path == "fresh":
        s.on_quote_tick(quote)
        v.pump()
        s.on_trade_tick(H._trade_tick(1_000, 50_000.0))
        v.pump()
    else:
        # No prior quote -> the entry defers, then the quote flushes it.
        s.on_trade_tick(H._trade_tick(1_000, 50_000.0))
        v.pump()
        assert s._deferred_native_entry is not None
        s.on_quote_tick(quote)
        v.pump()
    if direction == "SHORT":
        assert gate.last_block_reason == "over_position_cap"
    else:
        assert gate.last_block_reason != "over_position_cap"


# ── JD-A-007: unattributed incomplete adjustment tracked by booking day ────

def _adjustment_strategy(monkeypatch, tmp_path, rows, *, ledger, state):
    s = y.YAMLSignalStrategy.__new__(y.YAMLSignalStrategy)
    gate = ExecutionGate(
        enabled=True, dry_run=False,
        max_position_usdt=100_000.0, max_daily_loss_usdt=100_000.0,
        max_leverage=100, session_start_equity=1_000.0,
        daily_loss_ledger=ledger,
    )
    start = 1_000.0
    row_total = sum(r["realized_pnl"] for r in rows)
    s.__dict__.update({
        "native_trade_history": [dict(r) for r in rows],
        "_native_trade_counter": len(rows),
        "_config": SimpleNamespace(execution_gate=gate, live_mode=True),
        "_instrument_id": None,
        "portfolio": None,
        "_native_result_incomplete_reason": None,
        "_native_current_equity": start + row_total,
        "_native_session_start_equity": start,
        "_native_peak_equity": start,
        "_native_mtm_peak_equity": start,
        "_native_ledger": SimpleNamespace(record_equity=lambda _row: None),
    })
    s._maybe_trip_gate_on_daily_loss = lambda: None

    def _sync(self, *, force=False):
        return {
            "episodes": [{
                "index": 1, "incomplete": state["incomplete"],
                "result": state["result"],
            }],
            "incomplete_reason": "unbalanced" if state["incomplete"] else None,
            "adopted_open": False, "intervened_active": False,
        }

    monkeypatch.setattr(y.YAMLSignalStrategy, "_sync_live_episode_state", _sync)

    def _project(episodes, existing, *, next_id, default_exit_reason=None):
        return [dict(r) for r in existing], next_id, {0: -10.0}

    monkeypatch.setattr(
        y.YAMLSignalStrategy, "_project_episode_rows", staticmethod(_project),
    )
    return s


def test_007_unattributed_adjustment_reverses_on_its_booking_day(monkeypatch, tmp_path):
    clock = [_utc_sec(2026, 12, 26)]
    ledger = DailyLossLedger(
        default_ledger_path(tmp_path, "testnet", "acct"),
        lane="testnet", account="acct", now_fn=lambda: clock[0],
    )
    rows = [{
        "id": 1, "status": "CLOSED", "realized_pnl": -10.0,
        "exit_time": _ns_for_day(2026, 12, 25),
        "entry_client_order_id": "E", "exit_client_order_id": "X",
    }]
    ledger.record_realized(-10.0, rows[0]["exit_time"])
    state = {"incomplete": True, "result": -5.0}
    s = _adjustment_strategy(monkeypatch, tmp_path, rows, ledger=ledger, state=state)
    start = 1_000.0
    try:
        y.YAMLSignalStrategy._reconcile_native_ledger_on_close(
            s, {"ts_event": 0}, force=True,
        )
        assert s._native_current_equity == pytest.approx(start - 15.0)
        assert ledger.realized_for_day("2026-12-26") == pytest.approx(-5.0)
        assert sum(
            d["realized_pnl_usdt"] for d in ledger.snapshot()["days"].values()
        ) == pytest.approx(s._native_current_equity - start)

        # Resolve across midnight with no row change: the release must land on
        # the day the adjustment was booked, not on the new day.
        clock[0] = _utc_sec(2026, 12, 27)
        state["incomplete"] = False
        state["result"] = -10.0
        y.YAMLSignalStrategy._reconcile_native_ledger_on_close(
            s, {"ts_event": 0}, force=True,
        )
        assert s._native_current_equity == pytest.approx(start - 10.0)
        assert ledger.realized_for_day("2026-12-25") == pytest.approx(-10.0)
        assert ledger.realized_for_day("2026-12-26") == pytest.approx(0.0)
        assert ledger.realized_for_day("2026-12-27") == pytest.approx(0.0)
        assert sum(
            d["realized_pnl_usdt"] for d in ledger.snapshot()["days"].values()
        ) == pytest.approx(s._native_current_equity - start)
    finally:
        ledger.close()


# ── JD-A-008: death marks always ask today; old checkout ledger state ───────

def test_008_a_death_mark_from_another_day_marks_today_and_asks(
    tmp_path, monkeypatch, capsys,
):
    monkeypatch.setenv("RTB_DAILY_LOSS_LEDGER_DIR", str(tmp_path / "active"))
    monkeypatch.setattr(
        runner, "_LEGACY_DAILY_LOSS_LEDGER_DIR", str(tmp_path / "old"),
        raising=False,
    )
    clock = [_utc_sec(2026, 12, 25)]
    path = default_ledger_path(tmp_path / "active", "testnet", runner._DAILY_LOSS_ACCOUNT)
    first = DailyLossLedger(
        path, lane="testnet", account=runner._DAILY_LOSS_ACCOUNT,
        now_fn=lambda: clock[0],
    )
    first.begin_session()
    first._lock.release()
    first._stop_writer()
    # Process died on D+1 before any persisted write: the file still has D.
    clock[0] = _utc_sec(2026, 12, 26)
    reopened = DailyLossLedger(
        path, lane="testnet", account=runner._DAILY_LOSS_ACCOUNT,
        now_fn=lambda: clock[0],
    )
    try:
        assert reopened.unresolved_result_day == "2026-12-26"
        # An armed start on D+1 now asks for the declaration (0 is valid).
        clock[0] = _utc_sec(2026, 12, 26)
        monkeypatch.setattr(
            runner, "_today_utc_day", lambda: "2026-12-26",
        )
        log = logging.getLogger("test")
        with pytest.raises(SystemExit) as exc:
            runner._open_daily_loss_ledger(
                "testnet", runner._DAILY_LOSS_ACCOUNT, log,
            )
    finally:
        reopened.close()


@pytest.mark.parametrize("state", ["result", "trip", "unresolved"])
def test_008_b_old_checkout_ledger_with_state_today_refuses_armed_start(
    tmp_path, monkeypatch, capsys, state,
):
    old_root = tmp_path / "old"
    new_root = tmp_path / "new"
    monkeypatch.setattr(
        runner, "_LEGACY_DAILY_LOSS_LEDGER_DIR", str(old_root), raising=False,
    )
    monkeypatch.setenv("RTB_DAILY_LOSS_LEDGER_DIR", str(new_root))
    account = runner._DAILY_LOSS_ACCOUNT
    old_file = default_ledger_path(old_root, "testnet", account)
    old_file.parent.mkdir(parents=True)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    payload = {
        "schema": 1, "lane": "testnet", "account": account,
        "days": {}, "updated_at_ts": time.time(),
        "tripped_days": [], "unresolved_result_day": None,
        "declared_incidents": [], "session_open": False,
    }
    if state == "result":
        payload["days"][today] = {
            "realized_pnl_usdt": -5.0, "declared_pnl_usdt": 0.0,
        }
    elif state == "trip":
        payload["tripped_days"] = [today]
    else:
        payload["unresolved_result_day"] = today
    old_file.write_text(json.dumps(payload), encoding="utf-8")
    log = logging.getLogger("test")
    with pytest.raises(SystemExit) as exc:
        runner._open_daily_loss_ledger("testnet", account, log)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert str(old_file) in err
    assert "carry" in err.lower() or "remov" in err.lower()
    assert old_file.exists()


def test_008_b_old_checkout_ledger_without_today_state_is_only_named(
    tmp_path, monkeypatch,
):
    old_root = tmp_path / "old"
    new_root = tmp_path / "new"
    monkeypatch.setattr(
        runner, "_LEGACY_DAILY_LOSS_LEDGER_DIR", str(old_root), raising=False,
    )
    monkeypatch.setenv("RTB_DAILY_LOSS_LEDGER_DIR", str(new_root))
    account = runner._DAILY_LOSS_ACCOUNT
    old_file = default_ledger_path(old_root, "testnet", account)
    old_file.parent.mkdir(parents=True)
    payload = {
        "schema": 1, "lane": "testnet", "account": account,
        "days": {"2026-12-25": {"realized_pnl_usdt": -5.0, "declared_pnl_usdt": 0.0}},
        "updated_at_ts": time.time(),
        "tripped_days": ["2026-12-25"],
        "unresolved_result_day": "2026-12-25",
        "declared_incidents": [], "session_open": False,
    }
    old_file.write_text(json.dumps(payload), encoding="utf-8")
    log = logging.getLogger("test")
    ledger = runner._open_daily_loss_ledger("testnet", account, log)
    try:
        assert old_file.exists()
    finally:
        ledger.close()


# ── JD-A-009: incident identity is per mark/position, never session+day ─────

def _fixed_ledger(tmp_path, clock):
    return DailyLossLedger(
        default_ledger_path(tmp_path, "testnet", "acct"),
        lane="testnet", account="acct", now_fn=lambda: clock[0],
    )


def _reconcile_strategy(ledger):
    calls = {"flat": []}
    strategy = SimpleNamespace(
        _pending_native_exit=None,
        _pending_native_exit_reason=None,
        _current_position=None,
        _native_open_trade=None,
        _native_result_incomplete_reason=None,
        _config=SimpleNamespace(execution_gate=SimpleNamespace(
            daily_loss_ledger=ledger,
        )),
        reconcile_flat_restart=lambda persisted_capital=None: calls["flat"].append(
            persisted_capital
        ),
    )
    return strategy, calls


def test_009_two_deaths_same_day_book_both(tmp_path):
    clock = [_utc_sec(2026, 12, 27)]
    ledger = _fixed_ledger(tmp_path, clock)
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


def test_009_zero_then_loss_then_new_death_books_both(tmp_path):
    clock = [_utc_sec(2026, 12, 27)]
    ledger = _fixed_ledger(tmp_path, clock)
    log = logging.getLogger("test")
    try:
        today = ledger.utc_day_for_ts(None)
        ledger.mark_unresolved_result(today)
        runner._apply_declared_daily_result(ledger, 0.0, log)
        assert ledger.unresolved_result_day is None
        ledger.mark_unresolved_result(today)
        runner._apply_declared_daily_result(ledger, -15.0, log)
        assert ledger.declared_for_day(today) == pytest.approx(-15.0)
    finally:
        ledger.close()


def test_009_two_vanished_positions_on_one_day_both_book(tmp_path):
    clock = [_utc_sec(2026, 12, 27)]
    ledger = _fixed_ledger(tmp_path, clock)
    try:
        today = ledger.utc_day_for_ts(None)
        strategy, _ = _reconcile_strategy(ledger)
        for pos, value in (
            ({"side": "LONG", "qty": 0.01, "avg_price": 50_000.0}, -10.0),
            ({"side": "SHORT", "qty": 0.02, "avg_price": 49_000.0}, -15.0),
        ):
            runner._resolve_vanished_position_result(
                "mainnet", runner.RealReconciliationRefusedError,
                strategy, {"capital": 1_000.0}, value, ledger, today, pos,
            )
        assert ledger.declared_for_day(today) == pytest.approx(-25.0)
    finally:
        ledger.close()


def test_009_same_declaration_without_new_incident_books_nothing(tmp_path):
    clock = [_utc_sec(2026, 12, 27)]
    ledger = _fixed_ledger(tmp_path, clock)
    log = logging.getLogger("test")
    try:
        today = ledger.utc_day_for_ts(None)
        ledger.mark_unresolved_result(today)
        runner._apply_declared_daily_result(ledger, -8.0, log)
        runner._apply_declared_daily_result(ledger, -8.0, log)
        runner._apply_declared_daily_result(ledger, -8.0, log)
        assert ledger.declared_for_day(today) == pytest.approx(-8.0)
        assert ledger.unresolved_result_day is None
    finally:
        ledger.close()


def test_009_refused_launch_and_retry_then_new_incident_same_day(tmp_path):
    clock = [_utc_sec(2026, 12, 27)]
    ledger = _fixed_ledger(tmp_path, clock)
    try:
        today = ledger.utc_day_for_ts(None)
        ledger.mark_unresolved_result(today)
        strategy, calls = _reconcile_strategy(ledger)
        # First launch refused before the declaration is applied: nothing booked.
        with pytest.raises(runner.RealReconciliationRefusedError):
            runner._reconcile_real_state(
                strategy,
                {"position": None, "capital": 1_000.0,
                 "recovery_status": "ambiguous"},
                portfolio_position=None,
                declared_result_usdt=-20.0,
                daily_loss_ledger=ledger,
            )
        assert ledger.declared_for_day(today) == pytest.approx(0.0)
        assert ledger.unresolved_result_day == today

        # Retry succeeds and books once.
        outcome = runner._reconcile_real_state(
            strategy,
            {"position": None, "capital": 1_000.0,
             "recovery_status": "loaded"},
            portfolio_position=None,
            declared_result_usdt=-20.0,
            daily_loss_ledger=ledger,
        )
        assert outcome["outcome"] == "fresh_start"
        assert ledger.declared_for_day(today) == pytest.approx(-20.0)
        assert calls["flat"] == [1_000.0]

        # A new death later the same day is a new incident and books again.
        ledger.mark_unresolved_result(today)
        strategy2, _ = _reconcile_strategy(ledger)
        runner._reconcile_real_state(
            strategy2,
            {"position": None, "capital": 1_000.0,
             "recovery_status": "loaded"},
            portfolio_position=None,
            declared_result_usdt=-15.0,
            daily_loss_ledger=ledger,
        )
        assert ledger.declared_for_day(today) == pytest.approx(-35.0)
    finally:
        ledger.close()


def test_009_original_vanished_retry_books_once_and_clears_restored_reason(tmp_path):
    clock = [_utc_sec(2026, 12, 27)]
    ledger = _fixed_ledger(tmp_path, clock)
    try:
        today = ledger.utc_day_for_ts(None)
        persisted_position = {"side": "LONG", "qty": 0.01, "avg_price": 50_000.0}
        strategy, _ = _reconcile_strategy(ledger)
        persisted = {
            "position": persisted_position, "capital": 1_000.0,
            "recovery_status": "loaded",
            "result_incomplete_reason": "shutdown_close_not_booked",
        }
        # Mid-trade restart refusal happens before the declaration is booked.
        with pytest.raises(runner.RealReconciliationRefusedError):
            runner._reconcile_real_state(
                strategy, persisted, portfolio_position={"side": "LONG"},
                declared_result_usdt=-9.0, daily_loss_ledger=ledger,
            )
        assert ledger.declared_for_day(today) == pytest.approx(0.0)
        # Retry with flat venue books once and clears the restored reason.
        outcome = runner._reconcile_real_state(
            strategy, persisted, portfolio_position=None,
            declared_result_usdt=-9.0, daily_loss_ledger=ledger,
        )
        assert outcome["outcome"] == "fresh_start"
        assert ledger.declared_for_day(today) == pytest.approx(-9.0)
        assert strategy._native_result_incomplete_reason is None
        assert runner._shutdown_result_incomplete_reason(strategy, None) is None
        # Same refused command repeated without a new incident books nothing.
        outcome2 = runner._reconcile_real_state(
            strategy, persisted, portfolio_position=None,
            declared_result_usdt=-9.0, daily_loss_ledger=ledger,
        )
        assert outcome2["outcome"] == "fresh_start"
        assert ledger.declared_for_day(today) == pytest.approx(-9.0)
        assert strategy._native_result_incomplete_reason is None
    finally:
        ledger.close()


def test_009_death_mark_and_vanished_same_declaration_book_once(tmp_path):
    clock = [_utc_sec(2026, 12, 27)]
    ledger = _fixed_ledger(tmp_path, clock)
    try:
        today = ledger.utc_day_for_ts(None)
        ledger.mark_unresolved_result(today)
        strategy, _ = _reconcile_strategy(ledger)
        runner._resolve_vanished_position_result(
            "mainnet", runner.RealReconciliationRefusedError,
            strategy, {"capital": 1_000.0}, -7.0, ledger, today,
            {"side": "LONG", "qty": 0.01, "avg_price": 50_000.0},
        )
        assert ledger.declared_for_day(today) == pytest.approx(-7.0)
        assert ledger.unresolved_result_day is None
        # Retrying the same vanished command books nothing.
        runner._resolve_vanished_position_result(
            "mainnet", runner.RealReconciliationRefusedError,
            strategy, {"capital": 1_000.0}, -7.0, ledger, today,
            {"side": "LONG", "qty": 0.01, "avg_price": 50_000.0},
        )
        assert ledger.declared_for_day(today) == pytest.approx(-7.0)
    finally:
        ledger.close()


# ── JD-A-015: no confirm-live-process on offline; no flatten without exposure

def test_015_no_confirm_live_process_for_offline_snapshot():
    import backend_nautilus.api.live_routes as lr

    snap = {
        "status": "offline", "mode": "testnet", "symbol": "BTCUSDT-PERP",
        "execution_venue": "binance_testnet",
        "position": {"side": "LONG"},
    }
    route_cmd = lr._flatten_command(snap, fresh=True)
    sup_cmd = supervisor._flatten_command(snap, fresh=True)
    assert "--confirm-live-process" not in route_cmd
    assert "--confirm-live-process" not in sup_cmd


def test_015_paper_session_picker_lists_unconfirmed_flat():
    source = Path(__file__).resolve().parents[2] / (
        "frontend/src/components/nautilus/compare/PaperSessionPicker.tsx"
    )
    text = source.read_text(encoding="utf-8")
    assert "unconfirmed_flat" in text


def test_015_guide_says_every_death_asks_once_for_declaration():
    guide = Path(__file__).resolve().parents[2] / "docs" / "REAL_OPERATION_GUIDE.md"
    text = guide.read_text(encoding="utf-8")
    assert "Desde el día siguiente arma sin declarar" not in text
    assert "otro día UTC" in text
    assert "--declare-daily-result" in text and "0" in text
