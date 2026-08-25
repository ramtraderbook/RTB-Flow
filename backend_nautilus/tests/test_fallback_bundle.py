from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from backend_nautilus.approval.contracts import UnsafeArtifact
from backend_nautilus.approval.fallback_bundle import (
    CodexFallbackBundle,
    candidate_identity,
    load_fallback_bundle,
)


def _yaml(name="Alpha", condition="cvd_5m > 0", direction="LONG"):
    return f"""name: {name}
direction: {direction}
timeframes: [5m]
indicators: [cvd_5m]
entry:
  conditions: [{condition}]
risk: {{stop_loss_pct: 1}}
exit: {{take_profit_pct: 2}}
"""


def _payload() -> dict:
    return {
        "schema_version": "1.0",
        "provider": "none",
        "operation_id": "operation",
        "failed_candidate_id": "failed",
        "wfo_receipt_sha256": "a" * 64,
        "request_sha256": "b" * 64,
        "brief_sha256": "c" * 64,
        "candidates": [
            {
                "name": "candidate_one",
                "yaml": _yaml(),
                "acceptance_examples": [{"id": "one"}],
            }
        ],
    }


def test_identity_separates_rename_from_signal_change():
    content1, semantic1 = candidate_identity(_yaml("Alpha"))
    content2, semantic2 = candidate_identity(_yaml("Renamed"))
    content3, semantic3 = candidate_identity(
        _yaml("Alpha", condition="cvd_5m < -10", direction="SHORT")
    )
    assert content1 != content2 and semantic1 == semantic2
    assert content3 != content1 and semantic3 != semantic1


def test_bundle_is_provider_free_hash_bound_and_distinct():
    value = _payload()
    bundle = CodexFallbackBundle.model_validate(value)
    assert bundle.provider == "none"
    assert bundle.manifest_sha256
    value["provider"] = "anthropic"
    with pytest.raises(ValidationError, match="provider"):
        CodexFallbackBundle.model_validate(value)
    value = _payload()
    value["candidates"].append(
        {
            "name": "candidate_dup",
            "yaml": _yaml(),
            "acceptance_examples": [{"id": "two"}],
        }
    )
    with pytest.raises(ValidationError, match="distinct"):
        CodexFallbackBundle.model_validate(value)


def test_loader_requires_root_contained_json(tmp_path):
    root = tmp_path / "inputs"
    root.mkdir()
    path = root / "bundle.json"
    path.write_text(json.dumps(_payload()), encoding="utf-8")
    bundle, receipt = load_fallback_bundle(path, allowed_root=root)
    assert bundle.operation_id == "operation"
    assert receipt["source_sha256"] == receipt["verified_sha256"]
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(_payload()), encoding="utf-8")
    with pytest.raises(UnsafeArtifact, match="outside"):
        load_fallback_bundle(outside, allowed_root=root)
