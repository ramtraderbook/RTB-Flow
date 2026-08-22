from __future__ import annotations

import pytest

from backend_nautilus.approval.contracts import BindingConflict, sha256_json
from backend_nautilus.approval.store import ApprovalStore


def _accepted(store: ApprovalStore, operation_id: str, kind: str, subject: str) -> str:
    checkpoint = store.await_owner(operation_id, kind, subject, {"subject": subject})
    store.approve(operation_id, checkpoint.checkpoint_id, subject)
    return checkpoint.checkpoint_id


def test_exact_brief_and_governed_vector_can_be_bound(tmp_path):
    store = ApprovalStore(tmp_path / "approval.db")
    operation = store.start("approval-bindings", "original", "a" * 64)
    brief_hash = sha256_json({"brief": "exact"})
    parameter_hash = sha256_json({"yaml": "a", "semantic": "b", "economics": "c"})
    brief_checkpoint = _accepted(store, operation.operation_id, "BRIEF_AND_WINDOWS", brief_hash)
    params_checkpoint = _accepted(store, operation.operation_id, "PARAMETERS", parameter_hash)

    store.bind_candidate_approval(
        candidate_id="fallback-1", kind="BRIEF_AND_WINDOWS",
        decision_checkpoint_id=brief_checkpoint, governed_hashes_sha256=brief_hash,
    )
    store.bind_candidate_approval(
        candidate_id="fallback-1", kind="PARAMETERS",
        decision_checkpoint_id=params_checkpoint, governed_hashes_sha256=parameter_hash,
    )

    assert store.has_candidate_approval("fallback-1", "BRIEF_AND_WINDOWS", brief_hash)
    assert store.has_candidate_approval("fallback-1", "PARAMETERS", parameter_hash)


def test_changed_vector_and_cross_candidate_binding_are_refused(tmp_path):
    store = ApprovalStore(tmp_path / "approval.db")
    operation = store.start("changed-vector", "original", "a" * 64)
    exact = sha256_json({"yaml": "one", "semantic": "s1"})
    checkpoint = _accepted(store, operation.operation_id, "PARAMETERS", exact)
    store.bind_candidate_approval(
        candidate_id="fallback-1", kind="PARAMETERS",
        decision_checkpoint_id=checkpoint, governed_hashes_sha256=exact,
    )

    assert not store.has_candidate_approval(
        "fallback-1", "PARAMETERS", sha256_json({"yaml": "two", "semantic": "s2"})
    )
    with pytest.raises(BindingConflict, match="candidate approval"):
        store.bind_candidate_approval(
            candidate_id="fallback-2", kind="PARAMETERS",
            decision_checkpoint_id=checkpoint, governed_hashes_sha256=exact,
        )
