import hashlib
import json
import sqlite3

from backend_nautilus.approval.store import ApprovalStore
from backend_nautilus.approval.terminal_history import TerminalHistoryReconciler
from backend_nautilus.campaign.store import CampaignStore


def _seed(tmp_path):
    path = tmp_path / "approval.db"
    approval = ApprovalStore(path)
    operation = approval.start("key", "candidate-1", "a" * 64)
    campaign = CampaignStore(str(path)); campaign.ensure_schema(); campaign.close()
    brief = {
        "symbol": "BTCUSDT", "timeframe": "5m", "directions": "both",
        "logic": "test", "reference_capital": 5000.0, "sizing": {},
        "execution": {"leverage": 2, "taker_fee": 0.00055,
                      "maker_fee": 0.0002, "slippage_pct": 0.01,
                      "evaluation_moment": "closed_bar"},
        "parameters": {}, "is_from": "2026-01-01", "is_to": "2026-06-15",
        "oos_from": "2026-06-16", "oos_to": "2026-06-30",
    }
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO campaigns(campaign_id,created_at_ms,symbol,brief_json,is_from,is_to,oos_from,oos_to,status,evidence_profile) VALUES('campaign-1',1,'BTCUSDT',?,'2026-01-01','2026-06-15','2026-06-16','2026-06-30','active','bounded_demo')", (json.dumps(brief),))
        db.execute("INSERT INTO campaign_candidates(candidate_id,campaign_id,state,yaml_sha256,created_at_ms,updated_at_ms) VALUES('candidate-1','campaign-1','CANDIDATE_REJECTED',?,1,1)", ("a" * 64,))
        db.execute("""INSERT INTO campaign_gate_results(campaign_id,candidate_id,gate_id,verdict,artifact_sha256,details_json,produced_at_ms,evidence_profile,evidence_scope,full_is_performance_claim,producer_id,cache_mode)
                    VALUES('campaign-1','candidate-1','replay','PASS','r',?,1,'bounded_demo','bounded_executability_fidelity',0,'fresh-native-import/v1','none')""",
                   (json.dumps({"window":{"from":"2026-06-08","to":"2026-06-15"}}),))
    return path, operation.operation_id


def _artifact(tmp_path, name, *, leverage=2):
    coverage = []
    folds = []
    for index in range(2):
        fold = {}
        for side in ("is", "oos"):
            source = tmp_path / f"{name}-{index}-{side}"; source.mkdir()
            coverage.append(source)
            fold[f"{side}_metrics"] = {
                "source_dir": str(source), "validation_status": "VALIDATED",
                "total_trades": 2, "total_pnl_pct": -0.01,
            }
        folds.append(fold)
    artifact = tmp_path / f"{name}.json"
    artifact.write_text(json.dumps({
        "verdict":"FAIL", "strategy_yaml_sha256":"a" * 64, "folds":folds,
        "run": {"strategy":"alpha", "date_from":"2026-06-08",
                "date_to":"2026-06-14", "capital":5000.0,
                "leverage":leverage, "fees_pct":0.055,
                "slippage_pct":0.01, "k_folds":2, "is_days":3,
                "oos_days":1, "purge_days":1, "embargo_days":1,
                "optimize":False, "n_trials":0, "anchored":False, "seed":0},
    }))
    return artifact


def _gate(path, artifact, *, produced_at, digest=None):
    digest = digest or hashlib.sha256(artifact.read_bytes()).hexdigest()
    with sqlite3.connect(path) as db:
        db.execute("""INSERT INTO campaign_gate_results(
            campaign_id,candidate_id,gate_id,verdict,artifact_path,artifact_sha256,
            details_json,produced_at_ms,evidence_profile,evidence_scope,
            full_is_performance_claim,producer_id,cache_mode)
            VALUES('campaign-1','candidate-1','wfo','FAIL',?,?,?,?,
                   'bounded_demo','bounded_stability_smoke',0,'run_wfo_nautilus.py','none')""",
                   (str(artifact), digest, json.dumps({"wfo_verdict":"FAIL"}), produced_at))


def test_reconciler_rejects_earlier_leverage5_and_seals_first_exact_binding(tmp_path):
    path, operation_id = _seed(tmp_path)
    invalid = _artifact(tmp_path, "invalid", leverage=5)
    valid = _artifact(tmp_path, "valid", leverage=2)
    _gate(path, invalid, produced_at=10)
    _gate(path, valid, produced_at=20)

    receipt = TerminalHistoryReconciler(path).reconcile(operation_id)

    assert receipt["verdict"] == "PRODUCT_REJECTED"
    assert receipt["evidence_sha256"] == hashlib.sha256(valid.read_bytes()).hexdigest()
    assert receipt["downstream_calls"] == 0


def test_reconciler_skips_tampered_failure_and_uses_next_verified_row(tmp_path):
    path, operation_id = _seed(tmp_path)
    tampered = _artifact(tmp_path, "tampered"); valid = _artifact(tmp_path, "valid")
    _gate(path, tampered, produced_at=10, digest="0" * 64)
    _gate(path, valid, produced_at=20)

    receipt = TerminalHistoryReconciler(path).reconcile(operation_id)

    assert receipt["evidence_sha256"] == hashlib.sha256(valid.read_bytes()).hexdigest()


def test_no_verified_failure_records_nonterminal_infra_without_allocation(tmp_path):
    path, operation_id = _seed(tmp_path)
    missing = tmp_path / "missing.json"
    _gate(path, missing, produced_at=10, digest="0" * 64)

    result = TerminalHistoryReconciler(path).reconcile(operation_id)

    assert result["evidence_class"] == "INFRASTRUCTURE_ERROR"
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM strategy_approval_terminal_verdicts").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM strategy_fallback_candidates").fetchone()[0] == 0
