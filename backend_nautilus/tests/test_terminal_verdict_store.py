import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from backend_nautilus.approval.contracts import BindingConflict
from backend_nautilus.approval.evidence_classifier import EvidenceClass
from backend_nautilus.approval.store import ApprovalStore
from backend_nautilus.approval.terminal_verdict import TerminalVerdict, TerminalVerdictStore
from backend_nautilus.campaign.store import CampaignStore


def _seed(tmp_path):
    db_path = tmp_path / "approval.db"
    approval = ApprovalStore(db_path)
    operation = approval.start("key", "candidate-1", "a" * 64)
    campaign = CampaignStore(str(db_path)); campaign.ensure_schema(); campaign.close()
    with sqlite3.connect(db_path) as db:
        db.execute("INSERT INTO campaigns(campaign_id,created_at_ms,symbol,brief_json,is_from,is_to,oos_from,oos_to,status) VALUES('campaign-1',1,'BTCUSDT','{}','2026-01-01','2026-01-08','2026-01-09','2026-01-16','active')")
        db.execute("INSERT INTO campaign_candidates(candidate_id,campaign_id,state,created_at_ms,updated_at_ms) VALUES('candidate-1','campaign-1','WFO',1,1)")
    return db_path, operation.operation_id


def _verdict(operation_id, **changes):
    values = dict(
        operation_id=operation_id,
        candidate_id="candidate-1",
        verdict="PRODUCT_REJECTED",
        rejecting_gate_id="wfo",
        gate_result_id=7,
        evidence_sha256="e" * 64,
        yaml_sha256="a" * 64,
        brief_sha256="b" * 64,
        windows_sha256="c" * 64,
        economics_sha256="d" * 64,
        evidence_profile="bounded_demo",
        evidence_scope="bounded_stability_smoke",
        producer_id="run_wfo_nautilus.py",
        cache_mode="none",
        full_is_performance_claim=False,
        evidence_class=EvidenceClass.PRODUCTIVE,
        terminal_at_ms=100,
    )
    values.update(changes)
    return TerminalVerdict(**values)


def test_productive_failure_atomically_seals_operation_candidate_and_campaign(tmp_path):
    db_path, operation_id = _seed(tmp_path)

    receipt = TerminalVerdictStore(db_path).commit(_verdict(operation_id))

    assert receipt["verdict"] == "PRODUCT_REJECTED"
    assert receipt["downstream_calls"] == 0
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT state,status,terminal_receipt_sha256 FROM strategy_approval_operations").fetchone() == ("PRODUCT_REJECTED", "TERMINAL", receipt["receipt_sha256"])
        assert db.execute("SELECT state FROM campaign_candidates").fetchone()[0] == "PRODUCT_REJECTED"
        assert db.execute("SELECT status FROM campaigns").fetchone()[0] == "PRODUCT_REJECTED"


def test_same_terminal_is_idempotent_but_conflicting_terminal_is_refused(tmp_path):
    db_path, operation_id = _seed(tmp_path)
    store = TerminalVerdictStore(db_path)
    first = store.commit(_verdict(operation_id))

    assert store.commit(_verdict(operation_id)) == first
    with pytest.raises(BindingConflict, match="terminal verdict already committed"):
        store.commit(_verdict(operation_id, verdict="APPROVED_FOR_PAPER", rejecting_gate_id=None))


def test_nonproductive_evidence_cannot_commit_terminal_or_partial_state(tmp_path):
    db_path, operation_id = _seed(tmp_path)

    with pytest.raises(BindingConflict, match="productive evidence"):
        TerminalVerdictStore(db_path).commit(
            _verdict(operation_id, evidence_class=EvidenceClass.INJECTED)
        )

    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM strategy_approval_terminal_verdicts").fetchone()[0] == 0
        assert db.execute("SELECT state FROM strategy_approval_operations").fetchone()[0] == "GENERATOR_VALIDATED"


def test_conflicting_concurrent_commits_leave_exactly_one_terminal(tmp_path):
    db_path, operation_id = _seed(tmp_path)
    values = [
        _verdict(operation_id),
        _verdict(operation_id, verdict="APPROVED_FOR_PAPER", rejecting_gate_id=None),
    ]
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda verdict: _try_commit(db_path, verdict), values))

    assert sorted(outcomes) == ["CONFLICT", "OK"]
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT COUNT(*) FROM strategy_approval_terminal_verdicts").fetchone()[0] == 1


def _try_commit(db_path, verdict):
    try:
        TerminalVerdictStore(db_path).commit(verdict)
        return "OK"
    except BindingConflict:
        return "CONFLICT"
