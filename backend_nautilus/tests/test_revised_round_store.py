import pytest

from backend_nautilus.approval.contracts import BindingConflict
from backend_nautilus.approval.store import ApprovalStore


def _governed(suffix, economics="e", windows="w"):
    return {
        "governed_brief_sha256": suffix * 64,
        "canonical_json": '{"brief":"' + suffix + '"}',
        "economics_sha256": economics * 64,
        "windows_sha256": windows * 64,
        "policy_version": "governed-brief/v1",
    }


def _exhausted(store):
    op = store.start("revised", "original", "a" * 64)
    parent = store.create_fallback_round(
        operation_id=op.operation_id, trigger_candidate_id="original", wfo_gate_result_id=1,
        wfo_receipt_sha256="b" * 64, authorization_checkpoint_id="old",
    )
    with store._connect() as db:
        db.execute("UPDATE strategy_fallback_rounds SET state='FALLBACK_EXHAUSTED',current_ordinal=4 WHERE round_id=?", (parent["round_id"],))
        for ordinal in range(1, 5):
            db.execute("INSERT INTO strategy_fallback_events(round_id,candidate_id,event_type,payload_json,created_at_ms) VALUES(?,?, 'PRODUCT_REJECTED','{}',?)", (parent["round_id"], f"old:{ordinal}", ordinal))
    parent_brief = _governed("1")
    child_brief = _governed("2")
    store.persist_governed_brief(**parent_brief)
    store.persist_governed_brief(**child_brief)
    return op.operation_id, parent["round_id"], parent_brief, child_brief


def test_authorization_requires_exhausted_parent_and_exact_changed_brief(tmp_path):
    store = ApprovalStore(tmp_path / "approval.db")
    operation_id, parent_id, parent, child = _exhausted(store)
    checkpoint = store.prepare_revised_round_authorization(
        operation_id=operation_id, parent_round_id=parent_id,
        parent_governed_brief_sha256=parent["governed_brief_sha256"],
        new_governed_brief_sha256=child["governed_brief_sha256"],
        owner_identity="owner", caller_timestamp="2026-08-20T12:00:00Z",
    )
    assert checkpoint.kind == "REVISED_BRIEF_ROUND"
    assert checkpoint.payload["max_candidates"] == 4
    with pytest.raises(BindingConflict, match="different"):
        store.prepare_revised_round_authorization(
            operation_id=operation_id, parent_round_id=parent_id,
            parent_governed_brief_sha256=parent["governed_brief_sha256"],
            new_governed_brief_sha256=parent["governed_brief_sha256"],
            owner_identity="owner", caller_timestamp="2026-08-20T12:00:00Z",
        )


def test_exact_accepted_authorization_appends_child_without_mutating_parent(tmp_path):
    store = ApprovalStore(tmp_path / "approval.db")
    operation_id, parent_id, parent, child = _exhausted(store)
    checkpoint = store.prepare_revised_round_authorization(
        operation_id=operation_id, parent_round_id=parent_id,
        parent_governed_brief_sha256=parent["governed_brief_sha256"],
        new_governed_brief_sha256=child["governed_brief_sha256"],
        owner_identity="owner", caller_timestamp="2026-08-20T12:00:00Z",
    )
    store.approve(operation_id, checkpoint.checkpoint_id, checkpoint.subject_sha256)
    revised = store.create_revised_round(operation_id=operation_id, checkpoint_id=checkpoint.checkpoint_id)

    assert revised["round_no"] == 2 and revised["parent_round_id"] == parent_id
    assert store.get_fallback_round(parent_id)["state"] == "FALLBACK_EXHAUSTED"
    with pytest.raises(BindingConflict, match="already exists"):
        store.create_revised_round(operation_id=operation_id, checkpoint_id=checkpoint.checkpoint_id)


def test_identity_is_operation_global_and_invalid_duplicate_consumes_no_ordinal(tmp_path):
    store = ApprovalStore(tmp_path / "approval.db")
    operation_id, parent_id, parent, child = _exhausted(store)
    checkpoint = store.prepare_revised_round_authorization(
        operation_id=operation_id, parent_round_id=parent_id,
        parent_governed_brief_sha256=parent["governed_brief_sha256"],
        new_governed_brief_sha256=child["governed_brief_sha256"],
        owner_identity="owner", caller_timestamp="2026-08-20T12:00:00Z",
    )
    store.approve(operation_id, checkpoint.checkpoint_id, checkpoint.subject_sha256)
    round_id = store.create_revised_round(operation_id=operation_id, checkpoint_id=checkpoint.checkpoint_id)["round_id"]
    first = store.allocate_revised_candidate(
        round_id=round_id, bundle_manifest_sha256="3" * 64,
        raw_yaml_sha256="4" * 64, semantic_sha256="5" * 64, governed_hashes={},
    )
    store.set_revised_disposition(first["candidate_id"], "PRODUCT_REJECTED")
    with pytest.raises(BindingConflict, match="identity"):
        store.allocate_revised_candidate(
            round_id=round_id, bundle_manifest_sha256="6" * 64,
            raw_yaml_sha256="4" * 64, semantic_sha256="7" * 64, governed_hashes={},
        )
    assert store.get_revised_round(round_id)["current_ordinal"] == 1
