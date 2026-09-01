"""Strict-TDD coverage for the L2 CLI authority seam and audit projection."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest


def _l2_args(**overrides):
    values = {
        "l2_manifest_path": "bundle.json",
        "l2_authority_path": "authority.json",
        "l2_project_id": "rtb",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_l2_cli_requires_exact_authority_triple_before_validation(monkeypatch):
    from scripts import run_backtest_nautilus as cli

    monkeypatch.setattr(
        "backend_nautilus.backtest.l2_manifest.validate_replay_bundle",
        lambda **_: (_ for _ in ()).throw(AssertionError("validation must not run")),
    )
    with pytest.raises(ValueError, match="--l2-manifest-path"):
        cli._run_l2_cli(_l2_args(l2_manifest_path=None), gate_evidence={})


def test_l2_cli_validates_then_passes_exact_context_to_coordinator(monkeypatch):
    from scripts import run_backtest_nautilus as cli

    context = object()
    result = SimpleNamespace(normalized_bytes=b'{"audit":true}')
    calls = []
    monkeypatch.setattr(
        "backend_nautilus.backtest.l2_manifest.validate_replay_bundle",
        lambda manifest, authority, *, project_id: calls.append((manifest, authority, project_id)) or context,
    )
    monkeypatch.setattr(
        cli,
        "run_l2_manifest_backtest",
        lambda received, *, gate_evidence: calls.append((received, gate_evidence)) or result,
    )

    assert cli._run_l2_cli(_l2_args(), gate_evidence={"gate_status": "untested"}) is result
    assert calls == [
        ("bundle.json", "authority.json", "rtb"),
        (context, {"gate_status": "untested"}),
    ]


def test_l2_main_branches_before_legacy_strategy_discovery(monkeypatch, capsys):
    from scripts import run_backtest_nautilus as cli

    args = _l2_args()
    args.info = args.verbose = args.progress = False
    args.execution_mode = "nautilus_l2_fill"
    monkeypatch.setattr(cli, "parse_args", lambda: args)
    monkeypatch.setattr(cli, "_find_strategy_file", lambda *_: (_ for _ in ()).throw(AssertionError("legacy discovery")))
    monkeypatch.setattr(cli, "_run_l2_cli", lambda received: SimpleNamespace(normalized_bytes=b'{"l2":true}'))

    cli.main()
    assert capsys.readouterr().out.strip() == '{"l2":true}'


def test_l2_audit_is_sealed_and_keeps_bound_evidence(tmp_path):
    from backend_nautilus.backtest.l2_runner import run_validated_l2_replay
    from backend_nautilus.tests.test_l2_productive_coordinator import _two_eligible_context

    context = _two_eligible_context(tmp_path)
    result = run_validated_l2_replay(
        context,
        evidence_class="fixture",
        gate_evidence={"gate_status": "untested"},
    )
    audit = result.audit
    assert audit["result_class"] == "EXPERIMENTAL"
    assert audit["promotion_allowed"] is False
    assert audit["scope"] == "backtest_only"
    assert audit["purpose"] == "sensitivity_only"
    assert audit["manifest_identity"] == {
        "manifest_hash": context.bundle.manifest_hash,
        "binding_hash": context.bundle.binding_hash,
        "authority_hash": context.bundle.authority_hash,
        "predecessor_capture_authority_sha256": context.bundle.predecessor_capture_authority_sha256,
        "capture_receipt_sha256": context.bundle.capture_receipt_sha256,
        "acquisition_receipt_sha256": context.bundle.acquisition_receipt_sha256,
        "snapshot_binding_sha256": context.bundle.snapshot_binding_sha256,
    }
    assert audit["raw_l2_hashes"]["checkpoint"]
    assert audit["auxiliary_hashes"]["agg_trade"]
    assert audit["loaded_strategy_identity"]["file_stem"]
    assert audit["loaded_config_identity"]["execution_mode"] == "nautilus_l2_fill"
    assert audit["clean_eligible_segments"]
    assert audit["censorship"]["orders"] >= 0
    assert audit["gate_evidence"] == {"gate_status": "untested"}
    assert audit["fixed_order_macro_decision_audit"]
    assert audit["bucket_archive_disclaimer"].endswith("fill input.")
    assert "FIFO" in audit["queue_warning"]

def test_l2_failed_gate_stops_before_native_engine(tmp_path, monkeypatch):
    from backend_nautilus.backtest.l2_runner import run_validated_l2_replay
    from backend_nautilus.tests.test_l2_productive_coordinator import _two_eligible_context

    monkeypatch.setattr(
        "backend_nautilus.backtest.l2_runner.require_native_l2_support",
        lambda: (_ for _ in ()).throw(AssertionError("engine capability must not run")),
    )
    with pytest.raises(RuntimeError, match="failed fidelity gates"):
        run_validated_l2_replay(
            _two_eligible_context(tmp_path),
            gate_evidence={"gate_status": "failed"},
        )


def test_l2_audit_cannot_claim_validated_or_promotion():
    from backend_nautilus.backtest.metrics import BacktestMetrics

    audit = BacktestMetrics.l2_experimental_audit(
        {"result_class": "VALIDATED", "promotion_allowed": True, "scope": "live"}
    )
    assert audit == {
        "result_class": "EXPERIMENTAL",
        "promotion_allowed": False,
        "scope": "backtest_only",
        "execution_mode": "nautilus_l2_fill",
        "purpose": "sensitivity_only",
    }


def test_l2_cli_source_has_no_cp1252_mojibake_round_trip_candidates():
    """Keep this authority-sensitive CLI UTF-8 so source edits stay semantic."""
    source = Path(__file__).resolve().parents[2] / "scripts" / "run_backtest_nautilus.py"
    candidates = []
    for number, line in enumerate(source.read_text(encoding="utf-8").split("\n"), 1):
        try:
            repaired = line.encode("cp1252").decode("utf-8")
        except UnicodeError:
            continue
        if repaired != line:
            candidates.append(number)
    assert candidates == []


def test_l2_main_branches_before_legacy_info_discovery(monkeypatch, capsys):
    from scripts import run_backtest_nautilus as cli

    args = _l2_args()
    args.info = True
    args.verbose = args.progress = False
    args.execution_mode = "nautilus_l2_fill"
    args.data_dir = "must-not-be-read"
    args.symbol = "must-not-be-read"
    calls = []
    monkeypatch.setattr(cli, "parse_args", lambda: args)
    monkeypatch.setattr(
        cli,
        "_show_info",
        lambda *_: (_ for _ in ()).throw(AssertionError("legacy info discovery")),
    )
    monkeypatch.setattr(
        cli,
        "_run_l2_cli",
        lambda received: calls.append(received) or SimpleNamespace(normalized_bytes=b'{"l2":true}'),
    )

    cli.main()
    assert calls == [args]
    assert capsys.readouterr().out.strip() == '{"l2":true}'


def test_l2_metrics_persistence_writes_canonical_nested_envelope_idempotently(tmp_path):
    """4.0d: audit is nested exactly once in canonical UTF-8 JSON bytes."""
    from scripts import run_backtest_nautilus as cli

    audit = b'{"alpha":1,"promotion_allowed":false,"result_class":"EXPERIMENTAL","scope":"backtest_only"}'
    target = tmp_path / "metrics.json"
    unrelated = tmp_path / "keep.txt"
    unrelated.write_bytes(b"preserve")

    first = cli._persist_l2_metrics(target, audit)
    expected = (
        b'{"execution_mode":"nautilus_l2_fill","l2_audit_sha256":"'
        + __import__("hashlib").sha256(audit).hexdigest().encode("ascii")
        + b'","l2_experimental_audit":{"alpha":1,"promotion_allowed":false,"result_class":"EXPERIMENTAL","scope":"backtest_only"},'
        b'"promotion_allowed":false,"result_class":"EXPERIMENTAL","scope":"backtest_only"}\n'
    )
    assert target.read_bytes() == expected
    assert first == __import__("hashlib").sha256(expected).hexdigest()
    assert cli._persist_l2_metrics(target, audit) == first
    assert target.read_bytes() == expected
    assert unrelated.read_bytes() == b"preserve"


@pytest.mark.parametrize("failure", ("write", "fsync", "replace", "readback"))
def test_l2_metrics_persistence_restores_last_good_bytes_and_cleans_owned_files(tmp_path, monkeypatch, failure):
    """4.0d: each atomic-persist fault leaves only the prior metrics artifact."""
    from scripts import run_backtest_nautilus as cli

    target = tmp_path / "metrics.json"
    target.write_bytes(b'{"old":true}\n')
    original = target.read_bytes()
    monkeypatch.setattr(cli, "_L2_PERSIST_FAULT", failure)
    with pytest.raises(OSError, match="L2 audit persistence"):
        cli._persist_l2_metrics(target, b'{"new":true}')
    assert target.read_bytes() == original
    assert list(tmp_path.glob(".metrics.json.l2-*")) == []


@pytest.mark.parametrize("audit", (b'{"result_class":"VALIDATED"}', b'{"promotion_allowed":true}', b'{"scope":"live"}'))
def test_l2_metrics_persistence_rejects_unsealed_or_promotable_audit(tmp_path, audit):
    from scripts import run_backtest_nautilus as cli

    with pytest.raises(OSError, match="rejected noncanonical audit"):
        cli._persist_l2_metrics(tmp_path / "metrics.json", audit)
    assert not (tmp_path / "metrics.json").exists()


@pytest.mark.parametrize("permission_failures", (1, 3))
def test_l2_replace_retries_direct_windows_sharing_permission_errors(monkeypatch, tmp_path, permission_failures):
    """4.0d correction: direct PermissionError injection proves retry and exhaustion."""
    from scripts import run_backtest_nautilus as cli

    source = tmp_path / "source.json"
    destination = tmp_path / "metrics.json"
    source.write_bytes(b"replacement")
    original_replace = cli.os.replace
    calls = []

    def sharing_replace(received_source, received_destination):
        calls.append((Path(received_source), Path(received_destination)))
        if len(calls) <= permission_failures:
            raise PermissionError("simulated Windows sharing violation")
        return original_replace(received_source, received_destination)

    monkeypatch.setattr(cli.os, "replace", sharing_replace)
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    if permission_failures == 1:
        cli._l2_replace(source, destination)
        assert destination.read_bytes() == b"replacement"
        assert not source.exists()
        assert len(calls) == 2
    else:
        with pytest.raises(PermissionError, match="sharing violation"):
            cli._l2_replace(source, destination)
        assert source.read_bytes() == b"replacement"
        assert not destination.exists()
        assert len(calls) == 3


@pytest.mark.parametrize("failure", ("write", "fsync", "replace", "readback"))
def test_l2_metrics_persistence_no_prior_target_fault_leaves_no_owned_residue(tmp_path, monkeypatch, failure):
    """4.0d correction: every injected persistence fault leaves a new target absent."""
    from scripts import run_backtest_nautilus as cli

    target = tmp_path / "metrics.json"
    monkeypatch.setattr(cli, "_L2_PERSIST_FAULT", failure)
    with pytest.raises(OSError, match="L2 audit persistence"):
        cli._persist_l2_metrics(target, b'{"promotion_allowed":false,"result_class":"EXPERIMENTAL","scope":"backtest_only"}')
    assert not target.exists()
    assert list(tmp_path.glob(".metrics.json.l2-*")) == []
