"""Immutable, provider-free fallback authoring contracts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.generator.screening_priority import diversity_fingerprint

from .contracts import UnsafeArtifact, sha256_bytes, sha256_json


def candidate_identity(yaml_content: str) -> tuple[str, str]:
    """Return canonical content and signal-semantic identities."""
    value = yaml.safe_load(yaml_content)
    if not isinstance(value, dict):
        raise ValueError("candidate YAML must contain a mapping")
    return sha256_json(value), diversity_fingerprint(yaml_content)


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class FallbackCandidate(_Frozen):
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
    yaml: str = Field(min_length=1)
    acceptance_examples: tuple[dict[str, Any], ...] = Field(min_length=1)

    @field_validator("acceptance_examples", mode="before")
    @classmethod
    def _tuple_examples(cls, value: Any) -> Any:
        return tuple(value) if isinstance(value, list) else value


class CodexFallbackBundle(_Frozen):
    schema_version: Literal["1.0"] = "1.0"
    provider: Literal["none"] = "none"
    operation_id: str = Field(min_length=1)
    failed_candidate_id: str = Field(min_length=1)
    wfo_receipt_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    request_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    brief_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    candidates: tuple[FallbackCandidate, ...] = Field(min_length=1, max_length=4)

    @field_validator("candidates", mode="before")
    @classmethod
    def _tuple_candidates(cls, value: Any) -> Any:
        return tuple(value) if isinstance(value, list) else value

    @model_validator(mode="after")
    def _distinct(self) -> "CodexFallbackBundle":
        identities = [candidate_identity(item.yaml) for item in self.candidates]
        if len(identities) != len(set(identities)):
            raise ValueError("fallback candidates must be content- and semantic-distinct")
        return self

    @property
    def manifest_sha256(self) -> str:
        return sha256_json(self.model_dump(mode="json"))


def load_fallback_bundle(path: str | Path, *, allowed_root: str | Path) -> tuple[CodexFallbackBundle, dict[str, str]]:
    candidate, root = Path(path).resolve(), Path(allowed_root).resolve()
    if candidate.suffix.lower() != ".json":
        raise UnsafeArtifact("fallback bundle must be JSON")
    if not candidate.is_relative_to(root):
        raise UnsafeArtifact("fallback bundle is outside allowed root")
    first = candidate.read_bytes()
    source_hash = sha256_bytes(first)
    try:
        value = json.loads(first)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UnsafeArtifact("fallback bundle must contain valid JSON") from exc
    verified_hash = sha256_bytes(candidate.read_bytes())
    if source_hash != verified_hash:
        raise UnsafeArtifact("fallback bundle mutated during admission")
    return CodexFallbackBundle.model_validate(value), {
        "source_sha256": source_hash, "verified_sha256": verified_hash
    }
