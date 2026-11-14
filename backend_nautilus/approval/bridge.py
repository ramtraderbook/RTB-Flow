from __future__ import annotations

import os
import tempfile
from pathlib import Path, PureWindowsPath

import yaml

from .contracts import UnsafeArtifact, sha256_bytes


def project_parameters(yaml_bytes: bytes) -> dict:
    value = yaml.safe_load(yaml_bytes)
    if not isinstance(value, dict):
        raise UnsafeArtifact("strategy YAML must be an object")
    return value.get("parameters", {})


def validate_staging_target(results_root: str | Path, name: str) -> Path:
    if (not name or name in {".", ".."} or name.endswith((".", " "))
            or any(ord(c) < 32 or c in '<>:"/\\|?*' for c in name)
            or PureWindowsPath(name).is_reserved()):
        raise UnsafeArtifact("unsafe strategy artifact")
    root = Path(results_root).resolve()
    path = root / f"{name}.yaml"
    if path.is_symlink() or path.resolve().parent != root:
        raise UnsafeArtifact("unsafe strategy artifact")
    return path


def validate_staging_input(results_root: str | Path, name: str, yaml_bytes: bytes, expected_sha256: str) -> Path:
    path = validate_staging_target(results_root, name)
    if sha256_bytes(yaml_bytes) != expected_sha256:
        raise UnsafeArtifact("YAML hash does not match staged candidate")
    return path


def stage_validated_yaml(results_root: str | Path, name: str, yaml_bytes: bytes, expected_sha256: str) -> Path:
    path = validate_staging_input(results_root, name, yaml_bytes, expected_sha256)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Replacing the directory entry does not follow a destination symlink, even
    # if it is swapped in after validation.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(yaml_bytes)
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    return path


def read_verified_staged_yaml(path: str | Path, expected_sha256: str) -> bytes:
    yaml_bytes = Path(path).read_bytes()
    if sha256_bytes(yaml_bytes) != expected_sha256:
        raise UnsafeArtifact("staged YAML was mutated")
    return yaml_bytes


def verify_staged_yaml(path: str | Path, expected_sha256: str) -> None:
    read_verified_staged_yaml(path, expected_sha256)
