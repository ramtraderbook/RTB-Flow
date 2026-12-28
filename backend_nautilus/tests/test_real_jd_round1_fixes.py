"""Focused regressions for the Judgment Day round-1 real-operation findings."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import scripts.derive_mainnet_evidence as deriver
import scripts.run_live_nautilus as runner
from backend_nautilus.live.daily_loss_ledger import DailyLossLedger, default_ledger_path
from backend_nautilus.live.execution_gate import (
    ExecutionGate,
    assert_mainnet_safe,
    validate_mainnet_evidence,
)
from backend_nautilus.signals import yaml_signal_strategy as y


def _ns_for_day(year: int, month: int, day: int, hour: int = 12) -> int:
    return int(datetime(year, month, day, hour, tzinfo=timezone.utc).timestamp() * 1_000_000_000)


# ── JD-A-001: mainnet FOK/IOC needs native brackets ─────────────────────────

@pytest.mark.parametrize("entry_order", ["limit_fok", "limit_ioc"])
def test_001_mainnet_bar_close_tif_without_native_brackets_is_refused(
    monkeypatch, capsys, entry_order,
):
    loaded = SimpleNamespace(strategies={"s": SimpleNamespace(
        name="probe",
        evaluation=SimpleNamespace(mode="bar_close", interval_seconds=None),
        execution=SimpleNamespace(entry_order=entry_order, max_slippage_bps=10),
    )})
    with pytest.raises(SystemExit) as exc:
        runner._reject_intrabar_evaluation_live(
            loaded, mainnet=True, native_brackets=False,
            mainnet_native_protection_enabled=True,
        )
    assert exc.value.code == 2
    assert "native bracket" in capsys.readouterr().err.lower()
    # With native brackets the same combination is accepted.
    runner._reject_intrabar_evaluation_live(
        loaded, mainnet=True, native_brackets=True,
        mainnet_native_protection_enabled=True,
    )


# ── JD-A-002: keep the working stop until a live close fills ────────────────

def test_002_live_bar_close_native_brackets_keeps_stop_until_close_fills():
    s = y.YAMLSignalStrategy.__new__(y.YAMLSignalStrategy)
    cancelled, closed = [], []
    s.__dict__.update({
        "_config": SimpleNamespace(live_mode=True),
        "_native_bracket_exits": True,
        "_sim": None,
        "_maker_drain": None,
        "_instrument_id": "BTCUSDT-PERP.BINANCE",
        "_current_position": None,
        "_native_open_trade": None,
        "_pending_native_exit": None,
        "_pending_native_exit_reason": None,
        "_limit_entry": None,
    })
    s._has_venue_protection = lambda: True
    s._cancel_bracket_orders = lambda *a, **k: cancelled.append(1)
    s.close_all_positions = lambda _iid: closed.append(1) or False
    s._is_intrabar_mode = lambda: False
    s._live_intrabar_protection_active = lambda: False

    ok = y.YAMLSignalStrategy._submit_native_exit_raw(
        s, y.ExitSignal("max_hold_time", 50_000.0), 50_000.0, 1_000.0,
    )
    assert ok is True
    assert closed == [1]
    # The close was refused; the venue stop must still be working.
    assert cancelled == []


# ── JD-A-003: position cap uses the worst price sent ───────────────────────

def test_003_immediate_ioc_cap_uses_worst_price(tmp_path):
    from backend_nautilus.tests import _t9_live_venue_double as D
    from backend_nautilus.tests import test_verifier_round8 as R8
    from backend_nautilus.tests import test_intrabar_partial_entries as H

    s, v = R8._make(
        tmp_path, "LONG", eo="limit_ioc", entry=[(5, .1)], cool=10**7,
    )
    # qty=0.1, signal price 50k => 5000 USDT; worst 10 bps => 50,050 => 5005.
    gate = ExecutionGate(
        enabled=True, dry_run=False,
        max_position_usdt=5002.0, max_daily_loss_usdt=1_000_000.0,
        max_leverage=100, session_start_equity=100_000.0,
    )
    s._config.execution_gate = gate
    s._bridge._adapter.set("ohlcv_close", 50_001.0)
    v.run_to(1_000)
    v.price(50_000.0)
    # Make the quote book fresh at the decision timestamp so the entry takes
    # the immediate submission path (not the deferred recheck path).
    s.on_quote_tick(H._quote(1_000, 50_000.0))
    v.pump()
    s.on_trade_tick(H._trade_tick(1_000, 50_000.0))
    v.pump()
    assert not [o for o in v.o.values() if o["k"] == "LIMIT" and not o["r"]], (
        "the cap was checked on the signal price instead of the worst limit price"
    )
    assert gate.last_block_reason == "over_position_cap"


# ── JD-A-004: bar-close real venue entry hold on venue-net mismatch ─────────

def _bar_close_strategy(venue_net, trade=None):
    s = y.YAMLSignalStrategy.__new__(y.YAMLSignalStrategy)
    s.__dict__.update({
        "_config": SimpleNamespace(live_mode=True, execution_gate=None),
        "_instrument_id": "BTCUSDT-PERP.BINANCE",
        "portfolio": SimpleNamespace(net_position=lambda _iid: venue_net),
        "_current_position": None,
        "_native_open_trade": trade,
        "_pending_native_entry": None,
        "_pending_native_entry_reason": None,
        "_pending_native_exit": None,
        "_native_brackets_start_blocked": False,
        "_live_reported_foreign_net": 0.0,
    })
    s._live_native_brackets_active = lambda: False
    s._is_intrabar_mode = lambda: False
    s._live_intrabar_protection_active = lambda: False
    s._live_venue_net = lambda: venue_net
    return s


def test_004_bar_close_blocks_entry_when_venue_net_is_not_bots(monkeypatch):
    monkeypatch.setattr(y, "_refusal_should_emit", lambda *a, **k: False)
    sig = SimpleNamespace(strategy_name="probe")
    # Bot flat, manual venue position.
    s = _bar_close_strategy(0.05)
    assert y.YAMLSignalStrategy._native_entry_blocked_at_start(s, sig) is True
    # Bot LONG 0.01, manual add makes venue 0.05.
    trade = {"status": "OPEN", "entry_quantity": 0.01, "entry_side": "BUY"}
    s = _bar_close_strategy(0.05, trade=trade)
    assert y.YAMLSignalStrategy._native_entry_blocked_at_start(s, sig) is True
    # Same account net as the bot: allowed.
    s = _bar_close_strategy(0.01, trade=trade)
    assert y.YAMLSignalStrategy._native_entry_blocked_at_start(s, sig) is False


# ── JD-A-007: late correction goes to its corrected row's UTC day ───────────

def _late_correction_strategy(monkeypatch, tmp_path, rows, *, old_pnl, new_pnl, new_exit_time=None):
    now = [datetime(2026, 12, 27, 12, tzinfo=timezone.utc).timestamp()]
    ledger = DailyLossLedger(
        default_ledger_path(tmp_path, "testnet", "acct"),
        lane="testnet", account="acct", now_fn=lambda: now[0],
    )
    ledger.record_realized(old_pnl[0], rows[0]["exit_time"])
    ledger.record_realized(old_pnl[1], rows[1]["exit_time"])
    gate = ExecutionGate(
        enabled=True, dry_run=False,
        max_position_usdt=100_000.0, max_daily_loss_usdt=100_000.0,
        max_leverage=100, session_start_equity=1_000.0,
        daily_loss_ledger=ledger,
    )
    s = y.YAMLSignalStrategy.__new__(y.YAMLSignalStrategy)
    s.__dict__.update({
        "native_trade_history": [dict(r) for r in rows],
        "_native_trade_counter": 2,
        "_config": SimpleNamespace(execution_gate=gate, live_mode=True),
        "_instrument_id": None,
        "portfolio": None,
        "_native_result_incomplete_reason": None,
        "_native_current_equity": 1_000.0 + old_pnl[0] + old_pnl[1],
        "_native_session_start_equity": 1_000.0,
        "_native_peak_equity": 1_000.0,
        "_native_mtm_peak_equity": 1_000.0,
        "_native_ledger": SimpleNamespace(record_equity=lambda _row: None),
    })
    s._maybe_trip_gate_on_daily_loss = lambda: None

    def _sync(self, *, force=False):
        return {"episodes": [], "incomplete_reason": None,
                "adopted_open": False, "intervened_active": False}

    monkeypatch.setattr(y.YAMLSignalStrategy, "_sync_live_episode_state", _sync)

    def _project(episodes, existing, *, next_id, default_exit_reason=None):
        out = [dict(r) for r in existing]
        out[0]["realized_pnl"] = new_pnl
        if new_exit_time is not None:
            out[0]["exit_time"] = new_exit_time
        return out, next_id, {}

    monkeypatch.setattr(
        y.YAMLSignalStrategy, "_project_episode_rows", staticmethod(_project),
    )
    return s, ledger


def test_007_late_correction_books_to_the_corrected_rows_day(monkeypatch, tmp_path):
    rows = [
        {"id": 1, "status": "CLOSED", "realized_pnl": -10.0,
         "exit_time": _ns_for_day(2026, 12, 25)},
        {"id": 2, "status": "CLOSED", "realized_pnl": -5.0,
         "exit_time": _ns_for_day(2026, 12, 26)},
    ]
    s, ledger = _late_correction_strategy(
        monkeypatch, tmp_path, rows, old_pnl=(-10.0, -5.0), new_pnl=-20.0,
    )
    try:
        y.YAMLSignalStrategy._reconcile_native_ledger_on_close(
            s, {"ts_event": 0}, force=True,
        )
        # Day 1 was corrected from -10 to -20; day 2 stays -5.
        assert ledger.realized_for_day("2026-12-25") == pytest.approx(-20.0)
        assert ledger.realized_for_day("2026-12-26") == pytest.approx(-5.0)
    finally:
        ledger.close()


def test_007_late_correction_with_unknown_day_counts_a_loss_today(monkeypatch, tmp_path):
    rows = [
        {"id": 1, "status": "CLOSED", "realized_pnl": -10.0,
         "exit_time": _ns_for_day(2026, 12, 25)},
        {"id": 2, "status": "CLOSED", "realized_pnl": -5.0,
         "exit_time": _ns_for_day(2026, 12, 26)},
    ]
    s, ledger = _late_correction_strategy(
        monkeypatch, tmp_path, rows, old_pnl=(-10.0, -5.0), new_pnl=-20.0,
        new_exit_time=0,
    )
    try:
        y.YAMLSignalStrategy._reconcile_native_ledger_on_close(
            s, {"ts_event": 0}, force=True,
        )
        # Unknown corrected row: the loss (-10) counts today (2026-12-27),
        # never the latest closed row's day.
        assert ledger.realized_for_day("2026-12-27") == pytest.approx(-10.0)
        assert ledger.realized_for_day("2026-12-25") == pytest.approx(-10.0)
        assert ledger.realized_for_day("2026-12-26") == pytest.approx(-5.0)
    finally:
        ledger.close()


# ── JD-A-008: incomplete flat result keeps the ledger open mark ─────────────

def test_008_incomplete_flat_result_keeps_ledger_mark():
    strategy = SimpleNamespace(
        _shutdown_close_needs_booking=lambda: False,
        _native_result_incomplete_reason="unexplained_result",
    )
    reason = runner._shutdown_result_incomplete_reason(strategy, None)
    assert reason == "unexplained_result"
    assert runner._shutdown_result_incomplete_reason(strategy, "other") == "other"
    assert runner._shutdown_result_incomplete_reason(
        SimpleNamespace(_native_result_incomplete_reason=None), None,
    ) is None


# ── JD-A-009: declarations are booked once per incident ─────────────────────

def _incident_ledger(tmp_path):
    now = [datetime(2026, 12, 27, 12, tzinfo=timezone.utc).timestamp()]
    return DailyLossLedger(
        default_ledger_path(tmp_path, "testnet", "acct"),
        lane="testnet", account="acct", now_fn=lambda: now[0],
    )


def test_009_declaration_ignored_without_incident_and_clears_mark_once(tmp_path):
    log = logging.getLogger("test")
    ledger = _incident_ledger(tmp_path)
    try:
        today = ledger.utc_day_for_ts(None)
        # No unresolved mark and no vanished position: not booked.
        runner._apply_declared_daily_result(ledger, -5.0, log)
        assert ledger.declared_for_day(today) == pytest.approx(0.0)
        # With the unresolved mark: booked once and mark cleared in the write.
        ledger.mark_unresolved_result(today)
        runner._apply_declared_daily_result(ledger, -5.0, log)
        assert ledger.declared_for_day(today) == pytest.approx(-5.0)
        assert ledger.unresolved_result_day is None
        # A retry without a new mark does not book the same loss again.
        runner._apply_declared_daily_result(ledger, -5.0, log)
        assert ledger.declared_for_day(today) == pytest.approx(-5.0)
    finally:
        ledger.close()


def test_009_vanished_position_declaration_is_booked_once_per_incident(tmp_path):
    ledger = _incident_ledger(tmp_path)
    try:
        today = ledger.utc_day_for_ts(None)
        ledger.mark_unresolved_result(today)
        ledger.declare_result(-3.0)
        persisted = {"position": {"side": "LONG", "qty": 0.01}, "capital": 500.0}
        strategy = SimpleNamespace(_config=SimpleNamespace())
        for _ in range(2):
            runner._resolve_vanished_position_result(
                "mainnet", runner.RealReconciliationRefusedError,
                strategy, persisted, -5.0, ledger, today, persisted["position"],
            )
        # The vanished incident added -5 once on top of the prior -3.
        assert ledger.declared_for_day(today) == pytest.approx(-8.0)
    finally:
        ledger.close()


# ── JD-A-012: evidence carries and matches strategy identity ────────────────

def _evidence_snapshot(strategy="strat_a", sha="a" * 64, **overrides):
    base = {
        "status": "offline",
        "mode": "testnet",
        "session_id": "s1",
        "pnl_total": 10.0,
        "heartbeat_ts": int(datetime.now(timezone.utc).timestamp() * 1000),
        "gate_status": {"enabled": True, "dry_run": False},
        "execution_venue": "binance_testnet",
        "strategy": strategy,
        "strategy_yaml_sha256": sha,
        "trade_history": [
            {"status": "CLOSED", "entry_order_id": "ve", "exit_order_id": "vx"}
        ],
    }
    base.update(overrides)
    return base


def _write_snap(root, sid, snap):
    d = root / sid
    d.mkdir(parents=True, exist_ok=True)
    (d / "snapshot.json").write_text(json.dumps(snap), encoding="utf-8")


def test_012_derived_evidence_carries_strategy_and_hash(tmp_path):
    root = tmp_path / "sessions"
    _write_snap(root, "s1", _evidence_snapshot("strat_a", "a" * 64))
    evidence, _, _, n = deriver.build_evidence(root)
    assert n == 1
    entry = evidence["sessions"][0]
    assert entry["strategy"] == "strat_a"
    assert entry["strategy_yaml_sha256"] == "a" * 64

    out = tmp_path / "evidence.json"
    out.write_text(json.dumps(evidence), encoding="utf-8")
    assert validate_mainnet_evidence(
        str(out), 1, strategy="strat_a", strategy_yaml_sha256="a" * 64,
    ) is True
    assert validate_mainnet_evidence(
        str(out), 1, strategy="strat_b", strategy_yaml_sha256="a" * 64,
    ) is False
    assert validate_mainnet_evidence(
        str(out), 1, strategy="strat_a", strategy_yaml_sha256="b" * 64,
    ) is False


def test_012_entry_without_strategy_identity_never_counts(tmp_path):
    root = tmp_path / "sessions"
    snap = _evidence_snapshot()
    del snap["strategy"]
    del snap["strategy_yaml_sha256"]
    _write_snap(root, "s1", snap)
    evidence, _, _, n = deriver.build_evidence(root)
    assert n == 0 and evidence["sessions"] == []

    path = tmp_path / "legacy.json"
    path.write_text(json.dumps({"sessions": [{
        "session_id": "s1", "net_pnl_usdt": 10.0,
        "ended_at": datetime.now(timezone.utc).isoformat(),
        "mode": "testnet", "execution_venue": "binance_testnet",
        "venue_order_ids": ["ve", "vx"],
    }]}), encoding="utf-8")
    assert validate_mainnet_evidence(
        str(path), 1, strategy="strat_a", strategy_yaml_sha256="a" * 64,
    ) is False


def test_012_launcher_assert_mainnet_safe_requires_selected_strategy_identity(
    monkeypatch, tmp_path,
):
    monkeypatch.setenv("MAINNET_EXEC_ENABLED", "true")
    path = tmp_path / "evidence.json"
    path.write_text(json.dumps({"sessions": [{
        "session_id": "s1", "net_pnl_usdt": 10.0,
        "ended_at": datetime.now(timezone.utc).isoformat(),
        "mode": "testnet", "execution_venue": "binance_testnet",
        "venue_order_ids": ["ve", "vx"],
        "strategy": "strat_a", "strategy_yaml_sha256": "a" * 64,
    }]}), encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        assert_mainnet_safe(
            SimpleNamespace(value="LIVE"), str(path), 1,
            strategy="strat_b", strategy_yaml_sha256="b" * 64,
        )
    assert exc.value.code == 2
    assert_mainnet_safe(
        SimpleNamespace(value="LIVE"), str(path), 1,
        strategy="strat_a", strategy_yaml_sha256="a" * 64,
    )


# ── JD-A-015: flatten only for a venue execution lane ───────────────────────

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from unittest.mock import patch  # noqa: E402


def _sessions_list(tmp_path, sessions):
    import backend_nautilus.api.live_routes as mod
    app = FastAPI()
    app.include_router(mod.router)
    root = tmp_path / "sessions"
    for sid, payload in sessions.items():
        _write_snap(root, sid, payload)
    with patch.object(mod, "_SESSIONS_DIR", root), \
         patch.object(mod, "_SNAPSHOT_FILE", tmp_path / "none.json"):
        with TestClient(app) as client:
            return client.get("/api/nautilus/live/sessions").json()


@pytest.mark.parametrize("venue,mode", [
    (None, "testnet"),
    ("simulated", "testnet"),
    ("simulated", "paper"),
    ("unknown", "testnet"),
])
def test_015_no_flatten_command_for_simulated_sessions(tmp_path, venue, mode):
    snap = {
        "status": "running", "mode": mode, "symbol": "BTCUSDT-PERP",
        "heartbeat_ts": 1_000_000, "position": {"side": "LONG", "entry_price": 1.0},
    }
    if venue is not None:
        snap["execution_venue"] = venue
    entry = _sessions_list(tmp_path, {"paper-live": snap})[0]
    assert entry["possible_open_position"] is True
    assert entry["flatten_command"] is None


def test_015_flatten_command_follows_execution_venue_not_mode(tmp_path):
    base = {
        "status": "running", "symbol": "BTCUSDT-PERP",
        "heartbeat_ts": 1_000_000,
        "position": {"side": "LONG", "entry_price": 1.0},
    }
    t = _sessions_list(tmp_path / "t", {
        "t": {**base, "mode": "paper", "execution_venue": "binance_testnet"},
    })[0]
    assert "scripts/flatten_venue.py" in t["flatten_command"]
    assert "--mainnet" not in t["flatten_command"]
    m = _sessions_list(tmp_path / "m", {
        "m": {**base, "mode": "testnet", "execution_venue": "binance_mainnet"},
    })[0]
    assert "scripts/flatten_venue.py" in m["flatten_command"]
    assert "--mainnet" in m["flatten_command"]
