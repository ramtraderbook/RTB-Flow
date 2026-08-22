import json

import pytest
from pydantic import ValidationError

from backend_nautilus.approval.contracts import UnsafeArtifact
from backend_nautilus.approval.revised_round_bundle import (
    CodexRevisedRoundBundle,
    load_revised_round_bundle,
    revised_candidate_identity,
)


def _yaml(name="one", risk="1"):
    return f"""name: {name}
version: 1
description: cosmetic
direction: LONG
timeframe: 5m
required_conditions:
  - indicator: absorption_active_5m
    operator: equals
    value: true
    description: cosmetic condition
  - indicator: delta_dominance_5m
    operator: equals
    value: BUYERS
risk:
  stop_loss_pct: {risk}
"""


def _payload():
    return {
        "schema_version": "revised-round-bundle/v1", "provider": "none",
        "operation_id": "op", "round_id": "round", "parent_round_id": "parent",
        "governed_brief_sha256": "a" * 64, "parent_governed_brief_sha256": "b" * 64,
        "authorization_checkpoint_id": "checkpoint", "authorization_subject_sha256": "c" * 64,
        "candidates": [{"name": "one", "yaml": _yaml(), "acceptance_examples": [{"id": "one"}]}],
    }


def test_identity_omits_only_exact_cosmetics_and_keeps_risk():
    raw1, semantic1 = revised_candidate_identity(_yaml("one", "1"))
    raw2, semantic2 = revised_candidate_identity(_yaml("renamed", "1"))
    _, semantic3 = revised_candidate_identity(_yaml("renamed", "2"))
    assert raw1 != raw2 and semantic1 == semantic2
    assert semantic3 != semantic1


def test_bundle_is_provider_free_hash_bound_and_distinct():
    value = _payload()
    assert CodexRevisedRoundBundle.model_validate(value).provider == "none"
    value["provider"] = "anthropic"
    with pytest.raises(ValidationError, match="provider"):
        CodexRevisedRoundBundle.model_validate(value)
    value = _payload()
    value["candidates"].append({"name": "renamed", "yaml": _yaml("renamed"), "acceptance_examples": [{"id": "two"}]})
    with pytest.raises(ValidationError, match="distinct"):
        CodexRevisedRoundBundle.model_validate(value)


def test_loader_requires_root_contained_json(tmp_path):
    root = tmp_path / "inputs"
    root.mkdir()
    path = root / "bundle.json"
    path.write_text(json.dumps(_payload()), encoding="utf-8")
    bundle, receipt = load_revised_round_bundle(path, allowed_root=root)
    assert bundle.round_id == "round" and receipt["source_sha256"] == receipt["verified_sha256"]
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(_payload()), encoding="utf-8")
    with pytest.raises(UnsafeArtifact, match="outside"):
        load_revised_round_bundle(outside, allowed_root=root)
