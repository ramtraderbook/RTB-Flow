"""T1/S4 — persisted UTC-day daily-loss ledger, exposure cap, reduce-only refusal.

No network, no orders, no credentials. All state lives under tmp_path.
"""
from __future__ import annotations

import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.live.daily_loss_ledger import (
    DailyLossLedger,
    DailyLossLedgerFuture,
    DailyLossLedgerLocked,
    DailyLossLedgerUnreadable,
    default_ledger_path,
)
from backend_nautilus.live.execution_gate import ExecutionGate
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy


def _utc(year, month, day, hour=12, minute=0) -> float:
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc).timestamp()


def _ns(ts_s: float) -> int:
    return int(ts_s * 1_000_000_000)


def _open(path, lane="testnet", account="acct", clock=None):
    return DailyLossLedger(
        path, lane=lane, account=account,
        now_fn=(lambda: clock[0]) if clock is not None else time.time,
    )


# ── persistence across restarts / session ids ───────────────────────────────

def test_ledger_persists_realized_across_restarts_and_includes_open_loss(tmp_path):
    clock = [_utc(2026, 12, 25, 10)]
    path = default_ledger_path(tmp_path, "testnet", "acct")
    with _open(path, clock=clock) as l1:
        l1.record_realized(-10.0, _ns(_utc(2026, 12, 25, 10, 30)))
        assert l1.used_loss("2026-12-25", open_loss_usdt=5.0) == pytest.approx(15.0)
        assert l1.remaining("2026-12-25", 25.0, open_loss_usdt=5.0) == pytest.approx(10.0)
    # Simulated restart / new session id: same lane+account file.
    clock[0] = _utc(2026, 12, 25, 11)
    with _open(path, clock=clock) as l2:
        assert l2.realized_for_day("2026-12-25") == pytest.approx(-10.0)
        assert l2.used_loss("2026-12-25", open_loss_usdt=20.0) == pytest.approx(30.0)


def test_lanes_and_accounts_are_separate(tmp_path):
    clock = [_utc(2026, 12, 25, 10)]
    p_test = default_ledger_path(tmp_path, "testnet", "acct")
    p_main = default_ledger_path(tmp_path, "mainnet", "acct")
    p_other = default_ledger_path(tmp_path, "testnet", "other")
    assert len({p_test, p_main, p_other}) == 3
    with _open(p_test, "testnet", "acct", clock) as t:
        t.record_realized(-20.0, _ns(_utc(2026, 12, 25, 10)))
    with _open(p_main, "mainnet", "acct", clock) as m:
        assert m.realized_for_day("2026-12-25") == 0.0
    with _open(p_other, "testnet", "other", clock) as o:
        assert o.realized_for_day("2026-12-25") == 0.0


def test_ledger_writes_atomically_without_temp_leftovers(tmp_path):
    clock = [_utc(2026, 12, 25, 10)]
    path = default_ledger_path(tmp_path, "testnet", "acct")
    with _open(path, clock=clock) as l:
        l.record_realized(-1.0, _ns(_utc(2026, 12, 25, 10)))
    names = sorted(p.name for p in path.parent.iterdir())
    assert not [n for n in names if n.endswith(".tmp")]
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["lane"] == "testnet" and data["account"] == "acct"
    assert data["days"]["2026-12-25"]["realized_pnl_usdt"] == pytest.approx(-1.0)


@pytest.mark.parametrize("kind", ["unreadable", "wrong_lane", "future_day", "future_ts"])
def test_ledger_refuses_bad_files(tmp_path, kind):
    clock = [_utc(2026, 12, 25, 10)]
    path = default_ledger_path(tmp_path, "testnet", "acct")
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "unreadable":
        path.write_text("{not json", encoding="utf-8")
        expected = DailyLossLedgerUnreadable
    elif kind == "wrong_lane":
        path.write_text(json.dumps({
            "schema": 1, "lane": "mainnet", "account": "acct", "days": {},
            "updated_at_ts": clock[0],
        }), encoding="utf-8")
        expected = DailyLossLedgerUnreadable
    elif kind == "future_day":
        path.write_text(json.dumps({
            "schema": 1, "lane": "testnet", "account": "acct",
            "days": {"2999-01-01": {
                "realized_pnl_usdt": -5.0, "declared_pnl_usdt": 0.0,
            }},
            "tripped_days": [], "unresolved_result_day": None,
            "declared_incidents": [], "session_open": False,
            "updated_at_ts": clock[0],
        }), encoding="utf-8")
        expected = DailyLossLedgerFuture
    else:
        path.write_text(json.dumps({
            "schema": 1, "lane": "testnet", "account": "acct", "days": {},
            "tripped_days": [], "unresolved_result_day": None,
            "declared_incidents": [], "session_open": False,
            "updated_at_ts": clock[0] + 3600,
        }), encoding="utf-8")
        expected = DailyLossLedgerFuture
    with pytest.raises(expected):
        _open(path, clock=clock)


def test_second_session_same_lane_is_refused_by_lock(tmp_path):
    clock = [_utc(2026, 12, 25, 10)]
    path = default_ledger_path(tmp_path, "mainnet", "acct")
    with _open(path, "mainnet", "acct", clock):
        with pytest.raises(DailyLossLedgerLocked):
            _open(path, "mainnet", "acct", clock)


def test_runner_ledger_helper_refuses_unreadable_future_or_locked(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RTB_DAILY_LOSS_LEDGER_DIR", str(tmp_path))
    account = runner._DAILY_LOSS_ACCOUNT
    log = logging.getLogger("test")
    path = default_ledger_path(tmp_path, "testnet", account)
    path.parent.mkdir(parents=True, exist_ok=True)

    path.write_text("{bad", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        runner._open_daily_loss_ledger("testnet", account, log)
    assert exc.value.code == 2
    assert "daily-loss ledger refused" in capsys.readouterr().err

    path.write_text(json.dumps({
        "schema": 1, "lane": "testnet", "account": account,
        "days": {"2999-01-01": {
            "realized_pnl_usdt": -1.0, "declared_pnl_usdt": 0.0,
        }},
        "tripped_days": [], "unresolved_result_day": None,
        "declared_incidents": [], "session_open": False,
        "updated_at_ts": time.time(),
    }), encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        runner._open_daily_loss_ledger("testnet", account, log)
    assert exc.value.code == 2
    assert "daily-loss ledger refused" in capsys.readouterr().err

    # locked by a live owner
    path.unlink()
    owner = _open(path, "testnet", account)
    try:
        with pytest.raises(SystemExit) as exc:
            runner._open_daily_loss_ledger("testnet", account, log)
        assert exc.value.code == 2
        assert "locked" in capsys.readouterr().err
    finally:
        owner.close()


# ── UTC-day / midnight rule ─────────────────────────────────────────────────

def test_crossing_midnight_rule(tmp_path):
    clock = [_utc(2026, 12, 25, 23, 0)]
    path = default_ledger_path(tmp_path, "testnet", "acct")
    with _open(path, clock=clock) as l:
        l.record_realized(-10.0, _ns(_utc(2026, 12, 25, 23, 59)))
        # New UTC day with the position still open: yesterday's realized result
        # stays on yesterday's day; today's budget counts the OPEN loss only.
        clock[0] = _utc(2026, 12, 26, 0, 1)
        assert l.used_loss("2026-12-25", 0.0) == pytest.approx(10.0)
        assert l.used_loss("2026-12-26", open_loss_usdt=3.0) == pytest.approx(3.0)
        # Closing after midnight books the realized result to the close's UTC day.
        l.record_realized(-3.0, _ns(_utc(2026, 12, 26, 0, 5)))
        assert l.used_loss("2026-12-26", 0.0) == pytest.approx(3.0)
        assert l.used_loss("2026-12-25", 0.0) == pytest.approx(10.0)
    # Reopen on the new day succeeds and keeps both buckets.
    with _open(path, clock=clock) as l2:
        assert l2.realized_for_day("2026-12-25") == pytest.approx(-10.0)
        assert l2.realized_for_day("2026-12-26") == pytest.approx(-3.0)


def test_midnight_gate_does_not_use_yesterdays_realized_loss(tmp_path):
    clock = [_utc(2026, 12, 25, 23, 0)]
    path = default_ledger_path(tmp_path, "mainnet", "acct")
    with _open(path, "mainnet", "acct", clock) as ledger:
        ledger.record_realized(-20.0, _ns(_utc(2026, 12, 25, 23, 30)))
        clock[0] = _utc(2026, 12, 26, 0, 1)
        gate = ExecutionGate(
            enabled=True, dry_run=False,
            max_position_usdt=1000.0, max_daily_loss_usdt=25.0, max_leverage=5,
            session_start_equity=1000.0, daily_loss_ledger=ledger,
        )
        # 20 yesterday + 3 open loss today is fine; today has only 3 used.
        assert gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
            current_equity=1000.0, open_loss_usdt=3.0,
            exchange_ts_ns=_ns(_utc(2026, 12, 26, 0, 2)),
        ) is True
        # 26 open loss today crosses max 25.
        assert gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
            current_equity=1000.0, open_loss_usdt=26.0,
            exchange_ts_ns=_ns(_utc(2026, 12, 26, 0, 3)),
        ) is False
        assert gate._tripped is True


# ── gate semantics: blocks entries only, no disk per decision ───────────────

def test_daily_loss_limit_blocks_entries_never_exits_or_reduce_only(tmp_path):
    clock = [_utc(2026, 12, 25, 10)]
    path = default_ledger_path(tmp_path, "mainnet", "acct")
    with _open(path, "mainnet", "acct", clock) as ledger:
        ledger.record_realized(-30.0, _ns(_utc(2026, 12, 25, 10)))
        gate = ExecutionGate(
            enabled=True, dry_run=False,
            max_position_usdt=100.0, max_daily_loss_usdt=25.0, max_leverage=5,
            session_start_equity=1000.0, daily_loss_ledger=ledger,
        )
        assert gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
            current_equity=1000.0,
            exchange_ts_ns=_ns(_utc(2026, 12, 25, 10)),
        ) is False
        assert gate.last_block_reason == "kill_switch_triggered"
        # Exits / protection are never blocked by the daily-loss trip.
        assert gate.allow_exit(symbol="BTCUSDT-PERP.BINANCE") is True
        assert gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
            current_equity=1000.0, reduce_only=True,
        ) is True


def test_allow_entry_decisions_do_not_touch_disk(tmp_path, monkeypatch):
    clock = [_utc(2026, 12, 25, 10)]
    path = default_ledger_path(tmp_path, "testnet", "acct")
    with _open(path, "testnet", "acct", clock) as ledger:
        ledger.record_realized(-10.0, _ns(_utc(2026, 12, 25, 10)))
        monkeypatch.setattr(
            ledger, "_persist",
            lambda: (_ for _ in ()).throw(AssertionError("disk access per decision")),
        )
        gate = ExecutionGate(
            enabled=True, dry_run=False,
            max_position_usdt=1000.0, max_daily_loss_usdt=25.0, max_leverage=5,
            session_start_equity=1000.0, daily_loss_ledger=ledger,
        )
        for _ in range(50):
            assert gate.allow_entry(
                symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
                current_equity=1000.0, open_loss_usdt=5.0,
                exchange_ts_ns=_ns(_utc(2026, 12, 25, 10)),
            ) is True


# ── position limit: open exposure + working entries + new order ─────────────

def test_position_limit_counts_existing_exposure_and_never_blocks_reduce_only():
    gate = ExecutionGate(
        enabled=True, dry_run=False,
        max_position_usdt=100.0, max_daily_loss_usdt=25.0, max_leverage=5,
        session_start_equity=1000.0,
    )
    # Existing 80 + new 30 > 100 -> blocked even though 30 alone <= 100.
    assert gate.allow_entry(
        symbol="BTCUSDT-PERP.BINANCE", notional_usdt=30.0, leverage=1,
        current_equity=1000.0, existing_exposure_usdt=80.0,
    ) is False
    assert gate.last_block_reason == "over_position_cap"
    # Exact boundary allowed.
    assert gate.allow_entry(
        symbol="BTCUSDT-PERP.BINANCE", notional_usdt=30.0, leverage=1,
        current_equity=1000.0, existing_exposure_usdt=70.0,
    ) is True
    # Reduce-only is never blocked by the position cap.
    assert gate.allow_entry(
        symbol="BTCUSDT-PERP.BINANCE", notional_usdt=500.0, leverage=1,
        current_equity=1000.0, existing_exposure_usdt=500.0, reduce_only=True,
    ) is True


def test_strategy_helpers_compute_open_loss_and_exposure_with_working_entries():
    s = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    s._bridge = None
    s._last_trade_price = 45000.0
    s._last_trade_ts_ns = _ns(_utc(2026, 12, 25, 10))
    s._current_position = None
    s._native_open_trade = {
        "status": "OPEN", "entry_quantity": 0.002, "entry_price": 50000.0,
        "entry_side": "BUY",
    }
    s._deferred_native_entry = {"qty": 0.001, "limit_price": 50000.0}
    s._limit_entry = None
    s._pending_native_entry = None
    assert s._native_open_exposure_usdt() == pytest.approx(90.0)
    assert s._native_open_loss_usdt() == pytest.approx(10.0)
    # 90 open + 50 working deferred entry.
    assert s._native_gate_existing_exposure_usdt() == pytest.approx(140.0)


# ── realized results with fees/funding booked through strategy delta ────────

def test_strategy_equity_snapshot_books_realized_net_delta_to_ledger(tmp_path):
    clock = [_utc(2026, 12, 25, 10)]
    path = default_ledger_path(tmp_path, "testnet", "acct")
    with _open(path, "testnet", "acct", clock) as ledger:
        gate = ExecutionGate(
            enabled=True, dry_run=False,
            max_position_usdt=100.0, max_daily_loss_usdt=25.0, max_leverage=5,
            session_start_equity=1000.0, daily_loss_ledger=ledger,
        )
        s = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
        s._config = SimpleNamespace(live_mode=False, execution_gate=gate)
        s._native_last_realized_pnl = 0.0
        s._native_current_equity = 1000.0
        s._native_peak_equity = 1000.0
        s._native_mtm_peak_equity = 1000.0
        s._native_position_snapshot_fired = False
        s._native_ledger = SimpleNamespace(record_equity=lambda _row: None)
        ts = _ns(_utc(2026, 12, 25, 10))
        # realized_pnl is net of commissions (and booked funding when present).
        s._record_native_equity_snapshot({"realized_pnl": -8.0, "ts_event": ts})
        s._record_native_equity_snapshot({"realized_pnl": -20.0, "ts_event": ts})
        assert ledger.realized_for_day("2026-12-25") == pytest.approx(-20.0)
        assert s._native_current_equity == pytest.approx(980.0)


# ── snapshot fields ─────────────────────────────────────────────────────────

def test_snapshot_exposes_daily_loss_used_remaining_day_exposure_and_limit(tmp_path):
    clock = [_utc(2026, 12, 25, 10)]
    path = default_ledger_path(tmp_path, "mainnet", "acct")
    with _open(path, "mainnet", "acct", clock) as ledger:
        ledger.record_realized(-10.0, _ns(_utc(2026, 12, 25, 10)))
        gate = ExecutionGate(
            enabled=True, dry_run=False,
            max_position_usdt=100.0, max_daily_loss_usdt=25.0, max_leverage=5,
            session_start_equity=1000.0, daily_loss_ledger=ledger,
        )
        strategy = SimpleNamespace(
            _sim=None,
            _native_current_equity=990.0,
            native_trades_for_metrics=lambda: [],
            _current_position=None,
            signals=[],
            _last_trade_ts_ns=_ns(_utc(2026, 12, 25, 10)),
            _native_gate_existing_exposure_usdt=lambda: 60.0,
            _config=SimpleNamespace(execution_gate=gate),
        )
        registry = SimpleNamespace(get=lambda _k: None)
        args = SimpleNamespace(strategy="s", testnet=False, mainnet_exec=True)
        pub = runner._PublisherThread(
            strategy, registry, args, time.time(), 1000.0, "snap.json", "snap.tmp",
            execution_venue="binance_mainnet",
        )
        status = pub._build_snapshot()["gate_status"]
        assert status["utc_day"] == "2026-12-25"
        assert status["daily_loss_used_usdt"] == pytest.approx(10.0)
        assert status["daily_loss_remaining_usdt"] == pytest.approx(15.0)
        assert status["max_daily_loss_usdt"] == pytest.approx(25.0)
        assert status["exposure_usdt"] == pytest.approx(60.0)
        assert status["position_limit_usdt"] == pytest.approx(100.0)


def test_paper_gate_stays_pass_through_and_has_no_ledger(tmp_path):
    gate = runner._build_paper_pass_through_gate(1000.0, 5)
    assert gate.daily_loss_ledger is None
    assert gate.allow_entry(
        symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
        current_equity=1000.0, existing_exposure_usdt=0.0,
    ) is True


# ── mainnet refuses MAINNET_USE_REDUCE_ONLY=false for every strategy ────────

def test_mainnet_refuses_reduce_only_false_for_non_maker_strategy(tmp_path, monkeypatch, capsys):
    from backend_nautilus.tests.test_mainnet_execution_gate import (
        _positive_sessions, _write_evidence,
    )

    sessions = _positive_sessions(1)
    sessions[0]["strategy"] = "s"
    sessions[0]["strategy_yaml_sha256"] = "a" * 64
    evidence = _write_evidence(tmp_path, sessions)
    for key, value in {
        "BINANCE_API_KEY": "fake-key",
        "BINANCE_API_SECRET": "fake-secret",
        "MAINNET_EXEC_ENABLED": "true",
        "MAINNET_EXEC_DRY_RUN": "false",
        "MAINNET_EVIDENCE_PATH": str(evidence),
        "MAINNET_MIN_TESTNET_SESSIONS": "1",
        "MAINNET_CONFIRM_TOKEN": "fake-token",
        "MAINNET_USE_REDUCE_ONLY": "false",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", "s", "--real",
        "--session-id", "m1", "--confirm-mainnet", "fake-token",
    ])
    monkeypatch.setattr(runner, "_load_dotenv", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "_check_mainnet_testnet_key_collision", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "_find_strategy_file", lambda *_a, **_k: "fake.yaml")
    import backend_nautilus.signals.strategy_loader as loader
    # Empty maker_strategies proves the refusal is not maker-only.
    monkeypatch.setattr(
        loader, "load_loaded_strategy",
        lambda *_a, **_k: SimpleNamespace(strategies={}, sha256="a" * 64),
    )
    monkeypatch.setattr(runner, "_intrabar_run_requires_native_brackets", lambda *_a, **_k: False)
    monkeypatch.setattr(runner, "_reject_replay_only_depth_live", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "_reject_intrabar_depth_lane_live", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "_required_depth_actors_live", lambda *_a, **_k: ())
    monkeypatch.setattr(runner, "_reject_intrabar_evaluation_live", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "_check_live_feed_coverage", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "_check_latency_receipt", lambda *_a, **_k: None)
    monkeypatch.setattr(runner, "_check_robustness_receipt", lambda *_a, **_k: None)
    monkeypatch.setattr(
        runner, "_require_flat_live_venue",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("network touched")),
    )
    with pytest.raises(SystemExit) as exc:
        runner.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "MAINNET_USE_REDUCE_ONLY=false is refused" in err
