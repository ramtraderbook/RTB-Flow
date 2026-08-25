import hashlib
import json
import sqlite3

from backend_nautilus.approval.productive_audit import ProductiveVerdictAuditor
from backend_nautilus.approval.store import ApprovalStore
from backend_nautilus.campaign.store import CampaignStore


def test_auditor_reverifies_exact_wfo_and_labels_later_history_non_authoritative(tmp_path):
    db_path = tmp_path / "approval.db"
    operation = ApprovalStore(db_path).start("key", "candidate-1", "a" * 64)
    campaign = CampaignStore(str(db_path)); campaign.ensure_schema(); campaign.close()
    artifact = tmp_path / "wfo.json"
    artifact.write_text(json.dumps({
        "verdict":"FAIL", "oos_profitable_count":0, "median_decay_pct":0.0,
        "folds":[{"is_metrics":{"total_trades":2,"total_pnl_pct":-0.05},
                  "oos_metrics":{"total_trades":3,"total_pnl_pct":-0.02}}],
    }))
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    with sqlite3.connect(db_path) as db:
        db.execute("INSERT INTO campaigns(campaign_id,created_at_ms,symbol,brief_json,is_from,is_to,oos_from,oos_to,status) VALUES('campaign-1',1,'BTCUSDT','{}','a','b','c','d','active')")
        db.execute("INSERT INTO campaign_candidates(candidate_id,campaign_id,state,yaml_sha256,created_at_ms,updated_at_ms) VALUES('candidate-1','campaign-1','CANDIDATE_REJECTED',?,1,1)", ("a" * 64,))
        db.execute("""INSERT INTO campaign_gate_results(campaign_id,candidate_id,gate_id,verdict,artifact_path,artifact_sha256,details_json,produced_at_ms,evidence_profile,evidence_scope,full_is_performance_claim,producer_id,cache_mode)
                    VALUES('campaign-1','candidate-1','wfo','FAIL',?,?,?,2,'bounded_demo','bounded_stability_smoke',0,'run_wfo_nautilus.py','none')""", (str(artifact),digest,'{"wfo_verdict":"FAIL"}'))
        db.execute("""INSERT INTO strategy_approval_terminal_verdicts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                   (operation.operation_id,'earlier','PRODUCT_REJECTED','wfo',1,'e'*64,'a'*64,'b'*64,'c'*64,'d'*64,'bounded_demo','bounded_stability_smoke','run_wfo_nautilus.py','none',0,1,0,'r'*64,'{}'))

    report = ProductiveVerdictAuditor(db_path).audit_wfo(operation.operation_id, digest)

    assert report["evidence_class"] == "PRODUCTIVE"
    assert report["verdict"] == "FAIL"
    assert report["authoritative"] is False
    assert report["historical_non_authoritative"] is True
    assert report["folds"][0]["oos_trades"] == 3
    assert report["downstream_calls"] == 0
