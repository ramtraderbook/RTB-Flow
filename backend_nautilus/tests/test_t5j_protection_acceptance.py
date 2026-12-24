"""T5j acceptance: fast subsets of both protection generators + fault guard."""
from __future__ import annotations

import ast
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend_nautilus.tests import test_intrabar_partial_entries as h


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
    # Fallback scheduled a protective close attempt.
    assert venue.close_orders or strat._pending_intrabar_stop_exit is not None
    owner.on_stop_accepted = original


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
    assert close_max <= 2, close_max
    assert stop_max <= 4, stop_max
