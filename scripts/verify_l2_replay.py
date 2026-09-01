#!/usr/bin/env python3
"""Fail-closed verifier for one explicit captured-market L2 replay tuple."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any


_PROJECT_ROOT = str(Path(__file__).resolve().parents[1])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)


class VerificationError(ValueError):
    """The persisted replay evidence is not the exact admissible tuple."""


def _canonical(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _read_json(path: str | Path, label: str) -> tuple[bytes, dict[str, Any]]:
    try:
        raw = Path(path).read_bytes()
        value = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VerificationError(f"{label} is unreadable") from exc
    if not isinstance(value, dict):
        raise VerificationError(f"{label} must be an object")
    return raw, value


def verify_metrics(path: str | Path) -> dict[str, Any]:
    """Reject a substituted fixture or any split classification before engine work."""
    _, metrics = _read_json(path, "metrics")
    audit = metrics.get("l2_experimental_audit")
    if not isinstance(audit, dict):
        raise VerificationError("metrics lacks nested L2 audit")
    if (audit.get("evidence_class") != "captured_market"):
        raise VerificationError("fixture or non-captured evidence is not certifiable")
    required = {
        "execution_mode": "nautilus_l2_fill",
        "result_class": "EXPERIMENTAL",
        "promotion_allowed": False,
        "scope": "backtest_only",
    }
    if any(metrics.get(key) != value or audit.get(key) != value for key, value in required.items()):
        raise VerificationError("top-level and nested classification disagree")
    if audit.get("purpose") != "sensitivity_only":
        raise VerificationError("audit is not sensitivity-only")
    digest = hashlib.sha256(_canonical(audit)).hexdigest()
    if metrics.get("l2_audit_sha256") != digest:
        raise VerificationError("nested audit hash mismatch")
    return audit


def _records(value: Any, label: str) -> dict[str, str]:
    if not isinstance(value, list) or not value:
        raise VerificationError(f"audit lacks {label}")
    records: dict[str, str] = {}
    for item in value:
        identities = [item.get(key) for key in ("file_id", "id")] if isinstance(item, dict) else []
        identity = next((value for value in identities if isinstance(value, str)), None)
        if identity is None or sum(isinstance(value, str) for value in identities) != 1 or not isinstance(item.get("sha256"), str):
            raise VerificationError(f"audit {label} is malformed")
        if identity in records:
            raise VerificationError(f"audit {label} duplicates an identity")
        records[identity] = item["sha256"]
    return records


def verify_tuple(bundle_path: str | Path, authority_path: str | Path, project_id: str, metrics_path: str | Path) -> tuple[Any, dict[str, Any]]:
    """Re-use admission, then compare every persisted source/strategy/execution identity."""
    audit = verify_metrics(metrics_path)
    from backend_nautilus.backtest.l2_manifest import ManifestError, validate_replay_bundle
    try:
        context = validate_replay_bundle(bundle_path, authority_path, project_id=project_id)
    except ManifestError as exc:
        raise VerificationError("bundle/authority tuple is invalid") from exc
    bundle_raw, bundle = _read_json(bundle_path, "bundle")
    authority_raw, _ = _read_json(authority_path, "authority")
    identity = audit.get("manifest_identity")
    expected_identity = {
        "manifest_hash": context.bundle.manifest_hash,
        "binding_hash": context.bundle.binding_hash,
        "authority_hash": context.bundle.authority_hash,
        "predecessor_capture_authority_sha256": context.bundle.predecessor_capture_authority_sha256,
        "capture_receipt_sha256": context.bundle.capture_receipt_sha256,
        "acquisition_receipt_sha256": context.bundle.acquisition_receipt_sha256,
        "snapshot_binding_sha256": context.bundle.snapshot_binding_sha256,
    }
    if identity != expected_identity:
        raise VerificationError("bundle or authority identity mismatch")
    if audit.get("execution_identity") != bundle.get("execution"):
        raise VerificationError("execution invocation identity mismatch")
    strategy = bundle.get("strategy")
    loaded = audit.get("loaded_strategy_identity")
    if not isinstance(strategy, dict) or not isinstance(loaded, dict) or loaded.get("file_id") != strategy.get("id") or loaded.get("sha256") != strategy.get("sha256"):
        raise VerificationError("strategy identity mismatch")
    raw = audit.get("raw_l2_hashes")
    auxiliary = audit.get("auxiliary_hashes")
    if not isinstance(raw, dict) or not isinstance(auxiliary, dict):
        raise VerificationError("audit source identity is malformed")
    expected = {
        "checkpoint": _records(bundle.get("checkpoint_shards"), "checkpoint shards"),
        "diff": _records(bundle.get("diff_shards"), "diff shards"),
        "agg_trade": _records(bundle.get("agg_trade_shards"), "aggTrade shards"),
    }
    actual = {
        "checkpoint": _records(raw.get("checkpoint"), "checkpoint hashes"),
        "diff": _records(raw.get("diff"), "diff hashes"),
        "agg_trade": _records(auxiliary.get("agg_trade"), "aggTrade hashes"),
    }
    if actual != expected:
        raise VerificationError("source snapshot inventory mismatch")
    if bundle.get("self_approved") is not False or bundle.get("scope") != {"result_class": "EXPERIMENTAL", "backtest_only": True, "sensitivity_only": True, "promotion_allowed": False}:
        raise VerificationError("bundle scope authority mismatch")
    if not bundle_raw or not context:
        raise VerificationError("empty replay tuple")
    return context, audit


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True)
    parser.add_argument("--authority", required=True)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--audit", required=True)
    parser.add_argument("--repeat", type=int, default=2)
    args = parser.parse_args(argv)
    if args.repeat != 2:
        raise VerificationError("verifier requires exactly two deterministic reruns")
    context, persisted = verify_tuple(args.bundle, args.authority, args.project_id, args.audit)
    from backend_nautilus.backtest.l2_runner import run_validated_l2_replay
    reruns = [run_validated_l2_replay(context, evidence_class="captured_market", gate_evidence=persisted.get("gate_evidence")).normalized_bytes for _ in range(args.repeat)]
    if reruns[0] != reruns[1]:
        raise VerificationError("rerun audit bytes are not deterministic")
    if json.loads(reruns[0]) != persisted:
        raise VerificationError("rerun audit disagrees with persisted metrics")
    print(json.dumps({"audit_sha256": hashlib.sha256(reruns[0]).hexdigest(), "repeat": args.repeat}, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
