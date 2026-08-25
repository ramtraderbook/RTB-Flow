from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from backend_nautilus.approval.contracts import BindingConflict
from backend_nautilus.approval.fallback_coordinator import FallbackCoordinator
from backend_nautilus.approval.store import ApprovalStore
from backend_nautilus.campaign.schema import (
    CREATE_CAMPAIGN_GATE_RESULTS,
    CREATE_CAMPAIGN_TRANSITIONS,
)


def _rejected(tmp_path):
    path = tmp_path / "approval.db"
    store = ApprovalStore(path)
    op = store.start("rejected-operation", "failed-candidate", "a" * 64)
    op = store.advance(op.operation_id, op.version, "CANDIDATE_REJECTED")
    artifact = tmp_path / "wfo.json"
    artifact.write_text(json.dumps({"verdict": "FAIL"}), encoding="utf-8")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    with sqlite3.connect(path) as db:
        db.execute(CREATE_CAMPAIGN_GATE_RESULTS)
        db.execute(CREATE_CAMPAIGN_TRANSITIONS)
        gate_id = db.execute(
            """INSERT INTO campaign_gate_results
            (campaign_id,candidate_id,gate_id,verdict,artifact_path,artifact_sha256,
             details_json,produced_at_ms) VALUES(?,?,?,?,?,?,?,?)""",
            (f"campaign:{op.operation_id}", "failed-candidate", "wfo", "FAIL",
             str(artifact), digest,
             json.dumps({"evidence_profile": "bounded_demo", "producer_id": "run_wfo_nautilus.py", "cache_mode": "none"}), 1),
        ).lastrowid
        db.execute(
            """INSERT INTO campaign_transitions
            (campaign_id,candidate_id,from_state,to_state,ts_ms,actor,gate_result_id)
            VALUES(?,?,?,?,?,?,?)""",
            (f"campaign:{op.operation_id}", "failed-candidate", "REPLAY_PASSED",
             "CANDIDATE_REJECTED", 1, "gate:wfo", gate_id),
        )
    return store, op.operation_id, digest


def test_tick_creates_exact_authorization_then_deterministic_round(tmp_path):
    store, operation_id, digest = _rejected(tmp_path)
    coordinator = FallbackCoordinator(store)

    pending = coordinator.tick(operation_id)
    assert pending["action"] == "AWAIT_FALLBACK_AUTHORIZATION"
    checkpoint = pending["checkpoint"]
    assert checkpoint["payload"]["maximum_candidates"] == 4
    store.approve(operation_id, checkpoint["checkpoint_id"], checkpoint["subject_sha256"])

    opened = coordinator.tick(operation_id)
    expected = FallbackCoordinator.round_id(operation_id, digest)
    assert opened == {"action": "ROUND_OPENED", "round_id": expected, "downstream_calls": 0}
    assert coordinator.tick(operation_id)["action"] == "AWAIT_FALLBACK_BUNDLE"


def test_trigger_refuses_corrupt_or_unlinked_wfo(tmp_path):
    store, operation_id, _ = _rejected(tmp_path)
    with sqlite3.connect(store.path) as db:
        db.execute("DELETE FROM campaign_transitions")

    with pytest.raises(BindingConflict, match="transition"):
        FallbackCoordinator(store).tick(operation_id)


def test_infra_blocked_candidate_resumes_same_ordinal(tmp_path):
    store, operation_id, _ = _rejected(tmp_path)
    coordinator = FallbackCoordinator(store)
    checkpoint = coordinator.tick(operation_id)["checkpoint"]
    store.approve(operation_id, checkpoint["checkpoint_id"], checkpoint["subject_sha256"])
    round_id = coordinator.tick(operation_id)["round_id"]
    candidate = store.allocate_fallback_candidate(
        round_id=round_id, bundle_manifest_sha256="b" * 64,
        content_sha256="c" * 64, semantic_sha256="d" * 64, governed_hashes={},
    )
    store.set_fallback_disposition(candidate["candidate_id"], "INFRA_BLOCKED")

    resumed = coordinator.tick(operation_id)
    assert resumed["action"] == "RESUME_CANDIDATE"
    assert resumed["candidate_id"] == candidate["candidate_id"]
    assert resumed["ordinal"] == 1
