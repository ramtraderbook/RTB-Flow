from __future__ import annotations

from backend_nautilus.approval.contracts import sha256_bytes
from backend_nautilus.approval.service import ApprovalService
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
