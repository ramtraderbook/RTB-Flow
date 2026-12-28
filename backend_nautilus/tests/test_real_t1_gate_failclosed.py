"""T1 — fail-closed entry gate, ledger persistence failure, kill-switch days
and unknown-result declaration. No network, no orders, no credentials.
"""
from __future__ import annotations

import json
import logging
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.live.daily_loss_ledger import (
    DailyLossLedger,
    default_ledger_path,
)
from backend_nautilus.live.execution_gate import ExecutionGate
from backend_nautilus.tests.test_real_t1_entry_paths import (
    _BASE_MS,
    _build_probe,
    _drive_entry,
    _gate,
)

ACCOUNT = runner._DAILY_LOSS_ACCOUNT


def _utc_day(offset_days: int = 0) -> str:
    return (
        datetime.now(timezone.utc) + timedelta(days=offset_days)
    ).strftime("%Y-%m-%d")


def _ns_for_day(day: str, hour: int = 12) -> int:
    dt = datetime.strptime(day, "%Y-%m-%d").replace(
        hour=hour, tzinfo=timezone.utc,
    )
    return int(dt.timestamp() * 1_000_000_000)


def _open_ledger(tmp_path, *, lane="mainnet", account=ACCOUNT, now_fn=time.time):
    return DailyLossLedger(
        default_ledger_path(tmp_path, lane, account),
        lane=lane, account=account, now_fn=now_fn,
    )


def _armed_gate(ledger, *, max_loss=25.0, max_position=1_000_000.0):
    return ExecutionGate(
        enabled=True, dry_run=False,
        max_position_usdt=max_position,
        max_daily_loss_usdt=max_loss,
        max_leverage=5,
        session_start_equity=10_000.0,
        daily_loss_ledger=ledger,
    )


def _open_trade(*, direction="LONG", qty=0.01, price=50_000.0):
    return {
        "status": "OPEN",
        "entry_quantity": qty,
        "entry_price": price,
        "entry_side": "BUY" if direction == "LONG" else "SELL",
    }


# ── Point 2: unknown exposure / open loss fail closed on venue lanes ──────

def test_unknown_open_loss_direction_refuses_entry_with_own_reason(tmp_path):
    ledger = _open_ledger(tmp_path)
    try:
        gate = _armed_gate(ledger, max_position=1_000_000.0)
        strat, submitted, _ = _build_probe(
            tmp_path, "unknown_dir", mode="bar_close", direction="LONG",
            entry_order="market", gate=gate, qty=0.008,
        )
        strat._native_open_trade = {
            "status": "OPEN", "entry_quantity": 0.01, "entry_price": 50_000.0,
            "entry_side": "SIDEWAYS",
        }
        _drive_entry(strat, "bar_close", "market")
        assert submitted == []
        assert gate.last_block_reason == "unknown_open_loss"
        assert strat._entry_refusals_by_reason.get("unknown_open_loss") == 1
        # Refusal is entry-only: exits / reduce-only still pass.
        assert gate.allow_exit(symbol="BTCUSDT-PERP.BINANCE") is True
        assert gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
            current_equity=10_000.0, reduce_only=True,
        ) is True
    finally:
        ledger.close()


def test_unknown_open_quantity_refuses_with_own_reason(tmp_path):
    ledger = _open_ledger(tmp_path)
    try:
        gate = _armed_gate(ledger, max_position=1_000_000.0)
        strat, submitted, _ = _build_probe(
            tmp_path, "unknown_qty", mode="bar_close", direction="LONG",
            entry_order="market", gate=gate, qty=0.008,
        )
        strat._native_open_trade = {
            "status": "OPEN", "entry_price": 50_000.0, "entry_side": "BUY",
        }
        _drive_entry(strat, "bar_close", "market")
        assert submitted == []
        assert gate.last_block_reason == "unknown_open_exposure"
    finally:
        ledger.close()


def test_unknown_open_loss_price_refuses_entry_with_own_reason(tmp_path):
    from nautilus_trader.model.enums import OrderSide
    from backend_nautilus.signals.models import SignalType

    ledger = _open_ledger(tmp_path)
    try:
        gate = _armed_gate(ledger, max_position=1_000_000.0, max_loss=2_800.0)
        strat, submitted, _ = _build_probe(
            tmp_path, "unknown_price", mode="interval", direction="LONG",
            entry_order="market", gate=gate, qty=0.008,
        )
        strat._native_open_trade = _open_trade(qty=1.0, price=52_000.0)
        # Remove every price source: no trade/quote/book price, no registry.
        strat._last_trade_price = None
        strat._last_trade_ts_ns = 0
        strat._last_quote_price = None
        strat._last_quote_ts_ns = 0
        strat._last_book_price = None
        strat._last_book_ts_ns = 0
        strat._bridge._adapter.set("ohlcv_close", None)
        sig = SimpleNamespace(
            strategy_name="unknown_price", type=SignalType.LONG,
            price=50_000.0, timestamp=_BASE_MS,
            convergence_score=1, market_mode="RANGE",
            macro_entry_decision=None, position_size_pct=1.0,
        )
        strat._deferred_native_entry = {
            "sig": sig, "side": OrderSide.BUY, "qty": 0.008,
        }
        strat._pending_native_entry = {
            "strategy_name": "unknown_price", "intended_price": 50_000.0,
            "intended_time": _BASE_MS, "intended_quantity": 0.008,
            "submit_time": _BASE_MS, "submit_price": 50_000.0,
        }
        strat._in_intrabar_trade_evaluation = True
        strat._intrabar_entry_guards_reason = lambda *_a, **_k: None
        strat._flush_deferred_native_entry(
            _BASE_MS + 10, (_BASE_MS + 10) * 1_000_000, 0.0, quotes_event=False,
        )
        assert submitted == []
        assert gate.last_block_reason == "unknown_open_loss"
    finally:
        ledger.close()


@pytest.mark.parametrize("failure", ["cache_error", "unknown_qty"])
def test_unknown_exposure_refuses_entry_and_never_opens_order(tmp_path, failure):
    ledger = _open_ledger(tmp_path)
    try:
        gate = _armed_gate(ledger, max_position=1_000_000.0)
        strat, submitted, _ = _build_probe(
            tmp_path, f"unknown_exp_{failure}", mode="bar_close", direction="LONG",
            entry_order="market", gate=gate, qty=0.008,
        )
        if failure == "cache_error":
            strat._probe_cache.raise_on_orders_open = True
        else:
            strat._native_open_trade = {
                "status": "OPEN", "entry_price": 50_000.0, "entry_side": "BUY",
            }
        _drive_entry(strat, "bar_close", "market")
        assert submitted == []
        assert gate.last_block_reason == "unknown_open_exposure"
        assert strat._entry_refusals_by_reason.get("unknown_open_exposure") == 1
    finally:
        ledger.close()


def test_paper_gate_keeps_fail_open_behaviour_on_unknown_inputs(tmp_path):
    gate = runner._build_paper_pass_through_gate(10_000.0, 5)
    strat, submitted, _ = _build_probe(
        tmp_path, "paper_unknown", mode="bar_close", direction="LONG",
        entry_order="market", gate=gate, qty=0.008,
    )
    strat._native_open_trade = {
        "status": "OPEN", "entry_quantity": 1.0, "entry_price": 52_000.0,
        "entry_side": "SIDEWAYS",
    }
    _drive_entry(strat, "bar_close", "market")
    assert len(submitted) == 1


# ── Point 3: ledger write failure stops entries and is visible ─────────────

def _strategy_with_ledger_probe(tmp_path, name, ledger, *, max_loss=1000.0):
    gate = _armed_gate(ledger, max_loss=max_loss)
    strat, submitted, _ = _build_probe(
        tmp_path, name, mode="bar_close", direction="LONG",
        entry_order="market", gate=gate, qty=0.008,
    )
    return strat, submitted, gate


def test_ledger_write_failure_blocks_entries_shows_in_snapshot_and_next_write_recovers(
    tmp_path, monkeypatch, caplog,
):
    ledger = _open_ledger(tmp_path)
    try:
        strat, submitted, gate = _strategy_with_ledger_probe(
            tmp_path, "persist_fail", ledger,
        )
        real_persist = ledger._persist
        calls = {"n": 0}

        def flaky_persist():
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("disk full")
            return real_persist()

        monkeypatch.setattr(ledger, "_persist", flaky_persist)
        # Simulate a close that books -10 USDT; the persist fails.
        today_ns = _ns_for_day(_utc_day())
        strat._record_native_equity_snapshot({
            "realized_pnl": -10.0, "ts_event": today_ns,
        })
        # Entry must be refused for the session with its own reason.
        _drive_entry(strat, "bar_close", "market")
        assert submitted == []
        assert gate.last_block_reason == "daily_loss_ledger_write_failed"
        assert strat._entry_refusals_by_reason.get(
            "daily_loss_ledger_write_failed"
        ) == 1
        # Exits / stops continue: exit gate remains open, reduce-only allowed.
        assert gate.allow_exit(symbol="BTCUSDT-PERP.BINANCE") is True
        assert gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
            current_equity=10_000.0, reduce_only=True,
        ) is True
        # Snapshot shows the persistence fault.
        publisher = runner._PublisherThread(
            strat, SimpleNamespace(get=lambda _k: None),
            SimpleNamespace(strategy="s", testnet=False, mainnet_exec=True),
            time.time(), 1000.0, "snap.json", "snap.tmp",
            execution_venue="binance_mainnet",
        )
        status = publisher._build_snapshot()["gate_status"]
        assert status["daily_loss_ledger_write_failed"] is True
        # Next write must include what was missing (-10 already in memory).
        strat._record_native_equity_snapshot({
            "realized_pnl": -15.0, "ts_event": today_ns,
        })
        assert calls["n"] == 2
        # Session latch stays closed after the later successful write.
        _drive_entry(strat, "bar_close", "market")
        assert submitted == []
        assert gate.last_block_reason == "daily_loss_ledger_write_failed"
        today = _utc_day()
        assert ledger.realized_for_day(today) == pytest.approx(-15.0)
    finally:
        ledger.close()
    # Re-open from disk: both results were persisted by the second write.
    reopened = _open_ledger(tmp_path)
    try:
        assert reopened.realized_for_day(_utc_day()) == pytest.approx(-15.0)
    finally:
        reopened.close()


# ── Point 5: kill switch by open loss is sticky per session and day-scoped
#             on restart ───────────────────────────────────────────────────

def test_open_loss_kill_switch_sticky_after_recovery_and_day_change(tmp_path):
    ledger = _open_ledger(tmp_path)
    try:
        gate = _armed_gate(ledger, max_position=1_000_000.0, max_loss=2_800.0)
        strat, submitted, _ = _build_probe(
            tmp_path, "kills", mode="bar_close", direction="LONG",
            entry_order="market", gate=gate, qty=0.008,
        )
        strat._native_open_trade = _open_trade(qty=1.0, price=52_000.0)
        base_ns = _ns_for_day(_utc_day())
        strat._last_trade_price = 49_000.0
        strat._last_trade_ts_ns = base_ns
        _drive_entry(strat, "bar_close", "market")
        assert submitted == []
        assert gate._tripped is True
        assert gate.last_block_reason == "kill_switch_triggered"
        today = _utc_day()
        assert ledger.tripped_on(today) is True

        # Open loss recovers: switch stays tripped for the session.
        strat._last_trade_price = 52_000.0
        strat._last_trade_ts_ns = base_ns + 1_000_000_000
        assert strat._native_open_loss_usdt() == pytest.approx(0.0)
        assert gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
            current_equity=10_000.0, open_loss_usdt=0.0,
            exchange_ts_ns=base_ns + 2_000_000_000,
        ) is False
        assert gate.last_block_reason == "kill_switch_triggered"
        # UTC day change inside the same session does not untrip the latch.
        next_day_ns = _ns_for_day(_utc_day(1), 0) + 10_000_000_000
        assert gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
            current_equity=10_000.0, open_loss_usdt=0.0,
            exchange_ts_ns=next_day_ns,
        ) is False
        assert gate.last_block_reason == "kill_switch_triggered"
        # But exits still pass after a trip.
        assert gate.allow_exit(symbol="BTCUSDT-PERP.BINANCE") is True
        # Snapshot exposes the trip and its UTC day for the restart guard.
        publisher = runner._PublisherThread(
            strat, SimpleNamespace(get=lambda _k: None),
            SimpleNamespace(strategy="s", testnet=False, mainnet_exec=True),
            time.time(), 1000.0, "snap.json", "snap.tmp",
            execution_venue="binance_mainnet",
        )
        status = publisher._build_snapshot()["gate_status"]
        assert status["kill_switch_tripped"] is True
        assert status["kill_switch_tripped_day"] == today
    finally:
        ledger.close()


def test_kill_switch_trip_days_recorded_and_restart_next_day_allowed(
    tmp_path, monkeypatch,
):
    ledger = _open_ledger(tmp_path, lane="testnet")
    today = _utc_day()
    try:
        gate = _armed_gate(ledger, max_position=1_000_000.0, max_loss=25.0)
        tripped = gate.check_daily_loss_and_maybe_trip(
            10_000.0, open_loss_usdt=30.0,
            exchange_ts_ns=_ns_for_day(today, 12),
        )
        assert tripped is True
        assert gate.kill_switch_tripped_day == today
        assert ledger.tripped_on(today) is True
    finally:
        ledger.close()

    # Same-day restart with the same lane/account ledger refuses to arm.
    log = logging.getLogger("test")
    monkeypatch.setenv("RTB_DAILY_LOSS_LEDGER_DIR", str(tmp_path))
    with pytest.raises(SystemExit) as exc:
        runner._open_daily_loss_ledger("testnet", ACCOUNT, log)
    assert exc.value.code == 2

    # Snapshot/recovery is day-scoped: yesterday's trip can arm today.
    state_file = tmp_path / "state.json"
    snapshot_file = tmp_path / "snapshot.json"
    snapshot_file.write_text(json.dumps({
        "status": "offline",
        "capital": 500.0,
        "position": None,
        "gate_status": {
            "enabled": False, "dry_run": False,
            "kill_switch_tripped": True,
            "kill_switch_tripped_day": _utc_day(-1),
            "utc_day": _utc_day(-1),
        },
    }), encoding="utf-8")
    recovered = runner._read_crash_recovery_state_mainnet(
        str(state_file), str(snapshot_file), 500.0,
    )
    assert recovered["kill_switch_tripped"] is True
    assert recovered["kill_switch_tripped_day"] == _utc_day(-1)
    outcome = runner._reconcile_real_state(
        _make_reconcile_strategy(), recovered, portfolio_position=None,
    )
    assert outcome["outcome"] == "fresh_start"

    # Same-day trip still refuses to arm.
    snapshot_file.write_text(json.dumps({
        "status": "offline",
        "capital": 500.0,
        "position": None,
        "gate_status": {
            "enabled": False, "dry_run": False,
            "kill_switch_tripped": True,
            "kill_switch_tripped_day": today,
            "utc_day": today,
        },
    }), encoding="utf-8")
    recovered_today = runner._read_crash_recovery_state_mainnet(
        str(state_file), str(snapshot_file), 500.0,
    )
    with pytest.raises(runner.RealReconciliationRefusedError, match="kill-switch"):
        runner._reconcile_real_state(
            _make_reconcile_strategy(), recovered_today, portfolio_position=None,
        )
    with pytest.raises(runner.TestnetReconciliationRefusedError, match="kill-switch"):
        runner._reconcile_testnet_state(
            _make_reconcile_strategy(), recovered_today, portfolio_position=None,
        )

    # Yesterday's tripped ledger day does not block today's ledger arm.
    yesterday_ledger_file = default_ledger_path(tmp_path, "testnet", ACCOUNT)
    data = json.loads(yesterday_ledger_file.read_text(encoding="utf-8"))
    data["tripped_days"] = [_utc_day(-1)]
    today_path = tmp_path / "next_day_ledger"
    data_path = default_ledger_path(today_path, "testnet", ACCOUNT)
    data_path.parent.mkdir(parents=True, exist_ok=True)
    data_path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv("RTB_DAILY_LOSS_LEDGER_DIR", str(today_path))
    opened = runner._open_daily_loss_ledger("testnet", ACCOUNT, log)
    opened.close()


def _make_reconcile_strategy(ledger=None):
    calls = {"flat_restart": [], "resume": []}
    strategy = SimpleNamespace(
        _pending_native_exit=None,
        _pending_native_exit_reason=None,
        _current_position=None,
        _native_open_trade=None,
        _calls=calls,
    )
    strategy.reconcile_flat_restart = lambda persisted_capital=None: calls[
        "flat_restart"
    ].append(persisted_capital)
    strategy.reconcile_resume = lambda position: calls["resume"].append(position)
    if ledger is not None:
        gate = _armed_gate(ledger)
        strategy._config = SimpleNamespace(execution_gate=gate)
    return strategy


# ── Point 6: unknown result after a dead process must be declared ──────────

def test_unknown_realized_result_refuses_today_and_allows_next_day(tmp_path):
    today = _utc_day()
    yesterday = _utc_day(-1)
    ledger = _open_ledger(tmp_path)
    try:
        strategy = _make_reconcile_strategy(ledger)
        persisted = {
            "position": {"side": "LONG", "qty": 0.01, "avg_price": 50_000.0},
            "capital": 500.0,
            "recovery_status": "loaded",
        }
        with pytest.raises(runner.RealReconciliationRefusedError) as exc:
            runner._reconcile_real_state(
                strategy, persisted, portfolio_position=None,
                daily_loss_ledger=ledger,
            )
        message = str(exc.value)
        assert "unknown" in message.lower()
        assert "--declare-daily-result" in message
        assert strategy._calls["flat_restart"] == []
        assert ledger.unresolved_result_day == today
    finally:
        ledger.close()

    # Same-day retry remains refused.
    ledger = _open_ledger(tmp_path)
    try:
        strategy = _make_reconcile_strategy(ledger)
        persisted = {
            "position": {"side": "LONG", "qty": 0.01, "avg_price": 50_000.0},
            "capital": 500.0, "recovery_status": "loaded",
        }
        with pytest.raises(runner.RealReconciliationRefusedError):
            runner._reconcile_real_state(
                strategy, persisted, portfolio_position=None,
                daily_loss_ledger=ledger,
            )
    finally:
        ledger.close()

    # An earlier-day unresolved mark now asks today too (0 is valid).
    next_day_file = tmp_path / "next_day"
    data_path = default_ledger_path(next_day_file, "mainnet", ACCOUNT)
    data_path.parent.mkdir(parents=True, exist_ok=True)
    data_path.write_text(json.dumps({
        "schema": 1, "lane": "mainnet", "account": ACCOUNT,
        "days": {}, "updated_at_ts": time.time(),
        "tripped_days": [], "unresolved_result_day": yesterday,
        "declared_incidents": [], "session_open": False,
    }), encoding="utf-8")
    ledger_next = DailyLossLedger(
        data_path, lane="mainnet", account=ACCOUNT,
    )
    try:
        assert ledger_next.unresolved_result_day == ledger_next.utc_day_for_ts(None)
        strategy = _make_reconcile_strategy(ledger_next)
        persisted = {
            "position": {"side": "LONG", "qty": 0.01, "avg_price": 50_000.0},
            "capital": 500.0, "recovery_status": "loaded",
        }
        outcome = runner._reconcile_real_state(
            strategy, persisted, portfolio_position=None,
            daily_loss_ledger=ledger_next, declared_result_usdt=0.0,
        )
        assert outcome["outcome"] == "fresh_start"
        assert strategy._calls["flat_restart"] == [500.0]
    finally:
        ledger_next.close()


@pytest.mark.parametrize("lane", ["mainnet", "testnet"])
def test_declared_result_lowers_budget_and_is_recorded(tmp_path, lane):
    ledger = _open_ledger(tmp_path, lane=lane)
    try:
        today = _utc_day()
        strategy = _make_reconcile_strategy(ledger)
        persisted = {
            "position": {"side": "LONG", "qty": 0.01, "avg_price": 50_000.0},
            "capital": 500.0, "recovery_status": "loaded",
        }
        reconcile = (
            runner._reconcile_real_state if lane == "mainnet"
            else runner._reconcile_testnet_state
        )
        outcome = reconcile(
            strategy, persisted, portfolio_position=None,
            declared_result_usdt=-10.0, daily_loss_ledger=ledger,
        )
        assert outcome["outcome"] == "fresh_start"
        assert ledger.declared_for_day(today) == pytest.approx(-10.0)
        assert ledger.used_loss(today) == pytest.approx(10.0)
        assert ledger.remaining(today, 25.0) == pytest.approx(15.0)
        assert strategy._calls["flat_restart"] == [500.0]
    finally:
        ledger.close()


def test_declared_positive_result_cannot_increase_budget(tmp_path):
    ledger = _open_ledger(tmp_path)
    try:
        today = _utc_day()
        ledger.record_realized(-5.0, _ns_for_day(today))
        before = ledger.remaining(today, 25.0)
        ledger.mark_unresolved_result(today)
        ledger.declare_result(+50.0, _ns_for_day(today))
        assert ledger.remaining(today, 25.0) == pytest.approx(before)
        ledger.mark_unresolved_result(today)
        ledger.declare_result(-10.0, _ns_for_day(today))
        assert ledger.remaining(today, 25.0) == pytest.approx(before - 10.0)
    finally:
        ledger.close()


def test_declare_daily_result_cli_option_and_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(
        sys, "argv",
        ["run_live_nautilus.py", "--strategy", "s", "--real",
         "--declare-daily-result", "-12.5"],
    )
    args = runner.parse_args()
    assert args.declare_daily_result == pytest.approx(-12.5)

    monkeypatch.setattr(
        sys, "argv",
        ["run_live_nautilus.py", "--strategy", "s", "--real"],
    )
    assert runner.parse_args().declare_daily_result is None

    ledger = _open_ledger(tmp_path)
    try:
        log = logging.getLogger("test")
        ledger.mark_unresolved_result(_utc_day())
        runner._apply_declared_daily_result(ledger, -12.5, log)
        assert ledger.declared_for_day(_utc_day()) == pytest.approx(-12.5)
        with pytest.raises(SystemExit):
            runner._apply_declared_daily_result(ledger, float("nan"), log)
    finally:
        ledger.close()


def test_runner_ledger_refuses_unresolved_today_unless_declared(
    tmp_path, monkeypatch, capsys,
):
    ledger = _open_ledger(tmp_path, lane="testnet")
    today = _utc_day()
    try:
        ledger.mark_unresolved_result(today)
    finally:
        ledger.close()
    monkeypatch.setenv("RTB_DAILY_LOSS_LEDGER_DIR", str(tmp_path))
    log = logging.getLogger("test")
    with pytest.raises(SystemExit) as exc:
        runner._open_daily_loss_ledger("testnet", ACCOUNT, log)
    assert exc.value.code == 2
    assert "--declare-daily-result" in capsys.readouterr().err
    opened = runner._open_daily_loss_ledger(
        "testnet", ACCOUNT, log, declared_result_usdt=-5.0,
    )
    try:
        assert opened.unresolved_result_day == today
    finally:
        opened.close()


def test_refused_diagnostic_is_day_scoped_on_restart(tmp_path):
    today = _utc_day()
    yesterday = _utc_day(-1)
    strategy = _make_reconcile_strategy()
    with pytest.raises(runner.RealReconciliationRefusedError):
        runner._reconcile_real_state(
            strategy,
            {"position": None, "capital": 500.0,
             "recovery_status": "refused", "refused_day": today},
            portfolio_position=None,
        )
    outcome = runner._reconcile_real_state(
        _make_reconcile_strategy(),
        {"position": None, "capital": 500.0,
         "recovery_status": "refused", "refused_day": yesterday},
        portfolio_position=None,
    )
    assert outcome["outcome"] == "fresh_start"
