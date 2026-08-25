from __future__ import annotations

import hashlib
from pathlib import Path

import yaml

from .contracts import UnsafeArtifact


def project_parameters(yaml_bytes: bytes) -> dict:
    value = yaml.safe_load(yaml_bytes)
    if not isinstance(value, dict):
        raise UnsafeArtifact("strategy YAML must be an object")
    return value.get("parameters", {})


def stage_validated_yaml(results_root: str | Path, name: str, yaml_bytes: bytes, expected_sha256: str) -> Path:
    if hashlib.sha256(yaml_bytes).hexdigest() != expected_sha256:
        raise UnsafeArtifact("YAML hash does not match staged candidate")
    root = Path(results_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{name}.yaml"
    path.write_bytes(yaml_bytes)
    return path


def verify_staged_yaml(path: str | Path, expected_sha256: str) -> None:
    if hashlib.sha256(Path(path).read_bytes()).hexdigest() != expected_sha256:
        raise UnsafeArtifact("staged YAML was mutated")
