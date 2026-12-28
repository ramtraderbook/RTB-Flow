"""Minor Judgment Day round-1 findings for real operation (items 1..10).

All state lives under tmp_path; no network, no orders, no credentials.
"""
from __future__ import annotations

import json
import logging
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.live.daily_loss_ledger import (
    DailyLossLedger,
    DailyLossLedgerLocked,
    DailyLossLedgerUnreadable,
    default_ledger_path,
)
from backend_nautilus.live.execution_gate import ExecutionGate


def _utc(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> float:
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc).timestamp()


def _ns(ts_s: float) -> int:
    return int(ts_s * 1_000_000_000)


# ── 1. Guide: crash protection and daily-limit timing ────────────────────────

def test_guide_states_crash_protection_only_with_native_brackets_and_limit_timing():
    guide = Path(__file__).resolve().parents[2] / "docs" / "REAL_OPERATION_GUIDE.md"
    text = guide.read_text(encoding="utf-8")
    lowered = text.lower()
    assert "solo con native brackets" in lowered
    assert "sin native brackets" in lowered
    assert "no hay stop en el venue" in lowered
    assert "flatten_venue.py" in lowered
    assert "no cierra la posición" in lowered
    assert "cada entrada" in lowered
    assert "cada cierre" in lowered


# ── 3. Ledger day only across UTC midnight ───────────────────────────────────

def test_ledger_limit_uses_only_the_ledger_utc_day_across_midnight(tmp_path):
    clock = [_utc(2026, 12, 25, 23, 0)]
    path = default_ledger_path(tmp_path, "mainnet", "acct")
    with DailyLossLedger(
        path, lane="mainnet", account="acct", now_fn=lambda: clock[0],
    ) as ledger:
        ledger.record_realized(-20.0, _ns(_utc(2026, 12, 25, 23, 30)))
        clock[0] = _utc(2026, 12, 26, 0, 1)
        ledger.record_realized(-6.0, _ns(_utc(2026, 12, 26, 0, 5)))
        ts_next = _ns(_utc(2026, 12, 26, 0, 6))

        gate = ExecutionGate(
            enabled=True, dry_run=False,
            max_position_usdt=1_000.0, max_daily_loss_usdt=25.0, max_leverage=5,
            session_start_equity=1_000.0, daily_loss_ledger=ledger,
        )
        # Session cumulative loss is 26, but today's ledger loss is only 6.
        assert gate.allow_entry(
            symbol="BTCUSDT-PERP.BINANCE", notional_usdt=10.0, leverage=1,
            current_equity=974.0, open_loss_usdt=0.0, exchange_ts_ns=ts_next,
        ) is True
        assert gate._tripped is False
        assert ledger.tripped_on("2026-12-26") is False

        gate2 = ExecutionGate(
            enabled=True, dry_run=False,
            max_position_usdt=1_000.0, max_daily_loss_usdt=25.0, max_leverage=5,
            session_start_equity=1_000.0, daily_loss_ledger=ledger,
        )
        assert gate2.check_daily_loss_and_maybe_trip(
            974.0, open_loss_usdt=0.0, exchange_ts_ns=ts_next,
        ) is False
        assert gate2._tripped is False
        assert ledger.tripped_on("2026-12-26") is False


# ── 4. Strict ledger fields ──────────────────────────────────────────────────

@pytest.mark.parametrize("mutate", ["empty_today_entry", "missing_session_open"])
def test_parseable_ledger_missing_field_refuses_to_arm(
    tmp_path, monkeypatch, capsys, mutate,
):
    monkeypatch.setenv("RTB_DAILY_LOSS_LEDGER_DIR", str(tmp_path))
    monkeypatch.setattr(runner, "_DAILY_LOSS_LEDGER_DIR", str(tmp_path), raising=False)
    account = runner._DAILY_LOSS_ACCOUNT
    path = default_ledger_path(tmp_path, "testnet", account)
    seed = DailyLossLedger(path, lane="testnet", account=account)
    today = seed.utc_day_for_ts(None)
    seed.record_realized(-1.0, time.time_ns())
    seed.close()

    data = json.loads(path.read_text(encoding="utf-8"))
    if mutate == "empty_today_entry":
        data["days"][today] = {}
    else:
        data.pop("session_open")
    path.write_text(json.dumps(data), encoding="utf-8")

    log = logging.getLogger("test")
    with pytest.raises(SystemExit) as exc:
        runner._open_daily_loss_ledger("testnet", account, log)
    assert exc.value.code == 2
    assert "daily-loss ledger refused" in capsys.readouterr().err


def test_ledger_wrong_session_open_type_is_unreadable(tmp_path):
    path = default_ledger_path(tmp_path, "testnet", "acct")
    seed = DailyLossLedger(path, lane="testnet", account="acct")
    seed.record_realized(-1.0, time.time_ns())
    seed.close()
    data = json.loads(path.read_text(encoding="utf-8"))
    data["session_open"] = "no"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(DailyLossLedgerUnreadable):
        DailyLossLedger(path, lane="testnet", account="acct")


# ── 5. Lock kept when the writer does not drain ──────────────────────────────

def test_close_keeps_exclusive_lock_when_writer_does_not_stop(
    tmp_path, monkeypatch, caplog,
):
    path = default_ledger_path(tmp_path, "testnet", "acct")
    ledger = DailyLossLedger(path, lane="testnet", account="acct")
    ledger.begin_session()
    original_stop = ledger._stop_writer
    monkeypatch.setattr(ledger, "_stop_writer", lambda *a, **k: False)
    try:
        with caplog.at_level(logging.CRITICAL):
            ledger.close()
        assert "lock" in caplog.text.lower()
        assert "process ends" in caplog.text.lower()
        with pytest.raises(DailyLossLedgerLocked):
            DailyLossLedger(path, lane="testnet", account="acct")
    finally:
        monkeypatch.setattr(ledger, "_stop_writer", original_stop)
        original_stop()
        ledger._lock.release()


# ── 6. Mainnet latency receipt requires generated_at ─────────────────────────

def test_mainnet_latency_receipt_without_generated_at_is_refused(tmp_path, monkeypatch):
    root = tmp_path / "latency"
    run_dir = root / "momentum_long_2026-01-01_2026-01-31"
    run_dir.mkdir(parents=True)
    summary = {
        "meta": {"strategy": "momentum_long"},
        "verdict": {"passes_latency_gate": True},
    }
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    monkeypatch.setenv("LATENCY_RECEIPT_REQUIRE_GENERATED_AT", "0")

    with pytest.raises(runner.LatencyReceiptError):
        runner._check_latency_receipt(
            "momentum_long", results_root=str(root), lane="mainnet-exec",
            now=time.time(),
        )

    # A valid generated_at still passes on mainnet.
    summary["meta"]["generated_at"] = datetime.now(timezone.utc).isoformat()
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    runner._check_latency_receipt(
        "momentum_long", results_root=str(root), lane="mainnet-exec",
        now=time.time(),
    )


# ── 7. Layering refused on mainnet even with the override ────────────────────

@pytest.mark.parametrize("mode", ["on_change", "bar_close"])
def test_layering_refused_on_mainnet_even_with_screening_override(
    tmp_path, monkeypatch, capsys, mode,
):
    import scripts.run_live_nautilus as live
    from backend_nautilus.tests.test_live_l2_paper_depth import _write_intrabar_yaml

    name = f"minor_mainnet_layering_{mode}"
    _write_intrabar_yaml(tmp_path, name, ["layering_signal"], mode=mode)
    monkeypatch.setattr(live, "_load_dotenv", lambda root: None)
    monkeypatch.setenv("MAINNET_NATIVE_PROTECTION_ENABLED", "true")
    for boundary in (
        "_check_live_feed_coverage", "_precheck_market_data_or_exit",
        "_build_actors_and_strategy",
    ):
        monkeypatch.setattr(
            live, boundary,
            lambda *a, **k: pytest.fail("crossed the refusal"),
        )
    monkeypatch.setattr(sys, "argv", [
        "run_live_nautilus.py", "--strategy", name,
        "--strategies-dir", str(tmp_path), "--session-id", "minor-lay",
        "--real", "--allow-screening-depth-live",
    ])
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "depth" in err.lower()
    assert "mainnet" in err.lower()


# ── 8. Unresolved mark carries the UTC day the session died ──────────────────

def test_unresolved_mark_carries_death_day_and_next_day_arms(
    tmp_path, monkeypatch, capsys,
):
    monkeypatch.setenv("RTB_DAILY_LOSS_LEDGER_DIR", str(tmp_path))
    monkeypatch.setattr(runner, "_DAILY_LOSS_LEDGER_DIR", str(tmp_path), raising=False)
    account = runner._DAILY_LOSS_ACCOUNT
    path = default_ledger_path(tmp_path, "testnet", account)
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)
    clock = [yesterday.timestamp()]

    first = DailyLossLedger(
        path, lane="testnet", account=account, now_fn=lambda: clock[0],
    )
    first.begin_session()
    died_day = first.utc_day_for_ts(None)
    first._lock.release()
    first._stop_writer()

    log = logging.getLogger("test")
    with pytest.raises(SystemExit) as exc:
        runner._open_daily_loss_ledger("testnet", account, log)
    assert exc.value.code == 2
    opened = runner._open_daily_loss_ledger(
        "testnet", account, log, declared_result_usdt=0.0,
    )
    try:
        assert opened.unresolved_result_day == opened.utc_day_for_ts(None)
        runner._apply_declared_daily_result(opened, 0.0, log)
        assert opened.unresolved_result_day is None
    finally:
        opened.close()


# ── 9. Supervisor reads the mainnet native-protection setting ────────────────

def test_supervisor_reads_native_protection_fail_closed_and_passes_it(
    tmp_path, monkeypatch,
):
    import scripts.trading_supervisor as ts
    from backend_nautilus.tests.test_intrabar_evaluation import _write_yaml

    name = "minor_sup_native"
    _write_yaml(tmp_path, name, evaluation={"mode": "interval", "interval_seconds": 0.5})

    def node():
        spec = ts.NodeSpec(
            name="n", strategy=name, session_id="s", venv_python="/fake/python",
            extra_args=[
                "--strategies-dir", str(tmp_path), "--real", "--session-id", "s",
            ],
        )
        return ts.NodeSupervisor(
            spec, str(tmp_path), spawn_fn=lambda cmd: None,
            read_snapshot_fn=lambda path: None,
        )

    monkeypatch.setenv("MAINNET_NATIVE_PROTECTION_ENABLED", " TRUE ")
    cmd = node()._build_cmd()
    assert "--real" in cmd

    for raw in ("false", "1", "true-ish", ""):
        monkeypatch.setenv("MAINNET_NATIVE_PROTECTION_ENABLED", raw)
        with pytest.raises(ValueError, match="mainnet"):
            node()._build_cmd()
    monkeypatch.delenv("MAINNET_NATIVE_PROTECTION_ENABLED", raising=False)
    with pytest.raises(ValueError, match="mainnet"):
        node()._build_cmd()


# ── 10. One ledger directory per machine, legacy checkout named ──────────────

def test_ledger_dir_is_per_machine_with_env_override(tmp_path, monkeypatch):
    monkeypatch.delenv("RTB_DAILY_LOSS_LEDGER_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(runner.os, "name", "nt")
    assert runner._daily_loss_ledger_dir() == str(
        tmp_path / "local" / "RTB-Flow" / "daily_loss_ledger"
    )
    monkeypatch.setenv("RTB_DAILY_LOSS_LEDGER_DIR", str(tmp_path / "own"))
    assert runner._daily_loss_ledger_dir() == str(tmp_path / "own")


def test_old_checkout_ledger_is_named_not_moved(
    tmp_path, monkeypatch, caplog, capsys,
):
    old_root = tmp_path / "old_place"
    new_root = tmp_path / "new_place"
    monkeypatch.setattr(runner, "_DAILY_LOSS_LEDGER_DIR", str(tmp_path / "unused"), raising=False)
    monkeypatch.setattr(
        runner, "_LEGACY_DAILY_LOSS_LEDGER_DIR", str(old_root), raising=False,
    )
    monkeypatch.setenv("RTB_DAILY_LOSS_LEDGER_DIR", str(new_root))
    account = runner._DAILY_LOSS_ACCOUNT
    old_file = default_ledger_path(old_root, "testnet", account)
    old_file.parent.mkdir(parents=True)
    old_text = json.dumps({
        "schema": 1, "lane": "testnet", "account": account,
        "days": {"2026-12-25": {"realized_pnl_usdt": -5.0, "declared_pnl_usdt": 0.0}},
        "tripped_days": [], "unresolved_result_day": None,
        "session_open": False, "updated_at_ts": time.time(),
    })
    old_file.write_text(old_text, encoding="utf-8")

    log = logging.getLogger("test")
    with caplog.at_level(logging.WARNING):
        ledger = runner._open_daily_loss_ledger("testnet", account, log)
    try:
        combined = caplog.text + capsys.readouterr().err
        assert str(old_file) in combined
        assert old_file.read_text(encoding="utf-8") == old_text
    finally:
        ledger.close()


def test_unwritable_ledger_directory_refuses_armed_start(
    tmp_path, monkeypatch, capsys,
):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    monkeypatch.setattr(runner, "_DAILY_LOSS_LEDGER_DIR", str(tmp_path / "unused"), raising=False)
    monkeypatch.setenv("RTB_DAILY_LOSS_LEDGER_DIR", str(blocker / "sub"))
    log = logging.getLogger("test")
    try:
        ledger = runner._open_daily_loss_ledger("testnet", runner._DAILY_LOSS_ACCOUNT, log)
    except SystemExit as exc:
        assert exc.code == 2
        assert "daily-loss ledger refused" in capsys.readouterr().err
    else:
        ledger.close()
        pytest.fail("unwritable ledger directory was accepted")
