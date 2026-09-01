"""Strict-TDD fail-closed verifier contract for captured L2 replay evidence."""
from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _metrics(audit):
    return {
        "execution_mode": "nautilus_l2_fill",
        "l2_audit_sha256": __import__("hashlib").sha256(_canonical(audit)).hexdigest(),
        "l2_experimental_audit": audit,
        "promotion_allowed": False,
        "result_class": "EXPERIMENTAL",
        "scope": "backtest_only",
    }


def test_direct_verifier_script_adds_repository_root_to_import_path(monkeypatch):
    script = Path(__file__).parents[2] / "scripts" / "verify_l2_replay.py"
    root = str(script.parents[1])
    monkeypatch.setattr(sys, "path", [item for item in sys.path if item != root])

    runpy.run_path(str(script), run_name="verify_l2_replay_test")

    assert sys.path[0] == root


def test_verifier_accepts_bundle_id_records_for_source_reconciliation():
    from scripts.verify_l2_replay import _records

    assert _records([{"id": "checkpoint:one", "sha256": "a" * 64}], "checkpoint shards") == {"checkpoint:one": "a" * 64}


def test_verifier_rejects_fixture_audit_before_replay(tmp_path):
    from scripts.verify_l2_replay import VerificationError, verify_metrics

    audit = {
        "evidence_class": "fixture",
        "execution_mode": "nautilus_l2_fill",
        "result_class": "EXPERIMENTAL",
        "promotion_allowed": False,
        "scope": "backtest_only",
        "purpose": "sensitivity_only",
    }
    path = tmp_path / "metrics.json"
    path.write_bytes(_canonical(_metrics(audit)))

    with pytest.raises(VerificationError, match="fixture"):
        verify_metrics(path)


def test_verifier_reruns_with_exact_captured_market_class(monkeypatch, capsys):
    from scripts import verify_l2_replay as verifier
    from backend_nautilus.backtest import l2_runner

    persisted = {
        "evidence_class": "captured_market",
        "execution_mode": "nautilus_l2_fill",
        "result_class": "EXPERIMENTAL",
        "promotion_allowed": False,
        "scope": "backtest_only",
        "purpose": "sensitivity_only",
    }
    calls = []
    monkeypatch.setattr(verifier, "verify_tuple", lambda *_: (object(), persisted))
    monkeypatch.setattr(
        l2_runner,
        "run_validated_l2_replay",
        lambda context, *, evidence_class, gate_evidence: calls.append((context, evidence_class, gate_evidence)) or SimpleNamespace(normalized_bytes=_canonical(persisted)),
    )

    verifier.main(["--bundle", "bundle", "--authority", "authority", "--project-id", "rtb", "--audit", "metrics", "--repeat", "2"])

    assert calls == [(calls[0][0], "captured_market", None), (calls[0][0], "captured_market", None)]
    assert json.loads(capsys.readouterr().out)["repeat"] == 2


def test_verifier_rejects_top_level_or_nested_scope_tamper(tmp_path):
    from scripts.verify_l2_replay import VerificationError, verify_metrics

    audit = {
        "evidence_class": "captured_market",
        "execution_mode": "nautilus_l2_fill",
        "result_class": "EXPERIMENTAL",
        "promotion_allowed": False,
        "scope": "backtest_only",
        "purpose": "sensitivity_only",
    }
    metrics = _metrics(audit)
    metrics["promotion_allowed"] = True
    path = tmp_path / "metrics.json"
    path.write_bytes(_canonical(metrics))

    with pytest.raises(VerificationError, match="classification"):
        verify_metrics(path)


def _captured_tuple(tmp_path):
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle
    from backend_nautilus.backtest.l2_runner import run_validated_l2_replay
    from backend_nautilus.tests.test_l2_manifest import _write_producer_bundle

    bundle, authority, _ = _write_producer_bundle(tmp_path, strategy_fixture="l2_aggtrade_rsi_long.yaml")
    audit = run_validated_l2_replay(validate_replay_bundle(bundle, authority, project_id="rtb"), evidence_class="captured_market").audit
    metrics = tmp_path / "metrics.json"
    metrics.write_bytes(_canonical(_metrics(audit)))
    return bundle, authority, metrics


def test_verifier_rejects_persisted_capture_identity_mismatch_before_rerun(tmp_path):
    from scripts import verify_l2_replay as verifier

    bundle, authority, metrics = _captured_tuple(tmp_path)
    audit = json.loads(metrics.read_text())["l2_experimental_audit"]
    audit["manifest_identity"]["capture_receipt_sha256"] = "f" * 64
    _seal(metrics, audit)
    with pytest.raises(verifier.VerificationError, match="bundle or authority identity mismatch"):
        verifier.verify_tuple(bundle, authority, "rtb", metrics)


def _seal(metrics, audit):
    metrics.write_bytes(_canonical(_metrics(audit)))


@pytest.mark.parametrize("tamper", [
    "bundle_authority", "capture_relationship", "segment_range", "strategy_identity", "execution_invocation", "source_inventory",
    "nested_scope", "gap_reseed", "native_fills", "censorship", "fixture_bypass",
])
def test_verifier_main_rejects_rehashed_critical_tampers(tmp_path, tamper):
    """Every rejected copy keeps its outer hashes fresh; no stale-digest shortcut."""
    from backend_nautilus.tests.test_l2_manifest import _bundle_hash, _rebind_bundle
    from scripts import verify_l2_replay as verifier

    bundle, authority, metrics = _captured_tuple(tmp_path)
    body, audit = json.loads(bundle.read_text()), json.loads(metrics.read_text())["l2_experimental_audit"]
    if tamper == "bundle_authority":
        authority.chmod(0o644)
        document = json.loads(authority.read_text())
        document["prepared_by"] = "different_authorized_operator"
        authority.write_bytes(_canonical(document)); authority.chmod(0o444)
        body["authority_hash"] = _bundle_hash(document); _rebind_bundle(bundle, body)
    elif tamper == "capture_relationship":
        body["capture_receipt_sha256"] = "f" * 64; _rebind_bundle(bundle, body)
    elif tamper == "segment_range":
        body["segments"][0]["end_ms"] = 19; _rebind_bundle(bundle, body)
    elif tamper == "strategy_identity":
        audit["loaded_strategy_identity"]["sha256"] = "f" * 64; _seal(metrics, audit)
    elif tamper == "execution_invocation":
        audit["execution_identity"]["warmup_ms"] = 99; _seal(metrics, audit)
    elif tamper == "source_inventory":
        audit["raw_l2_hashes"]["diff"][0]["sha256"] = "f" * 64; _seal(metrics, audit)
    elif tamper == "nested_scope":
        audit["scope"] = "live"; _seal(metrics, audit)
    elif tamper == "gap_reseed":
        audit["gap_clear_reseed"]["gap_clear_cycles"] += 1; _seal(metrics, audit)
    elif tamper == "native_fills":
        audit["genuine_native_fills"].append({"price": 1, "quantity": 1}); _seal(metrics, audit)
    elif tamper == "censorship":
        audit["censorship"]["orders"] += 1; _seal(metrics, audit)
    else:
        audit["evidence_class"] = "fixture"; _seal(metrics, audit)

    with pytest.raises(verifier.VerificationError):
        verifier.main(["--bundle", str(bundle), "--authority", str(authority), "--project-id", "rtb", "--audit", str(metrics), "--repeat", "2"])
