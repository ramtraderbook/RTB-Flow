from __future__ import annotations

import pytest

from backend_nautilus.approval.bridge import project_parameters, stage_validated_yaml, verify_staged_yaml
from backend_nautilus.approval.contracts import UnsafeArtifact, sha256_bytes


YAML = b"name: alpha\nparameters:\n  length: 14\n"


def test_staged_yaml_is_hash_bound_and_projects_parameters(tmp_path):
    digest = sha256_bytes(YAML)
    staged = stage_validated_yaml(tmp_path, "alpha", YAML, digest)

    verify_staged_yaml(staged, digest)
    assert project_parameters(YAML) == {"length": 14}


def test_staged_yaml_rejects_hash_mismatch(tmp_path):
    with pytest.raises(UnsafeArtifact):
        stage_validated_yaml(tmp_path, "alpha", YAML, "0" * 64)
