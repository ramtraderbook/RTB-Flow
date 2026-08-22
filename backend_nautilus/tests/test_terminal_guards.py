import sqlite3

import pytest

from backend_nautilus.approval.contracts import BindingConflict
from backend_nautilus.approval.evidence_classifier import EvidenceClass
from backend_nautilus.approval.store import ApprovalStore
from backend_nautilus.approval.terminal_verdict import TerminalVerdict, TerminalVerdictStore
from backend_nautilus.campaign.store import CampaignStore


def _terminal_db(tmp_path):
    path = tmp_path / "approval.db"
    approval = ApprovalStore(path)
    operation = approval.start("key", "candidate-1", "a" * 64)
    campaign = CampaignStore(str(path)); campaign.ensure_schema(); campaign.close()
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO campaigns(campaign_id,created_at_ms,symbol,brief_json,is_from,is_to,oos_from,oos_to,status) VALUES('campaign-1',1,'BTCUSDT','{}','a','b','c','d','active')")
        db.execute("INSERT INTO campaign_candidates(candidate_id,campaign_id,state,created_at_ms,updated_at_ms) VALUES('candidate-1','campaign-1','WFO',1,1)")
    receipt = TerminalVerdictStore(path).commit(TerminalVerdict(
        operation.operation_id, "candidate-1", "PRODUCT_REJECTED", "wfo", 1,
        "e" * 64, "a" * 64, "b" * 64, "c" * 64, "d" * 64,
        "bounded_demo", "bounded_stability_smoke", "run_wfo_nautilus.py", "none",
        False, EvidenceClass.PRODUCTIVE, 10,
    ))
    return path, approval, operation.operation_id, receipt


def test_terminal_blocks_mutation_before_operation_cas(tmp_path):
    _, approval, operation_id, _ = _terminal_db(tmp_path)
    before = approval.get(operation_id)

    with pytest.raises(BindingConflict, match="operation is terminal"):
        approval.advance(operation_id, before.version, "SEARCHING")

    assert approval.get(operation_id) == before


def test_terminal_blocks_allocation_before_ordinal_or_identity_write(tmp_path):
    path, approval, operation_id, _ = _terminal_db(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO strategy_revised_rounds VALUES('round-1',?,2,'parent','p','g','checkpoint','s',4,'OPEN',0,NULL,0)", (operation_id,))

    with pytest.raises(BindingConflict, match="operation is terminal"):
        approval.allocate_revised_candidate(
            round_id="round-1", bundle_manifest_sha256="m" * 64,
            raw_yaml_sha256="r" * 64, semantic_sha256="s" * 64,
            governed_hashes={},
        )

    with sqlite3.connect(path) as db:
        assert db.execute("SELECT current_ordinal FROM strategy_revised_rounds").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM strategy_revised_identities").fetchone()[0] == 0


def test_terminal_status_returns_immutable_receipt(tmp_path):
    path, _, operation_id, expected = _terminal_db(tmp_path)

    assert TerminalVerdictStore(path).terminal_or_none(operation_id) == expected
    assert TerminalVerdictStore(path).terminal_or_none("missing") is None
