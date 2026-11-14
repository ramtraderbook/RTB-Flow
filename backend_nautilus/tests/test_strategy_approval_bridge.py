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


@pytest.mark.parametrize("name", ["../escape", "a/b", r"a\b", "C:escape", ".", "..", "", "CON", "bad.", "bad ", "bad:name", "bad\nname"])
def test_staging_rejects_unsafe_names_without_writes(tmp_path, name):
    root = tmp_path / "staging"
    with pytest.raises(UnsafeArtifact):
        stage_validated_yaml(root, name, YAML, sha256_bytes(YAML))
    assert list(tmp_path.iterdir()) == []


def test_staging_rejects_symlink_destination_without_writes(tmp_path):
    root = tmp_path / "staging"
    root.mkdir()
    outside = tmp_path / "outside.yaml"
    outside.write_bytes(b"existing")
    try:
        (root / "alpha.yaml").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(UnsafeArtifact):
        stage_validated_yaml(root, "alpha", YAML, sha256_bytes(YAML))
    assert outside.read_bytes() == b"existing"


def test_staging_preserves_existing_valid_filename_behavior(tmp_path):
    path = stage_validated_yaml(tmp_path, "alpha-v1.2", YAML, sha256_bytes(YAML))
    assert path == tmp_path.resolve() / "alpha-v1.2.yaml"
    assert path.read_bytes() == YAML


def test_staged_yaml_rejects_hash_mismatch(tmp_path):
    with pytest.raises(UnsafeArtifact):
        stage_validated_yaml(tmp_path, "alpha", YAML, "0" * 64)
