from __future__ import annotations

import pytest

from backend_nautilus.approval.contracts import BindingConflict, StaleDecision
from backend_nautilus.approval.store import ApprovalStore


def test_operation_is_restart_safe_and_content_bound(tmp_path):
    store = ApprovalStore(tmp_path / "rtbflow.db")
    first = store.start("request-1", "validated-1", "a" * 64)
    assert store.start("request-1", "validated-1", "a" * 64) == first
    with pytest.raises(BindingConflict):
        store.start("request-1", "validated-2", "b" * 64)


def test_decisions_are_append_only_and_reject_stale_subject(tmp_path):
    store = ApprovalStore(tmp_path / "rtbflow.db")
    op = store.start("request-1", "validated-1", "a" * 64)
    checkpoint = store.await_owner(op.operation_id, "PARAMETERS", "b" * 64, {"x": 1})
    with pytest.raises(StaleDecision):
        store.approve(op.operation_id, checkpoint.checkpoint_id, "c" * 64)
    decision = store.approve(op.operation_id, checkpoint.checkpoint_id, "b" * 64)
    assert store.approve(op.operation_id, checkpoint.checkpoint_id, "b" * 64) == decision
    assert store.get(op.operation_id).status == "READY"


def test_receipt_and_version_cas_survive_reopen(tmp_path):
    path = tmp_path / "rtbflow.db"
    store = ApprovalStore(path)
    op = store.start("request-1", "validated-1", "a" * 64)
    advanced = store.advance(op.operation_id, op.version, "CAMPAIGN_IDEA")
    with pytest.raises(StaleDecision):
        store.advance(op.operation_id, op.version, "BROKEN")
    store.record_receipt(op.operation_id, "bridge", "b" * 64, {"ok": True})
    reopened = ApprovalStore(path)
    assert reopened.get(op.operation_id) == advanced
    assert reopened.receipts(op.operation_id)[0]["subject_sha256"] == "b" * 64
