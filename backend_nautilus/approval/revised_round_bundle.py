"""Provider-free revised-round authoring artifact and exact identities."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .contracts import UnsafeArtifact, sha256_bytes, sha256_json


def revised_candidate_identity(yaml_content: str) -> tuple[str, str]:
    value = yaml.safe_load(yaml_content)
    if not isinstance(value, dict):
        raise TypeError("candidate YAML must contain a mapping")

    def normalize(item: Any, *, top: bool = False) -> Any:
        if isinstance(item, dict):
            omitted = {"name", "version", "description", "tags"} if top else set()
            if "indicator" in item:
                omitted.add("description")
            return {key: normalize(val) for key, val in sorted(item.items()) if key not in omitted}
        if isinstance(item, list):
            return [normalize(part) for part in item]
        return item

    return sha256_bytes(yaml_content.encode("utf-8")), sha256_json(
        {"schema": "semantic-identity/revised-v1", "strategy": normalize(value, top=True)}
    )


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class RevisedCandidate(_Frozen):
    name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
    yaml: str = Field(min_length=1)
    acceptance_examples: tuple[dict[str, Any], ...] = Field(min_length=1)

    @field_validator("acceptance_examples", mode="before")
    @classmethod
    def _examples_tuple(cls, value: Any) -> Any:
        return tuple(value) if isinstance(value, list) else value


class CodexRevisedRoundBundle(_Frozen):
    schema_version: Literal["revised-round-bundle/v1"] = "revised-round-bundle/v1"
    provider: Literal["none"] = "none"
    operation_id: str = Field(min_length=1)
    round_id: str = Field(min_length=1)
    parent_round_id: str = Field(min_length=1)
    governed_brief_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_governed_brief_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    authorization_checkpoint_id: str = Field(min_length=1)
    authorization_subject_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    candidates: tuple[RevisedCandidate, ...] = Field(min_length=1, max_length=4)

    @field_validator("candidates", mode="before")
    @classmethod
    def _candidates_tuple(cls, value: Any) -> Any:
        return tuple(value) if isinstance(value, list) else value

    @model_validator(mode="after")
    def _distinct(self) -> "CodexRevisedRoundBundle":
        identities = [revised_candidate_identity(item.yaml) for item in self.candidates]
        if len({item[0] for item in identities}) != len(identities) or len({item[1] for item in identities}) != len(identities):
            raise ValueError("revised candidates must be raw- and semantic-distinct")
        return self

    @property
    def manifest_sha256(self) -> str:
        return sha256_json(self.model_dump(mode="json"))


def load_revised_round_bundle(path: str | Path, *, allowed_root: str | Path) -> tuple[CodexRevisedRoundBundle, dict[str, str]]:
    candidate, root = Path(path).resolve(), Path(allowed_root).resolve()
    if candidate.suffix.lower() != ".json":
        raise UnsafeArtifact("revised-round bundle must be JSON")
    if not candidate.is_relative_to(root):
        raise UnsafeArtifact("revised-round bundle is outside allowed root")
    first = candidate.read_bytes()
    source_hash = sha256_bytes(first)
    try:
        value = json.loads(first)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UnsafeArtifact("revised-round bundle must contain valid JSON") from exc
    verified_hash = sha256_bytes(candidate.read_bytes())
    if source_hash != verified_hash:
        raise UnsafeArtifact("revised-round bundle mutated during admission")
    return CodexRevisedRoundBundle.model_validate(value), {
        "source_sha256": source_hash, "verified_sha256": verified_hash
    }
