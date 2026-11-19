from __future__ import annotations

import sqlite3
import pytest

from backend_nautilus.approval.contracts import sha256_bytes
from backend_nautilus.approval.service import ApprovalService, CandidateAdmissionError
from backend_nautilus.approval.store import ApprovalStore
from backend_nautilus.tests.test_strategy_approval_bundle import seed_candidate


def test_start_stages_validated_yaml_and_pauses_for_parameter_owner(tmp_path):
    yaml_bytes = b"name: alpha\nparameters:\n  length: 14\n"
    seed_candidate(tmp_path / "approval.db", "candidate-1", sha256_bytes(yaml_bytes))
    service = ApprovalService(ApprovalStore(tmp_path / "approval.db"), tmp_path / "results")

    result = service.start("request-1", "candidate-1", "alpha", yaml_bytes, sha256_bytes(yaml_bytes))

    assert result["status"] == "AWAITING_OWNER"
    assert result["checkpoint"]["payload"]["parameters"] == {"length": 14}
    assert (tmp_path / "results" / "alpha.yaml").read_bytes() == yaml_bytes


def test_start_retry_after_approval_does_not_reopen_checkpoint(tmp_path):
    yaml_bytes = b"name: alpha\nparameters:\n  length: 14\n"
    digest = sha256_bytes(yaml_bytes)
    seed_candidate(tmp_path / "approval.db", "candidate-1", digest)
    service = ApprovalService(ApprovalStore(tmp_path / "approval.db"), tmp_path / "results")
    args = ("request-1", "candidate-1", "alpha", yaml_bytes, digest)
    first = service.start(*args)
    cp = first["checkpoint"]
    service.approve(first["operation_id"], cp["checkpoint_id"], cp["subject_sha256"])
    retry = service.start(*args)
    assert retry["checkpoint"]["status"] == "ACCEPTED"
    assert retry["status"] == "READY"
    assert service.resume(first["operation_id"])["status"] == "BLOCKED"


def test_waiting_checkpoint_and_ambiguity_are_read_only(tmp_path):
    store = ApprovalStore(tmp_path / 'db')
    op = store.start('key', 'candidate', 'a' * 64)
    cp = store.await_owner(op.operation_id, 'PARAMETERS', 'b' * 64, {})
    service = ApprovalService(store, tmp_path / 'results')
    for method in (service.status, service.resume):
        result = method(op.operation_id)
        assert result['checkpoint']['checkpoint_id'] == cp.checkpoint_id
        assert result['checkpoint']['kind'] == cp.kind
        assert result['checkpoint']['subject_sha256'] == cp.subject_sha256
    other = store.await_owner(op.operation_id, 'OTHER', 'c' * 64, {})
    before = (tmp_path / 'db').read_bytes()
    for method in (service.status, service.resume):
        result = method(op.operation_id)
        assert result['status'] == 'AMBIGUOUS_PENDING'
        assert result['next_action'] == 'resolve_ambiguity'
        assert {(x['checkpoint_id'], x['kind']) for x in result['pending_checkpoints']} == {(cp.checkpoint_id, cp.kind), (other.checkpoint_id, other.kind)}
        assert 'checkpoint' not in result
    assert (tmp_path / 'db').read_bytes() == before


@pytest.mark.parametrize('state', ['IDEA', 'CANDIDATE_REJECTED', 'APPROVED_FOR_REAL'])
def test_start_refuses_nonadmissible_state_without_effects(tmp_path, state):
    data = b'name: alpha\n'
    path = tmp_path / 'db'
    seed_candidate(path, 'candidate', sha256_bytes(data))
    with sqlite3.connect(path) as db:
        db.execute('UPDATE campaign_candidates SET state=? WHERE candidate_id=?', (state, 'candidate'))
    store = ApprovalStore(path)
    before = path.read_bytes()
    with pytest.raises(CandidateAdmissionError):
        ApprovalService(store, tmp_path / 'results').start('key', 'candidate', 'alpha', data, sha256_bytes(data))
    assert path.read_bytes() == before
    assert not (tmp_path / 'results').exists()
