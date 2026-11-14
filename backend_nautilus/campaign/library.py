"""Exact YAML library intake; not an approval or execution path."""

from __future__ import annotations

import yaml

from backend_nautilus.approval.bridge import project_parameters
from backend_nautilus.approval.contracts import UnsafeArtifact, sha256_bytes
from backend_nautilus.campaign.store import CampaignStore


def import_strategy_version(store: CampaignStore, strategy_id: str, yaml_bytes: bytes, expected_sha256: str) -> str:
    """Validate the YAML object and hash before persisting its exact bytes."""
    if not isinstance(yaml_bytes, bytes):
        raise TypeError("YAML must be bytes")
    if (not isinstance(strategy_id, str) or not strategy_id.strip()
            or strategy_id != strategy_id.strip()):
        raise ValueError("invalid strategy identity")
    if sha256_bytes(yaml_bytes) != expected_sha256:
        raise ValueError("YAML hash mismatch")
    try:
        project_parameters(yaml_bytes)
    except (UnsafeArtifact, yaml.YAMLError, UnicodeError) as exc:
        raise ValueError("invalid strategy YAML") from exc
    return store._import_strategy_version(strategy_id, yaml_bytes, expected_sha256)
