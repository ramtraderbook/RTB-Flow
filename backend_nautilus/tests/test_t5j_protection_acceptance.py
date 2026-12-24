"""T5j acceptance: fast subsets of both protection generators + fault guard."""
from __future__ import annotations

import ast
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend_nautilus.tests._t5k_fault_guard import (  # noqa: F401
    _t5k_no_swallowed_protection_faults,
)

from backend_nautilus.tests import test_intrabar_partial_entries as h


@pytest.mark.allows_protection_fault
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_protection_callback_fault_logs_once_and_falls_back(tmp_path, caplog, direction):
    """R1: a defect in protection handling never escapes nor leaves no attempt."""
    strat, venue, _ = h._build(
        tmp_path, f"t5j_guard_{direction}", entry_order="market",
        direction=direction, live=True,
    )
    entry = h._place_entry(strat, venue, entry_order="market")
    venue.fill_order(entry, float(entry.quantity), 50_000.0, 1500)
    stop = venue.active_stops()[0]

    owner = strat._protection_owner()
    original = owner.on_stop_accepted

    def boom(cid):
        raise RuntimeError("injected protection defect")

    owner.on_stop_accepted = boom
    with caplog.at_level(logging.CRITICAL):
        venue.accept(stop, 1520)  # must not raise out of on_order_accepted
    criticals = [r for r in caplog.records if r.levelno >= logging.CRITICAL]
    assert len(criticals) == 1
    assert "protection handler failed" in criticals[0].getMessage()
    assert owner.faults and len(owner.faults) == 1
    assert owner.fault_count == 1
    assert owner.last_fault["label"] == "on_order_accepted"
    assert owner.last_fault["type"] == "RuntimeError"
    # Fallback scheduled a protective close attempt.
    assert venue.close_orders or strat._pending_intrabar_stop_exit is not None
    owner.on_stop_accepted = original


@pytest.mark.allows_protection_fault
def test_faults_bounded_count_last_and_logged_once_per_position(tmp_path, caplog):
    strat, venue, _ = h._build(
        tmp_path, "t5k_fault_bounds", entry_order="market",
        direction="LONG", live=True,
    )
    owner = strat._protection_owner()
    with caplog.at_level(logging.CRITICAL):
        for index in range(25):
            owner.record_fault(f"boom{index}", RuntimeError(f"fault-{index}"))
    criticals = [
        r for r in caplog.records
        if r.levelno >= logging.CRITICAL and "protection handler failed" in r.getMessage()
    ]
    assert len(criticals) == 1, [r.getMessage() for r in criticals]
    assert owner.fault_count == 25
    assert 0 < len(owner.faults) < 25
    assert len(owner.faults) <= 10
    assert owner.last_fault["message"] == "fault-24"
    status = strat.protection_fault_status()
    assert status["count"] == 25
    assert status["last"]["message"] == "fault-24"
    # A new position re-arms the one CRITICAL per position, keeping the
    # per-session count and last fault.
    event = venue._position_event(3000, "POS-2", 0.1, 0.1, 50_000.0)
    strat.on_position_opened(event)
    assert owner.fault_logged is False
    with caplog.at_level(logging.CRITICAL):
        owner.record_fault("new-position", RuntimeError("fault-new"))
    criticals = [
        r for r in caplog.records
        if r.levelno >= logging.CRITICAL and "protection handler failed" in r.getMessage()
    ]
    assert len(criticals) == 2
    assert owner.fault_count == 26


@pytest.mark.allows_protection_fault
def test_service_corrective_and_last_price_fallback_are_guarded(tmp_path):
    strat, venue, _ = h._build(
        tmp_path, "t5k_guard_service", entry_order="market",
        direction="LONG", live=True,
    )
    owner = strat._protection_owner()

    def boom(*args, **kwargs):
        raise RuntimeError("injected corrective fault")

    original_service = owner._service_corrective
    owner._service_corrective = boom
    try:
        owner.on_trade_tick(h._BASE_MS + 2_000, 50_000.0)
    finally:
        owner._service_corrective = original_service
    assert owner.fault_count >= 1
    assert any(str(exc) == "injected corrective fault" for exc in owner.faults)

    strat2, _, _ = h._build(
        tmp_path, "t5k_guard_fallback", entry_order="market",
        direction="LONG", live=True,
    )
    owner2 = strat2._protection_owner()

    def boom_price():
        raise RuntimeError("injected fallback fault")

    owner2._last_price_fallback = boom_price
    owner2.pending_stop_exit = {"stop": 49_000.0, "ts_event": 0}
    owner2._dispatch_scheduled_close(h._BASE_MS + 2_000 / 1000.0, 0.0)
    assert owner2.fault_count >= 1
    assert any(str(exc) == "injected fallback fault" for exc in owner2.faults)


def _parse_verifier_output(stdout: str):
    total_line = next(l for l in stdout.splitlines() if l.startswith("TOTAL "))
    totals = ast.literal_eval(total_line.split(" ", 2)[2])
    burst_line = next(l for l in stdout.splitlines() if "close burst max" in l)
    parts = burst_line.split("|")
    close_max = int(parts[1].split("max")[-1].strip())
    stop_max = int(parts[2].split("max")[-1].strip())
    return totals, close_max, stop_max


def _run_verifier(n, tmp_path):
    root = Path(__file__).resolve().parents[2]
    script = Path(__file__).with_name("_t5j_venue_sim.py")
    tmp = tmp_path / "venue"
    tmp.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [sys.executable, "-B", str(script), str(root), str(tmp), str(n)],
        capture_output=True, text=True, timeout=900,
    )
    assert proc.returncode == 0, proc.stderr
    return _parse_verifier_output(proc.stdout)


def test_verifier_simulator_fast_subset(tmp_path):
    n = int(os.environ.get("RTB_T5J_VERIFIER_N", "25"))
    totals, close_max, stop_max = _run_verifier(n, tmp_path)
    forbidden = [
        "EXC", "UNCOVERED_END", "ORPHAN_ORDER", "STUCK_PENDING", "STUCK_STATE_FLAT",
        "LEDGER_QTY", "LEDGER_FEE", "LEDGER_OPEN_ROW", "TARGETS_EXCEED",
        "two_market_closes_live", "double_close", "REVERSED",
    ]
    bad = {k: v for k, v in totals.items() if any(f in k for f in forbidden)}
    assert not bad, totals
    assert close_max <= 3, close_max
    assert stop_max <= 4, stop_max


def _parse_verifier_round3_output(stdout: str):
    total_line = next(l for l in stdout.splitlines() if l.startswith("TOTAL "))
    totals = ast.literal_eval(total_line.split(" ", 2)[2])
    burst_line = next(l for l in stdout.splitlines() if "close burst max" in l)
    parts = burst_line.split("|")
    close_max = int(parts[1].split("max")[-1].strip())
    stop_max = int(parts[2].split("max")[-1].strip())
    return totals, close_max, stop_max


def _run_verifier_round3(n, tmp_path):
    root = Path(__file__).resolve().parents[2]
    script = Path(__file__).with_name("_t8_venue_sim3.py")
    tmp = tmp_path / "venue3"
    tmp.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [sys.executable, "-B", str(script), str(root), str(tmp), str(n)],
        capture_output=True, text=True, timeout=900,
    )
    assert proc.returncode == 0, proc.stderr
    return _parse_verifier_round3_output(proc.stdout)


def test_verifier_round3_simulator_fast_subset(tmp_path):
    """Fast subset of the third verifier simulator (heavier faults)."""
    n = int(os.environ.get("RTB_T8_VERIFIER_N", "15"))
    totals, close_max, stop_max = _run_verifier_round3(n, tmp_path)
    forbidden = [
        "EXC", "UNCOVERED_END", "ORPHAN_ORDER", "STUCK_PENDING",
        "STUCK_STATE_FLAT", "LEDGER_QTY", "LEDGER_FEE", "LEDGER_OPEN_ROW",
        "TARGETS_EXCEED", "two_market_closes_live", "double_close", "REVERSED",
        "OWNER_FAULT", "SWALLOWED",
    ]
    bad = {k: v for k, v in totals.items() if any(f in k for f in forbidden)}
    assert not bad, totals
    assert close_max <= 3, close_max
    assert stop_max <= 4, stop_max
