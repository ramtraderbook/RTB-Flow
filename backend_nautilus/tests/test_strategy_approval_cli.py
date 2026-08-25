from __future__ import annotations

import json
import sqlite3

from backend_nautilus.approval.evidence_classifier import EvidenceClass
from backend_nautilus.approval.store import ApprovalStore
from backend_nautilus.approval.terminal_verdict import TerminalVerdict, TerminalVerdictStore
from scripts.run_codex_strategy_approval import main


def _commit_terminal(db_path, *, verdict="PRODUCT_REJECTED", rejecting_gate_id="wfo"):
    approval = ApprovalStore(db_path)
    operation = approval.start("key", "candidate-1", "a" * 64)
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE campaigns (campaign_id TEXT PRIMARY KEY, status TEXT)")
        db.execute("CREATE TABLE campaign_candidates (candidate_id TEXT PRIMARY KEY, campaign_id TEXT, state TEXT, updated_at_ms INTEGER)")
        db.execute("INSERT INTO campaigns VALUES ('campaign-1', 'active')")
        db.execute("INSERT INTO campaign_candidates VALUES ('candidate-1', 'campaign-1', 'REPLAY_PASSED', 0)")
    return operation, TerminalVerdictStore(db_path).commit(TerminalVerdict(
        operation.operation_id, "candidate-1", verdict, rejecting_gate_id, None,
        "b" * 64, "a" * 64, "c" * 64, "d" * 64, "e" * 64,
        "bounded_demo", "bounded_stability_smoke", "run_wfo_nautilus.py", "none",
        False, EvidenceClass.PRODUCTIVE, 10,
    ))


def test_terminal_resume_returns_committed_receipt_without_second_advance(tmp_path, capsys):
    db_path = tmp_path / "approval.db"
    operation, receipt = _commit_terminal(db_path)

    assert main(["--db", str(db_path), "--results-root", str(tmp_path), "resume", "--operation-id", operation.operation_id]) == 0
    assert json.loads(capsys.readouterr().out) == receipt
    assert ApprovalStore(db_path).get(operation.operation_id).version == 1
    assert TerminalVerdictStore(db_path).get(operation.operation_id) == receipt


def test_approved_resume_returns_committed_receipt_without_launch_or_advance(tmp_path, capsys):
    """Spec twin: Approved resume launches nothing."""
    db_path = tmp_path / "approval.db"
    operation, receipt = _commit_terminal(
        db_path, verdict="APPROVED_FOR_PAPER", rejecting_gate_id=None,
    )
    assert receipt["verdict"] == "APPROVED_FOR_PAPER"
    assert receipt["downstream_calls"] == 0

    assert main(["--db", str(db_path), "--results-root", str(tmp_path), "resume", "--operation-id", operation.operation_id]) == 0
    assert json.loads(capsys.readouterr().out) == receipt
    assert ApprovalStore(db_path).get(operation.operation_id).version == 1
    assert TerminalVerdictStore(db_path).get(operation.operation_id) == receipt
