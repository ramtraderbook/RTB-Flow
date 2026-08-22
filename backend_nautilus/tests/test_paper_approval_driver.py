import ast
import hashlib
import json
from backend_nautilus.approval.contracts import UnsafeArtifact
from backend_nautilus.approval.store import ApprovalStore
from backend_nautilus.approval.terminal_verdict import TerminalVerdictStore
from backend_nautilus.campaign.store import CampaignStore


def _real_wfo_failure(tmp_path, *, yaml_sha256=\"a\" * 64):
    folds = []
    for index in range(2):
        fold = {
            "is_window": ["2026-06-08", "2026-06-10"],
            "oos_window": ["2026-06-12", "2026-06-12"],
        }
        for side in (\"is\", \"oos\"):
            source = tmp_path / f\"fold-{index}-{side}\"; source.mkdir()
            fold[f\"{side}_metrics\"] = {
                \"source_dir\": str(source), \"validation_status\": \"VALIDATED\",
                \"total_trades\": 2, \"total_pnl_pct\": -0.01,
            }
        folds.append(fold)
    path = tmp_path / \"wfo.json\"
    path.write_text(json.dumps({
        \"verdict\":\"FAIL\", \"strategy_yaml_sha256\":yaml_sha256, \"folds\":folds,
        \"oos_profitable_count\":0, \"median_decay_pct\":0.0,
        \"run\":{\"strategy\":\"alpha\", \"date_from\":\"2026-06-08\",
               \"date_to\":\"2026-06-14\", \"capital\":5000.0, \"leverage\":2,
               \"fees_pct\":0.055, \"slippage_pct\":0.01, \"k_folds\":2,
               \"is_days\":3, \"oos_days\":1, \"purge_days\":1,
               \"embargo_days\":1, \"optimize\":False, \"n_trials\":0,
               \"anchored\":False, \"seed\":0},
    }))
    return path
def test_warning_and_caution_pause_instead_of_auto_accepting():
    assert driver.classify(\"APPROVED_FOR_PAPER\", \"PASS\")[\"status\"] == \"TARGET_REACHED\"


def test_productive_wfo_fail_commits_atomic_product_rejection_before_return(tmp_path):
    db_path = tmp_path / \"approval.db\"
    approval = ApprovalStore(db_path)
    operation = approval.start(\"key\", \"candidate-1\", \"a\" * 64)
    store = CampaignStore(str(db_path)); store.ensure_schema()
    brief = authoring.StrategyBrief(
        symbol=\"BTCUSDT\", timeframe=\"5m\", directions=\"both\", logic=\"test\",
        reference_capital=5000.0, sizing={},
        execution={\"leverage\":2, \"taker_fee\":0.00055, \"maker_fee\":0.0002,
                   \"slippage_pct\":0.01, \"evaluation_moment\":\"closed_bar\"},
        is_from=\"2026-01-01\", is_to=\"2026-06-15\",
        oos_from=\"2026-06-16\", oos_to=\"2026-06-30\", parameters={},
    )
    authoring.create_campaign(store, brief, campaign_id=\"campaign-1\",
                              candidate_id=\"candidate-1\", ts_ms=1)
    with sqlite3.connect(db_path) as db:
        db.execute(\"UPDATE campaign_candidates SET state='REPLAY_PASSED',yaml_sha256=? WHERE candidate_id='candidate-1'\", (\"a\" * 64,))
    store.record_gate_evidence_only(
        campaign_id=\"campaign-1\", candidate_id=\"candidate-1\", gate_id=\"replay\",
        verdict=\"PASS\", artifact_path=None, artifact_sha256=\"r\" * 64,
        details_json=json.dumps({\"window\":{\"from\":\"2026-06-08\",\"to\":\"2026-06-15\"}}),
        produced_at_ms=2,
    )
    artifact = _real_wfo_failure(tmp_path)
    driver = PaperApprovalDriver(
        store, campaign_id=\"campaign-1\", candidate_id=\"candidate-1\",
        strategy_name=\"alpha\", approval_store=approval,
        operation_id=operation.operation_id,
    )

    result = driver.advance(
        now_ms=3,
        inputs=BoundedStageInputs(
            evidence_profile="bounded_demo",
            bounded_fresh_receipt={
                "accepted": True,
                "result_class": "VALIDATED",
                "purpose": "BOUNDED_EXECUTABILITY_FIDELITY",
                "generation_id": "generation-1",
                "receipt_sha256": "f" * 64,
            },
            wfo_json_path=str(artifact),
        ),
    )

    assert result[\"status\"] == \"PRODUCT_REJECTED\"
    assert result[\"receipt\"][\"evidence_sha256\"] == hashlib.sha256(artifact.read_bytes()).hexdigest()
    assert TerminalVerdictStore(db_path).get(operation.operation_id) == result[\"receipt\"]
@@
def test_inconclusive_wfo_creates_hash_bound_owner_pause(tmp_path):
@@
    assert store.get_candidate_full(\"candidate-1\")[\"state\"] == \"REPLAY_PASSED\"


def test_bounded_receipt_is_typed_and_cannot_fill_full_is_replay_slot(tmp_path):
    db_path = str(tmp_path / \"campaign.db\")
    store = CampaignStore(db_path); store.ensure_schema()
    brief = authoring.StrategyBrief(
        symbol=\"BTCUSDT\", timeframe=\"5m\", directions=\"both\", reference_capital=5000,
        sizing={\"mode\": \"fixed\"}, execution={\"evaluation_moment\": \"closed_bar\"},
        is_from=\"2026-01-01\", is_to=\"2026-01-31\", oos_from=\"2026-02-01\",
        oos_to=\"2026-02-10\", parameters={\"x\": 1}, logic=\"signal\",
    )
    authoring.create_campaign(store, brief, campaign_id=\"c\", candidate_id=\"k\", ts_ms=1)
    with sqlite3.connect(db_path) as db:
        db.execute(\"UPDATE campaign_candidates SET state='CRIBADO_PASSED',yaml_sha256=?\", (\"a\" * 64,))
    driver = PaperApprovalDriver(
        store, campaign_id=\"c\", candidate_id=\"k\", strategy_name=\"alpha\",
        gates={\"replay\": _PassGate(\"replay\")},
    )
    inputs = BoundedStageInputs(
        evidence_profile=\"bounded_demo\",
        bounded_fresh_receipt={
            \"accepted\": True, \"result_class\": \"VALIDATED\",
            \"purpose\": \"BOUNDED_EXECUTABILITY_FIDELITY\", \"generation_id\": \"freshgen_1\",
            \"receipt_sha256\": \"f\" * 64,
        },
    )
    with pytest.raises(UnsafeArtifact, match=\"replay productive artifact\"):
        driver.advance(now_ms=2, inputs=inputs)
    rows = store.list_gate_results(\"k\")
    assert rows[-1][\"gate_id\"] == \"bounded_executability_fidelity\"
