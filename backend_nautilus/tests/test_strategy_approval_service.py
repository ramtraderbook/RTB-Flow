from backend_nautilus.approval.contracts import sha256_bytes
from backend_nautilus.approval.service import ApprovalService
from backend_nautilus.approval.store import ApprovalStore


def test_start_stages_validated_yaml_and_pauses_for_parameter_owner(tmp_path):
    yaml_bytes = b"name: alpha\
