from __future__ import annotations

import pytest

from backend_nautilus.approval.bridge import project_parameters, read_verified_staged_yaml, stage_validated_yaml, verify_staged_yaml
from backend_nautilus.approval.contracts import UnsafeArtifact, sha256_bytes


YAML = b"name: alpha\nparameters:\n  length: 14\n"


def test_staged_yaml_is_hash_bound_and_projects_parameters(tmp_path):
    digest = sha256_bytes(YAML)
    staged = stage_validated_yaml(tmp_path, "alpha", YAML, digest)

    assert verify_staged_yaml(staged, digest) is None
    assert read_verified_staged_yaml(staged, digest) == YAML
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


def test_verified_reader_hashes_and_returns_one_read(tmp_path, monkeypatch):
    from pathlib import Path

    path = stage_validated_yaml(tmp_path, "alpha", YAML, sha256_bytes(YAML))
    original = Path.read_bytes
    reads = []

    def changing_read(self):
        data = original(self)
        reads.append(data)
        self.write_bytes(b"changed")
        return data

    monkeypatch.setattr(Path, "read_bytes", changing_read)
    assert read_verified_staged_yaml(path, sha256_bytes(YAML)) == YAML
    assert reads == [YAML]
    assert original(path) == b"changed"


def test_staged_yaml_rejects_hash_mismatch(tmp_path):
    with pytest.raises(UnsafeArtifact):
        stage_validated_yaml(tmp_path, "alpha", YAML, "0" * 64)
