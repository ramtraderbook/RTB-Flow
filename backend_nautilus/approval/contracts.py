from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any


class ApprovalError(RuntimeError):
    """Base error for safe, bounded approval operations."""


class BindingConflict(ApprovalError):
    pass


class StaleDecision(ApprovalError):
    pass


class UnsafeArtifact(ApprovalError):
    pass


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_json(value: Any) -> str:
    return sha256_bytes(canonical_json(value).encode())


@dataclass(frozen=True)
class Operation:
    operation_id: str
    idempotency_key: str
    validated_candidate_id: str
    yaml_sha256: str
    status: str
    state: str
    version: int

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Checkpoint:
    checkpoint_id: str
    operation_id: str
    kind: str
    subject_sha256: str
    payload: dict[str, Any]
    status: str
